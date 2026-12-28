"""Installing, updating, going back and uninstalling, in a temporary folder with fake system programs (tests/fakeroot).

The setup runs as its own program, exactly as on a box; only its root folder is another one. No Pi needed:
python3 -m unittest discover -s tests -p test_setup.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
PARTS = ("bin", "dac", "files", "radio", "web", "install.sh", "uninstall.sh", "config.example", "VERSION", "CHANGELOG.md")
NUMBER = (PROJECT / "VERSION").read_text().strip()
PROGRAMS = ("systemctl", "dpkg-query", "dpkg", "apt-get", "id", "useradd", "usermod", "userdel", "loginctl", "uname", "curl", "openssl",
            "nmcli", "netplan", "runuser", "agetty")
CONFIG_TXT = "# the settings of Raspberry Pi OS\ndtparam=audio=on\n\n[all]\nenable_uart=1\n"
ANSWERS = """
DEVICE_NAME="Test Box"       # a comment
AIRPLAY_ENABLED="no"
AUDIO_OUTPUT="usb"
CASE="nespi"
FAN_ENABLED="no"
HOTSPOT_ENABLED="yes"
HOTSPOT_PASSWORD="hotspot-secret"
WEB_USE_PASSWORD="no"
SOLOIST_API_KEY="key-secret-1"
"""
CHANGING = re.compile(r"^systemctl (enable|disable|start|stop|restart)|^(apt-get|useradd|usermod|loginctl|dac-update|openssl)", re.M)


def git(folder, *args):
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false",
                           "-C", str(folder), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


class FakeBox(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """The project as it is now, as the first commit on "GitHub". Its dac-update downloads nothing."""
        cls.shared = Path(tempfile.mkdtemp(prefix="setup-github-"))
        cls.addClassCleanup(shutil.rmtree, cls.shared)
        cls.template = cls.shared / "github"
        cls.template.mkdir()
        for part in PARTS:
            if (PROJECT / part).is_dir():
                shutil.copytree(PROJECT / part, cls.template / part, ignore=shutil.ignore_patterns("__pycache__", ".*"))
            else:
                shutil.copy(PROJECT / part, cls.template / part)
        shutil.copy(HERE / "fakeroot/dac-update", cls.template / "bin/dac-update")
        git(cls.template, "init", "-q")
        git(cls.template, "checkout", "-q", "-b", "main")
        git(cls.template, "add", "-A")
        git(cls.template, "commit", "-q", "-m", "first")

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="setup-"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.github, self.clone, self.root = self.dir / "github", self.dir / "clone", self.dir / "root"
        git(self.shared, "clone", "-q", str(self.template), str(self.github))
        git(self.shared, "clone", "-q", str(self.github), str(self.clone))
        self.fake = self.root / "fake"
        for folder in ("fake/active", "fake/failing", "fake/enabled", "fake/bin", "etc", "boot/firmware", "run", "var"):
            (self.root / folder).mkdir(parents=True)
        (self.root / "etc/os-release").write_text('PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nVERSION_CODENAME=trixie\n')
        (self.root / "boot/firmware/config.txt").write_text(CONFIG_TXT)
        self.boot_id = self.root / "proc/sys/kernel/random/boot_id"
        self.boot_id.parent.mkdir(parents=True)
        self.boot_id.write_text("boot-1\n")
        (self.fake / "packages").write_text("curl\ngit\nopenssl\n")
        for name in PROGRAMS:
            (self.fake / "bin" / name).symlink_to(HERE / "fakeroot/fake")
        self.answers = self.dir / "answers.conf"
        self.answers.write_text(ANSWERS)
        self.env = {**os.environ, "SPOTIFY_DAC_ROOT": str(self.root), "SPOTIFY_DAC_SECONDS": "0.01", "PYTHONDONTWRITEBYTECODE": "1",
                    "PATH": f"{self.fake / 'bin'}{os.pathsep}{os.environ['PATH']}"}

    # ---------- what a person or the app does ----------

    def start(self, *command, ok=True, answer=""):
        (self.fake / "calls").write_text("")
        done = subprocess.run([str(part) for part in command], env=self.env, input=answer, capture_output=True, text=True, check=False)
        self.output = done.stdout + done.stderr
        if ok is not None:
            self.assertEqual(done.returncode == 0, ok, self.output)
        return self.output

    def install(self, *args, ok=True):
        return self.start("bash", self.clone / "install.sh", *(args or ("--config", self.answers)), ok=ok)

    def dac(self, *args, ok=True, answer=""):
        return self.start(sys.executable, "-B", self.root / "opt/spotify-dac/current/bin/dac", *args, ok=ok, answer=answer)

    def boot(self):
        """The box starts again: what is enabled runs, and spotify-dac-setup finishes a switch that was cut off."""
        for path in [*(self.fake / "active").iterdir(), *(self.fake / "failing").iterdir()]:
            path.unlink()
        for name in self.services("enabled") - {"spotify-dac-setup"}:
            (self.fake / "active" / name).touch()
        (self.root / "run/spotify-dac-setup.lock").unlink(missing_ok=True)
        self.boot_id.write_text(f"boot-{time.time()}\n")
        unit = self.root / "etc/systemd/system/spotify-dac-setup.service"
        if "spotify-dac-setup" in self.services("enabled") and any(path.exists() for path in self.unfinished()):
            command = re.search(r"^ExecStart=/bin/sh -c '(.*)'$", unit.read_text(), re.M).group(1)
            self.start("sh", "-c", re.sub(r"/(usr|var)/", rf"{self.root}/\1/", command), ok=None)

    def unfinished(self):
        return [self.root / name for name in ("var/lib/spotify-dac-setup/switching.json", "var/lib/spotify-dac-setup/undo.json", "var/backups/spotify-dac/.restoring")]

    def hook(self, call, *lines):
        """Python lines that run once, at a call of a system program that starts with this text."""
        path = self.fake / "hook"
        path.write_text("\n".join((f"#!{sys.executable} -B", "import os, sys", "from pathlib import Path", f"root = Path({str(self.root)!r})",
                                   f"if sys.argv[1].startswith({call!r}):", "    os.remove(__file__)", *("    " + line for line in lines))) + "\n")
        path.chmod(0o755)

    def publish(self, files=None, message="second"):
        """A new commit on GitHub."""
        for name, text in (files or {}).items():
            (self.github / name).write_text(text)
        git(self.github, "add", "-A")
        git(self.github, "commit", "-q", "--allow-empty", "-m", message)
        return git(self.github, "rev-parse", "HEAD")

    # ---------- what the box is like ----------

    def calls(self):
        return (self.fake / "calls").read_text()

    def restarted(self):
        return set(re.findall(r"^systemctl restart (?:--no-block )?([\w-]+)", self.calls(), re.M))

    def version(self, link="current"):
        path = self.root / "opt/spotify-dac" / link
        return path.resolve().name if path.is_symlink() else None

    def record(self):
        return json.loads((self.root / "var/lib/spotify-dac/code.update").read_text())

    def services(self, kind="active"):
        return {path.name for path in (self.fake / kind).iterdir() if not path.name.startswith("user@")}

    def snapshot(self, *without):
        """Every file and link of the box: {name: content}. The log, the record and the fake programs do not count."""
        found = {}
        for base, folders, names in os.walk(self.root):
            for name in folders + names:
                path = Path(base) / name
                if path.is_dir() and not path.is_symlink():
                    continue
                short = str(path.relative_to(self.root))
                if short.startswith(("fake", "run", "proc", "var/log", "var/backups", "var/lib/spotify-dac/code.", "var/lib/spotify-dac-setup", "etc/spotify-dac/config.lock", *without)) or "__pycache__" in short:
                    continue
                found[short] = os.readlink(path) if path.is_symlink() else path.read_bytes()
        return found


class FirstInstallation(FakeBox):
    def test_everything_is_there_and_runs(self):
        output = self.install()
        version = git(self.clone, "rev-parse", "HEAD")[:12]
        self.assertEqual((self.version(), self.version("previous")), (version, None))
        running = {"spotify-dac-web", "spotify-dac-helper", "spotify-dac-radio", "nespi-power"}  # Spotify only after the restart, with the new boot settings
        self.assertEqual(self.services(), running)
        self.assertEqual(self.services("enabled"), running | {"soloist", "spotify-dac-setup"})
        for number in range(1, 12):
            self.assertIn(f"[{number:2}/11]", output)
        self.assertIn("ok, 10 installed", output)
        self.assertRegex(output, r"The app:  https://\S+\.local:8443")
        self.assertIn("sudo reboot", output)
        self.assertEqual(self.record()["restart_box"], "boot-1")
        self.assertEqual((self.record()["state"], self.record()["to"][:12]), ("installed", version))
        self.assertTrue((self.root / "usr/local/sbin/dac").resolve().samefile(self.root / f"opt/spotify-dac/versions/{version}/bin/dac"))
        self.assertIn("User=soloist", (self.root / "etc/systemd/system/soloist.service").read_text())
        self.assertIn("user@999.service", (self.root / "etc/systemd/system/soloist.service").read_text())
        self.assertFalse(list(self.root.rglob("*.new")))
        folder = self.root / f"opt/spotify-dac/versions/{version}"
        self.assertEqual((folder / "VERSION").read_text().strip(), NUMBER)
        self.assertTrue((folder / "CHANGELOG.md").exists())

    def test_the_boot_settings_keep_what_was_there(self):
        self.install()
        text = (self.root / "boot/firmware/config.txt").read_text()
        self.assertTrue(text.startswith(CONFIG_TXT))
        self.assertIn("[all]\n# onboard headphone audio off - the DAC is the only output\ndtparam=audio=off\n# <<<", text)
        self.assertEqual((self.root / "boot/firmware/config.txt.spotify-dac.bak").read_text(), CONFIG_TXT)

    def test_only_who_needs_a_secret_can_read_it(self):
        self.answers.write_text(ANSWERS.replace('WEB_USE_PASSWORD="no"', 'WEB_USE_PASSWORD="no"\nWEB_PASSWORD="web-secret"'))
        self.install()
        conf = self.root / "etc/spotify-dac"
        self.assertEqual((conf / "soloist.env").read_text(), 'SOLOIST_API_KEY="key-secret-1"\n')
        self.assertEqual((conf / "hotspot.env").read_text(), 'HOTSPOT_PASSWORD="hotspot-secret"\n')
        self.assertEqual([oct((conf / name).stat().st_mode & 0o777) for name in ("soloist.env", "hotspot.env", "web.json", "web/key.pem", "config")],
                         ["0o640", "0o600", "0o640", "0o640", "0o644"])
        for name, content in self.snapshot("etc/spotify-dac/soloist.env", "etc/spotify-dac/hotspot.env").items():
            self.assertNotIn(b"-secret", content if isinstance(content, bytes) else content.encode(), name)
        self.assertNotIn("-secret", (self.root / "var/log/spotify-dac-install.log").read_text() + self.output + self.calls())

    def test_a_wrong_answer_changes_nothing(self):
        before = self.snapshot()
        for wrong, text in (('DEFAULT_VOLUME="loud"', "DEFAULT_VOLUME"), ('RESET_PIN="3"', "GPIO 3 is used for both"),
                            ('HOTSPOT_PASSWORD="short"', "8 to 63"), ('WEB_USE_PASSWORD="yes"', "password"), ("what is this", "line 12")):
            self.answers.write_text(ANSWERS + wrong + "\n")
            self.assertIn(text, self.install(ok=False))
        self.assertEqual(self.snapshot(), before)

    def test_pins_that_a_sound_card_uses_are_refused(self):
        self.answers.write_text(ANSWERS.replace('AUDIO_OUTPUT="usb"', 'AUDIO_OUTPUT="hat"\nAUDIO_HAT_OVERLAY="iqaudio-dacplus"\nPOWER_PIN="3"\nRESET_PIN="2"'))
        self.assertIn("used by the sound card", self.install(ok=False))

    def test_without_answers_and_without_a_terminal_it_says_so(self):
        self.assertIn("--config", self.start("bash", self.clone / "install.sh", ok=False))

    def test_no_api_key_is_not_an_error(self):
        self.answers.write_text(ANSWERS.replace("key-secret-1", ""))
        self.assertIn("needs its API key", self.install())
        self.assertNotIn("soloist", self.services())
        self.assertIn("soloist", self.services("enabled"))

    def test_a_box_without_spotify_and_without_a_case(self):
        self.answers.write_text(ANSWERS.replace('CASE="nespi"', 'CASE="none"') + 'SPOTIFY_ENABLED="no"\n')
        self.install()
        self.assertFalse((self.root / "usr/local/bin/soloist").exists())
        self.assertEqual(self.services("enabled"), {"spotify-dac-web", "spotify-dac-helper", "spotify-dac-radio", "spotify-dac-setup", "spotify-dac-boot-apt"})


    def test_one_that_does_not_work_says_so_and_can_be_tried_again(self):
        self.publish({"bin/BROKEN": "spotify-dac-web\n"})
        git(self.clone, "pull", "-q")
        self.assertIn("nothing before it to go back to", self.install(ok=False))
        self.assertEqual(self.record()["state"], "failed")
        self.assertIn("no version to go back to", self.dac("rollback", "--yes", ok=False))
        (self.github / "bin/BROKEN").unlink()
        commit = self.publish()
        git(self.clone, "pull", "-q")
        self.install()
        self.assertEqual((self.version(), self.record()["state"]), (commit[:12], "installed"))

    def test_after_a_power_cut_the_next_start_goes_on_with_it(self):
        """The service that finishes the switch is the first file that is written."""
        (self.fake / "cut").write_text("systemctl enable spotify-dac-setup\n")
        self.install(ok=False)
        self.assertFalse((self.root / "etc/systemd/system/soloist.service").exists())
        self.dac("finish")
        self.assertIn("User=soloist", (self.root / "etc/systemd/system/soloist.service").read_text())
        self.assertEqual(self.record()["state"], "installed")


class SecondRun(FakeBox):
    def setUp(self):
        super().setUp()
        self.install()
        self.boot()

    def test_it_changes_nothing(self):
        before = self.snapshot()
        for command in (self.install, lambda: self.install("--update")):
            output = command()
            self.assertEqual(self.snapshot(), before)
            self.assertIsNone(CHANGING.search(self.calls()), self.calls())
            self.assertIn("Nothing had to be changed", output)
        self.assertFalse((self.root / "var/backups").exists())

    def test_it_repairs_what_is_missing(self):
        unit = self.root / "etc/systemd/system/nespi-power.service"
        text = unit.read_text()
        unit.write_text("damaged")
        (self.root / "usr/local/sbin/dac-status").unlink()
        (self.fake / "active/spotify-dac-helper").unlink()
        self.install("--update")
        self.assertEqual(unit.read_text(), text)
        self.assertTrue((self.root / "usr/local/sbin/dac-status").exists())
        self.assertEqual(self.restarted(), {"nespi-power", "spotify-dac-helper"})

    def test_a_changed_setting_restarts_only_what_uses_it(self):
        for line, wanted in (('DEVICE_NAME="Other"', {"soloist"}), ('LED_PIN="15"', {"nespi-power"}), ('WEB_PORT="9443"', {"spotify-dac-web"}),
                             ('ACCENT_COLOR="red"', set())):
            self.answers.write_text(line + "\n")
            self.install()
            self.assertEqual(self.restarted(), wanted, line)
            self.assertIn(line, (self.root / "etc/spotify-dac/config").read_text())
        config = (self.root / "etc/spotify-dac/config").read_text()
        for line in ('DEVICE_NAME="Other"', 'LED_PIN="15"', 'CASE="nespi"'):
            self.assertEqual(config.count(line), 1)
        self.assertIn("key-secret-1", (self.root / "etc/spotify-dac/soloist.env").read_text())

    def test_what_the_app_has_changed_stays(self):
        conf = self.root / "etc/spotify-dac"
        config = (conf / "config").read_text().replace('ACCENT_COLOR="blue"', 'ACCENT_COLOR="green"') + 'SOMETHING_NEWER="1"\n'
        (conf / "config").write_text(config)
        (conf / "radio.json").write_text("[]")
        (conf / "web.json").write_text('{"use_password": true, "password": "scrypt$00$00"}\n')
        self.publish()
        self.dac("update")
        self.assertEqual((conf / "config").read_text(), config)
        self.assertEqual((conf / "radio.json").read_text(), "[]")
        self.assertIn("scrypt$00$00", (conf / "web.json").read_text())

    def test_a_setting_that_the_app_changes_during_an_update_stays(self):
        config = self.root / "etc/spotify-dac/config"
        self.publish()
        self.hook("dpkg-query", f"path = Path({str(config)!r})", "path.write_text(path.read_text().replace('ACCENT_COLOR=\"blue\"', 'ACCENT_COLOR=\"green\"'))")
        self.dac("update")
        self.assertIn('ACCENT_COLOR="green"', config.read_text())

    def test_wi_fi_power_saving_can_be_left_alone_again(self):
        path = self.root / "etc/NetworkManager/conf.d/99-spotify-dac-wifi.conf"
        self.assertTrue(path.exists())
        self.answers.write_text('WIFI_POWERSAVE_OFF="no"\n')
        self.install()
        self.assertFalse(path.exists())

    def test_a_password_is_not_turned_on_without_one(self):
        self.answers.write_text('WEB_USE_PASSWORD="yes"\n')
        self.assertIn("set WEB_PASSWORD", self.install(ok=False))

    def test_a_damaged_password_file_can_be_replaced(self):
        web = self.root / "etc/spotify-dac/web.json"
        for damaged in ("{", "[]"):
            web.write_text(damaged)
            self.answers.write_text('WEB_USE_PASSWORD="yes"\n')
            self.assertIn("type a new one", self.install(ok=False))
            self.install("--update")  # an update does not touch it
            self.assertEqual(web.read_text(), damaged)
            self.answers.write_text('WEB_USE_PASSWORD="no"\n')
            self.install()
            self.assertFalse(json.loads(web.read_text())["use_password"])

    def test_a_setting_can_be_changed_without_the_internet(self):
        """Also when it is time to look for a newer Soloist."""
        os.utime(self.root / "usr/local/bin/soloist", (0, 0))
        (self.fake / "fail").write_text("curl -sS\ndac-update\n")
        self.answers.write_text('LED_PIN="15"\n')
        self.install()
        self.assertIn('LED_PIN="15"', (self.root / "etc/spotify-dac/config").read_text())

    def test_two_at_once_are_refused(self):
        self.publish()
        lock = self.root / "run/spotify-dac-setup.lock"
        holder = subprocess.Popen([sys.executable, "-c", f"import fcntl,time; f=open({str(lock)!r},'a'); fcntl.flock(f, fcntl.LOCK_EX); print(1, flush=True); time.sleep(60)"],
                                  stdout=subprocess.PIPE)
        try:
            holder.stdout.readline()
            self.assertIn("running already", self.dac("update", ok=False))
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()
        self.dac("update")


class Update(FakeBox):
    def setUp(self):
        super().setUp()
        self.install()
        self.boot()
        self.first = self.version()

    def test_the_new_version_runs_and_the_old_one_stays_for_going_back(self):
        commit = self.publish({"web/static/new.txt": "x", "files/systemd/nespi-fan.service": "changed @UID@\n"})
        output = self.dac("update")
        self.assertEqual((self.version(), self.version("previous")), (commit[:12], self.first))
        self.assertEqual((self.root / "etc/systemd/system/nespi-fan.service").read_text(), "changed 999\n")
        self.assertEqual(self.restarted(), {"spotify-dac-web", "spotify-dac-helper"})  # the fan is off on this box
        self.assertIn(f"version {NUMBER} ({commit[:12]}): second", output)
        record = self.record()
        self.assertEqual((record["state"], record["from"][:12], record["to"]), ("installed", self.first, commit))
        self.assertEqual(len(list((self.root / "var/backups/spotify-dac").glob("*.tar.gz"))), 1)
        self.assertFalse(any(path.exists() for path in self.unfinished()))

    def test_a_changed_setting_does_not_change_where_going_back_leads(self):
        commit = self.publish()
        self.dac("update")
        self.answers.write_text('LED_PIN="15"\n')
        self.install()
        self.assertEqual((self.version(), self.version("previous")), (commit[:12], self.first))

    def test_only_two_versions_are_kept(self):
        for number in range(3):
            commit = self.publish(message=f"number {number}")
            self.dac("update")
        self.assertEqual(sorted(p.name for p in (self.root / "opt/spotify-dac/versions").iterdir()), sorted({commit[:12], self.version("previous")}))

    def test_only_the_services_whose_files_changed_are_restarted(self):
        # these two read their files while they run, and the folder of the version before is removed at the next update
        always = {"spotify-dac-web", "spotify-dac-helper"}
        for name, wanted in (("bin/nespi-power", always | {"nespi-power"}), ("config.example", always),
                             ("files/airplay/shairport-sync.conf", always)):
            self.publish({name: (self.github / name).read_text() + "\n"})
            self.dac("update")
            self.assertEqual(self.restarted(), wanted, name)
        self.assertIn("try-restart spotify-dac-airplay", str(self.calls()))

    def test_a_service_that_a_new_version_drops_is_stopped_and_removed(self):
        self.publish({"files/systemd/spotify-dac-extra.service": "a service that no other part of the setup knows\n"})
        self.dac("update")
        for kind in ("enabled", "active"):
            (self.fake / kind / "spotify-dac-extra").touch()
        (self.github / "files/systemd/spotify-dac-extra.service").unlink()
        self.publish()
        self.dac("update")
        self.assertFalse((self.root / "etc/systemd/system/spotify-dac-extra.service").exists())
        self.assertNotIn("spotify-dac-extra", self.services() | self.services("enabled"))
        self.dac("rollback", "--yes")
        self.assertTrue((self.root / "etc/systemd/system/spotify-dac-extra.service").exists())
        self.assertTrue("spotify-dac-extra" in self.services() and "spotify-dac-extra" in self.services("enabled"))

    def test_the_station_goes_on_during_an_update(self):
        self.publish({"dac/player.py": (self.github / "dac/player.py").read_text() + "\n"})
        self.dac("update")
        self.assertNotIn("spotify-dac-radio", self.restarted())

    def test_a_dac_that_is_switched_off_is_told(self):
        self.publish()
        self.assertNotIn("The DAC was not found", self.dac("update"))
        (self.fake / "no-dac").touch()
        self.publish()
        self.assertIn("The DAC was not found", self.dac("update"))

    def test_a_new_package_is_installed(self):
        (self.fake / "packages").write_text((self.fake / "packages").read_text().replace("mpv\n", ""))
        self.publish()
        self.assertIn("new packages: mpv", self.dac("update"))


class FailedUpdate(FakeBox):
    def setUp(self):
        super().setUp()
        self.install()
        self.boot()
        self.first = self.version()

    def test_an_error_before_the_switch_leaves_the_old_version_alone(self):
        packages = (self.fake / "packages").read_text()
        for fail, files, prepare, step, reason in (
                ("curl", {}, "packages", "system", "no internet"), ("apt-get", {}, "packages", "packages", "list of packages"),
                ("loginctl", {}, "linger", "user", "sound session"), ("nothing", {"dac/server.py": "import nothing_like_this\n"}, None, "download", "does not start"),
                ("dac-update", {"dac/server.py": (self.github / "dac/server.py").read_text()}, "soloist", "soloist", "Soloist could not")):
            with self.subTest(step):
                self.publish(files)
                if prepare == "packages":
                    (self.fake / "packages").write_text("curl\n")
                if prepare == "linger":
                    (self.root / "var/lib/systemd/linger/soloist").unlink()
                if prepare == "soloist":
                    (self.root / "usr/local/bin/soloist").unlink()
                before = self.snapshot("opt/spotify-dac/versions", "usr/local/bin")
                (self.fake / "fail").write_text(fail + "\n")
                output = self.dac("update", ok=False)
                self.assertIn(reason, output)
                self.assertEqual(self.snapshot("opt/spotify-dac/versions", "usr/local/bin"), before)
                self.assertEqual((self.version(), self.restarted()), (self.first, set()))
                self.assertEqual((self.record()["state"], self.record()["stage"]), ("failed", step))
                self.assertIn(reason, self.record()["reason"])
                (self.fake / "fail").unlink()
                (self.fake / "packages").write_text(packages)
                (self.root / "var/lib/systemd/linger/soloist").touch()
        self.dac("update")  # and the next try goes through
        self.assertEqual(self.version(), git(self.github, "rev-parse", "HEAD")[:12])

    def test_a_version_that_does_not_work_is_left_again(self):
        self.publish(message="good")
        self.dac("update")
        good, before = self.version(), self.snapshot()
        for broken in ("spotify-dac-web", "soloist", "nespi-power"):
            with self.subTest(broken):
                files = {"bin/BROKEN": broken + "\n", "bin/nespi-power": f"#!/bin/sh\n# {broken}\n",
                         "files/systemd/soloist.service": f"# {broken}\n", "dac/api/playing.py": (self.github / "dac/api/playing.py").read_text() + "\n"}
                self.publish(files, message="bad")
                output = self.dac("update", ok=False)
                self.assertIn("The box went back to the version before", output)
                self.assertEqual((self.version(), self.version("previous")), (good, self.first))
                self.assertEqual(self.snapshot(), before)
                self.assertIn(broken, self.services())
                record = self.record()
                self.assertEqual(record["state"], "failed")
                self.assertIn("everything works again", record["reason"])
                self.assertTrue(record["works"])
                self.assertFalse(any(path.exists() for path in self.unfinished()))

    def test_a_new_setting_goes_back_with_the_version(self):
        self.publish({"bin/BROKEN": "nespi-power\n"})
        self.answers.write_text('LED_PIN="15"\n')  # so that the switch restarts it
        git(self.clone, "pull", "-q")
        self.install(ok=False)
        self.assertEqual(self.version(), self.first)
        self.assertIn("nespi-power", self.services())
        self.assertIn('LED_PIN="14"', (self.root / "etc/spotify-dac/config").read_text())

    def test_a_setting_that_does_not_work_goes_back(self):
        before = self.snapshot()
        self.hook("systemctl restart nespi-power", "(root / 'opt/spotify-dac/current/bin/BROKEN').write_text('nespi-power\\n')")
        self.answers.write_text('LED_PIN="15"\nSOLOIST_API_KEY="key-secret-2"\nWEB_PORT="9443"\nHOTSPOT_PASSWORD="another-secret"\n')
        self.start("bash", self.clone / "install.sh", "--config", self.answers, ok=False)
        # the fake service does not run with any setting now: what counts is that the old ones are back, and tried
        (self.root / "opt/spotify-dac/current/bin/BROKEN").unlink()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.calls().count("systemctl restart nespi-power"), 2)
        self.assertEqual(self.calls().count("systemctl restart soloist"), 2)
        self.assertNotIn("-secret", self.output + (self.root / "var/log/spotify-dac-install.log").read_text())

    def test_after_an_early_error_the_next_run_still_restarts_what_uses_a_new_setting(self):
        self.answers.write_text('LED_PIN="15"\n')
        self.publish()
        git(self.clone, "pull", "-q")
        (self.root / "usr/local/bin/soloist").unlink()
        (self.fake / "fail").write_text("dac-update\n")
        self.install(ok=False)
        self.assertIn('LED_PIN="14"', (self.root / "etc/spotify-dac/config").read_text())
        (self.fake / "fail").unlink()
        self.install()
        self.assertIn("nespi-power", self.restarted())

    def test_a_disk_that_is_full_at_the_switch(self):
        self.publish()
        (self.root / "var/lib/spotify-dac-setup").rmdir()
        (self.root / "var/lib/spotify-dac-setup").write_text("no folder")
        output = self.dac("update", ok=False)
        self.assertIn("The box still runs the version it had", output)
        self.assertNotIn("NoneType", output)
        self.assertEqual((self.version(), self.restarted()), (self.first, set()))

    def test_an_update_that_is_refused_tells_the_app_why(self):
        self.publish()
        config = self.root / "etc/spotify-dac/config"
        config.write_text(config.read_text().replace('RESET_PIN="3"', 'RESET_PIN="2"').replace('POWER_PIN="3"', 'POWER_PIN="2"').replace('LED_PIN="14"', 'LED_PIN="2"'))
        self.dac("update", ok=False)
        self.assertEqual(self.record()["state"], "failed")
        self.assertIn("GPIO 2 is used for both", self.record()["reason"])

    def test_a_value_that_cannot_be_right_gets_its_default(self):
        self.publish()
        config = self.root / "etc/spotify-dac/config"
        config.write_text(config.read_text().replace('DEFAULT_VOLUME="25"', 'DEFAULT_VOLUME="loud"'))
        self.assertIn('DEFAULT_VOLUME was "loud"', self.dac("update"))
        self.assertIn('DEFAULT_VOLUME="25"', config.read_text())

    def test_a_soloist_that_does_not_run_is_replaced_by_the_one_before(self):
        (self.root / "var/lib/spotify-dac/soloist.last-check").write_text("1")
        (self.root / "var/lib/spotify-dac/soloist.installed").write_text("1")
        (self.fake / "soloist-version").write_text("2.0")
        self.publish({"bin/BROKEN": "soloist\n"})
        self.dac("update", ok=False)
        self.assertIn("1.0", (self.root / "usr/local/bin/soloist").read_text())
        state = self.root / "var/lib/spotify-dac"
        self.assertIn('"2.0"', (state / "soloist.refused").read_text())
        self.assertFalse((state / "soloist.trial").exists())
        # the next version of the app works, and does not bring that Soloist again
        (state / "soloist.last-check").write_text("1")
        (state / "soloist.installed").write_text("1")
        (self.github / "bin/BROKEN").unlink()
        self.publish()
        self.dac("update")
        self.assertIn("1.0", (self.root / "usr/local/bin/soloist").read_text())
        self.assertIn("soloist", self.services())

    def test_a_new_soloist_is_not_blamed_for_something_else(self):
        state = self.root / "var/lib/spotify-dac"
        for name in ("last-check", "installed"):
            (state / f"soloist.{name}").write_text("1")
        (self.fake / "soloist-version").write_text("2.0")
        self.publish({"bin/BROKEN": "spotify-dac-web\n"})
        self.dac("update", ok=False)
        self.assertIn("dac-update --expired-hook", self.calls())
        self.assertIn("1.0", (self.root / "usr/local/bin/soloist").read_text())
        self.assertFalse((state / "soloist.refused").exists())

    def test_a_new_soloist_that_was_not_started_is_not_blamed(self):
        """Without the API key it never is."""
        state = self.root / "var/lib/spotify-dac"
        for name in ("last-check", "installed"):
            (state / f"soloist.{name}").write_text("1")
        (self.fake / "soloist-version").write_text("2.0")
        (self.root / "etc/spotify-dac/soloist.env").unlink()
        (self.fake / "active/soloist").unlink()
        self.publish({"bin/BROKEN": "spotify-dac-web\n"})
        self.dac("update", ok=False)
        self.assertIn("1.0", (self.root / "usr/local/bin/soloist").read_text())
        self.assertFalse((state / "soloist.refused").exists())

    def test_a_service_that_did_not_run_before_does_not_count_against_the_new_version(self):
        (self.fake / "active/soloist").unlink()
        commit = self.publish({"bin/BROKEN": "soloist\n"})
        self.assertIn("Soloist (Spotify) does not run, and it did not run before", self.dac("update"))
        self.assertEqual(self.version(), commit[:12])

    def test_changes_in_the_project_folder_are_not_lost(self):
        self.publish({"config.example": "new\n"})
        (self.clone / "config.example").write_text("mine\n")
        self.assertIn("changes of its own", self.dac("update", ok=False))
        self.assertEqual((self.clone / "config.example").read_text(), "mine\n")
        self.assertEqual(self.version(), self.first)

    def test_a_changed_clone_is_a_version_of_its_own(self):
        (self.clone / "config.example").write_text("mine\n")
        self.install()
        self.assertRegex(self.version(), f"^{self.first}-[0-9a-f]{{6}}$")
        self.assertEqual(self.version("previous"), self.first)


class PowerCut(FakeBox):
    def setUp(self):
        super().setUp()
        self.install()
        self.boot()
        self.first, self.before = self.version(), self.snapshot("opt/spotify-dac/versions")

    def cut(self, call):
        (self.fake / "cut").write_text(call + "\n")
        self.dac("update", ok=False)
        self.assertFalse((self.fake / "cut").exists(), "the call did not come")

    def test_before_the_switch_nothing_has_changed(self):
        commit = self.publish({"files/systemd/soloist.service": "new\n"})
        self.cut("systemctl is-enabled shairport-sync")
        self.assertEqual(self.snapshot("opt/spotify-dac/versions"), self.before)
        self.boot()
        self.assertEqual(self.version(), self.first)
        self.dac("update")
        self.assertEqual(self.version(), commit[:12])

    def test_while_git_changes_the_project_folder(self):
        """It leaves a lock and files that are half new. Git alone would refuse every update from then on."""
        commit = self.publish({"README.txt": "new\n", "web/static/app.js": "new\n"})
        (self.root / "var/lib/spotify-dac-setup").mkdir(exist_ok=True)
        (self.root / "var/lib/spotify-dac-setup/downloading").touch()
        (self.clone / "web/static/app.js").write_text("ne")
        (self.clone / "README.txt").write_text("ne")  # the version before does not have this file: git does not know it yet
        git(self.clone, "fetch", "-q", "origin", "main")
        for lock in ("index.lock", "refs/remotes/origin/main.lock"):
            (self.clone / ".git" / lock).touch()
        self.dac("update")
        self.assertEqual(self.version(), commit[:12])
        self.assertFalse((self.root / "var/lib/spotify-dac-setup/downloading").exists())
        (self.clone / "web/static/app.js").write_text("changed by somebody")
        self.publish({"web/static/app.js": "newer\n"})
        self.assertIn("changes of its own", self.dac("update", ok=False))
        self.assertEqual((self.clone / "web/static/app.js").read_text(), "changed by somebody")

    def test_in_the_middle_of_the_switch_the_next_start_finishes_it(self):
        for number, call in enumerate(("systemctl daemon-reload", "systemctl restart soloist", "systemctl restart spotify-dac-web", "curl")):
            with self.subTest(call):
                commit = self.publish({"files/systemd/soloist.service": f"new {number}\n", "files/systemd/spotify-dac-setup.service": (PROJECT / "files/systemd/spotify-dac-setup.service").read_text() + f"# {number}\n",
                                       "web/static/x.txt": str(number)})
                self.cut(call)
                self.boot()
                self.assertEqual(self.version(), commit[:12])
                self.assertEqual((self.root / "etc/systemd/system/soloist.service").read_text(), f"new {number}\n")
                self.assertEqual(self.record()["state"], "installed")
                self.assertFalse(any(path.exists() for path in self.unfinished()))

    def test_and_goes_back_when_the_version_does_not_work(self):
        self.publish({"bin/BROKEN": "spotify-dac-web\n", "files/systemd/soloist.service": "new\n", "web/static/x.txt": "x"})
        self.cut("systemctl restart spotify-dac-web")
        self.boot()
        self.assertEqual(self.version(), self.first)
        self.assertEqual(self.snapshot("opt/spotify-dac/versions"), self.before)
        self.assertEqual(self.record()["state"], "failed")


    def test_on_the_way_back_the_next_start_goes_on_with_it(self):
        """Never to the version that is known to be bad."""
        for works in (True, False):
            with self.subTest(old_version_works=works):
                self.publish({"bin/BROKEN": "soloist\n", "files/systemd/soloist.service": "new\n"})
                lines = (f"now = (root / 'opt/spotify-dac/current').resolve().name; (root / 'fake/cut').write_text('systemctl restart soloist\\n') if now == {self.first!r} else 0",)
                self.hook("nothing")
                (self.fake / "hook").write_text((self.fake / "hook").read_text().split("if sys.argv")[0] + "if sys.argv[1] == 'systemctl daemon-reload':\n    " + lines[0] + "\n")
                self.dac("update", ok=False)
                (self.fake / "hook").unlink()
                self.assertEqual(self.version(), self.first)
                self.assertTrue(self.unfinished()[0].exists())
                broken = self.root / f"opt/spotify-dac/versions/{self.first}/bin/BROKEN"
                if not works:
                    broken.write_text("soloist\n")
                self.boot()
                self.assertEqual(self.version(), self.first)
                self.assertNotEqual(self.version("previous"), git(self.github, "rev-parse", "HEAD")[:12])
                self.assertEqual(self.record()["state"], "failed")
                self.assertFalse(self.unfinished()[0].exists())

    def test_before_the_switch_the_new_settings_go_back(self):
        config = self.root / "boot/firmware/config.txt"
        self.answers.write_text('LED_PIN="15"\nSOLOIST_API_KEY="key-secret-2"\nAUDIO_OUTPUT="hat"\nAUDIO_HAT_OVERLAY="iqaudio-dacplus"\nPOWER_PIN="17"\nRESET_PIN="27"\n')
        (self.root / "usr/local/bin/soloist").unlink()
        (self.fake / "cut").write_text("dac-update\n")
        self.install(ok=False)
        self.assertIn("iqaudio", config.read_text())
        self.boot()
        self.before.pop("usr/local/bin/soloist")
        self.assertEqual(self.snapshot("opt/spotify-dac/versions"), self.before)
        self.assertEqual(self.restarted(), {"nespi-power", "spotify-dac-web"})  # the app knows the DAC; the music needs the restart that the boot settings need
        self.assertTrue(self.record()["restart_box"])
        self.assertIn("cut off", self.record()["reason"])
        self.assertFalse(self.unfinished()[1].exists())

    def test_a_new_setting_that_does_not_work_goes_back_after_a_power_cut_too(self):
        self.answers.write_text('LED_PIN="15"\nSOLOIST_API_KEY="key-secret-2"\n')
        (self.fake / "cut").write_text("systemctl restart nespi-power\n")
        self.install(ok=False)
        (self.root / "opt/spotify-dac/current/bin/BROKEN").write_text("nespi-power\n")
        self.boot()
        (self.root / "opt/spotify-dac/current/bin/BROKEN").unlink()
        self.assertEqual(self.snapshot("opt/spotify-dac/versions"), self.before)

    def test_the_next_command_finishes_it_too(self):
        commit = self.publish({"files/systemd/soloist.service": "new\n"})
        self.cut("systemctl restart soloist")
        self.dac("update")
        self.assertEqual(self.version(), commit[:12])
        self.assertEqual((self.root / "etc/systemd/system/soloist.service").read_text(), "new\n")


class GoingBack(FakeBox):
    def setUp(self):
        super().setUp()
        self.install()
        self.boot()
        self.first, self.before = self.version(), self.snapshot("opt/spotify-dac/versions", "opt/spotify-dac/previous", "opt/spotify-dac/current")

    def test_there_and_back(self):
        self.assertIn("no version to go back to", self.dac("rollback", "--yes", ok=False))
        commit = self.publish({"files/systemd/soloist.service": "new\n"})
        self.dac("update")
        self.assertIn("Nothing was changed", self.dac("rollback", ok=False, answer="no\n"))
        self.assertIn(f"version {NUMBER} ({self.first})", self.dac("rollback", answer="yes\n"))
        self.assertEqual((self.version(), self.version("previous")), (self.first, commit[:12]))
        self.assertEqual(self.restarted(), {"soloist", "spotify-dac-web", "spotify-dac-helper"})
        self.assertEqual(self.snapshot("opt/spotify-dac/versions", "opt/spotify-dac/previous", "opt/spotify-dac/current"), self.before)
        self.dac("update")
        self.assertEqual((self.version(), self.version("previous")), (commit[:12], self.first))

    def test_a_version_that_writes_nothing_for_the_screen(self):
        """The text of the version before must not stay: nobody would change it."""
        issue = self.root / "run/issue.d/spotify-dac.issue"
        (self.github / "files/systemd/spotify-dac-console.service").unlink()
        self.publish()
        self.start(self.root / "opt/spotify-dac/current/bin/dac-console")
        self.assertTrue(issue.exists())
        self.dac("update")
        self.assertFalse(issue.exists())
        self.dac("rollback", "--yes")
        self.assertTrue((self.root / "etc/systemd/system/spotify-dac-console.service").exists())

    def test_a_version_before_that_does_not_work_any_more(self):
        commit = self.publish({"files/systemd/soloist.service": "new\n"})
        self.dac("update")
        broken = self.root / f"opt/spotify-dac/versions/{self.first}/bin/BROKEN"
        broken.write_text("soloist\n")
        self.dac("rollback", "--yes", ok=False)
        self.assertEqual(self.version(), commit[:12])
        self.assertIn("soloist", self.services())
        broken.unlink()  # it was something else: the version is still there for another try
        self.dac("rollback", "--yes")
        self.assertEqual(self.version(), self.first)

    def test_a_service_that_only_the_newer_version_has(self):
        """The program that goes back is the newer one, and knows a service that is not there any more afterwards."""
        text = (self.github / "dac/setup/services.py").read_text()
        for old, new in (("USES = {\n", "USES = {\n    'spotify-dac-extra': ((), ()),\n"), ("    enabled = {\n", "    enabled = {\n        'spotify-dac-extra': True,\n"),
                         ("NAMES = {", "NAMES = {'spotify-dac-extra': 'The extra service', ")):
            self.assertEqual(text.count(old), 1)
            text = text.replace(old, new)
        self.publish({"dac/setup/services.py": text, "files/systemd/spotify-dac-extra.service": "new\n"})
        self.dac("update")
        self.assertIn("spotify-dac-extra", self.services())
        self.dac("rollback", "--yes")
        self.assertEqual((self.version(), self.record()["state"]), (self.first, "installed"))
        self.assertNotIn("spotify-dac-extra", self.services() | self.services("enabled"))
        self.dac("update")
        self.assertIn("spotify-dac-extra", self.services())


class OlderVersions(FakeBox):
    """A box that runs a version from before the numbers: its own programs, from the history of the project, start the update."""
    OLD = "e4d51e7"

    def setUp(self):
        if subprocess.run(["git", "-C", str(PROJECT), "cat-file", "-e", self.OLD + "^{commit}"], capture_output=True, check=False).returncode:
            self.skipTest("the history of the project is not here")
        super().setUp()
        new = self.dir / "new"
        shutil.copytree(self.github, new, ignore=shutil.ignore_patterns(".git"))
        for part in PARTS:
            shutil.rmtree(self.github / part) if (self.github / part).is_dir() else (self.github / part).unlink()
        old = subprocess.run(["git", "-C", str(PROJECT), "archive", self.OLD, *(set(PARTS) - {"VERSION", "CHANGELOG.md"})], check=True, capture_output=True)
        subprocess.run(["tar", "-x", "-C", str(self.github)], input=old.stdout, check=True)
        shutil.copy(HERE / "fakeroot/dac-update", self.github / "bin/dac-update")
        self.publish(message="old")
        git(self.clone, "pull", "-q")
        self.install()
        self.boot()
        self.first = self.version()
        self.assertFalse((self.root / "opt/spotify-dac/current/VERSION").exists())
        for part in PARTS:
            if (self.github / part).is_dir():
                shutil.rmtree(self.github / part)
            (shutil.copytree if (new / part).is_dir() else shutil.copy)(new / part, self.github / part)
        self.commit = self.publish(message="with a number")

    def app(self):
        """What Settings > Updates gets from the version in use."""
        code = "import json; from dac import updates; print(json.dumps(updates.state()))"
        done = subprocess.run([sys.executable, "-B", "-c", code], cwd=self.root / "opt/spotify-dac/current", env=self.env, capture_output=True, text=True, check=True)
        return json.loads(done.stdout)

    def test_the_old_program_updates_and_can_be_gone_back_to(self):
        self.dac("update")
        self.assertEqual((self.version(), self.version("previous")), (self.commit[:12], self.first))
        for link in ("current", "previous"):  # an old program takes a version with anything more in this file for damaged
            self.assertEqual(set(json.loads((self.root / "opt/spotify-dac" / link / "version.json").read_text())), {"id", "commit", "subject"})
        info = self.app()
        self.assertEqual((info["name"], info["previous"]["name"]), (NUMBER, self.first[:7]))
        self.assertEqual((info["last_update"]["from_name"], info["last_update"]["to_name"]), (self.first[:7], NUMBER))
        self.assertEqual(info["last_update"]["notes"][0]["number"], NUMBER)
        self.assertIn(f"version {self.first}", self.dac("rollback", "--yes"))
        self.assertEqual((self.version(), self.version("previous"), self.record()["state"]), (self.first, self.commit[:12], "installed"))
        info = self.app()  # the old one, about the newer version that it can return to
        self.assertEqual((info["current"], info["previous"]["version"], info["update_available"]), (self.first[:7], self.commit[:7], True))
        self.dac("rollback", "--yes")
        self.assertEqual(self.version(), self.commit[:12])

    def test_a_power_cut_on_the_way_there_and_back(self):
        for command, wanted in ((("update",), self.commit[:12]), (("rollback", "--yes"), self.first), (("rollback", "--yes"), self.commit[:12])):
            with self.subTest(command=command, to=wanted):
                (self.fake / "cut").write_text("systemctl restart spotify-dac-web\n")
                self.dac(*command, ok=False)
                self.assertFalse((self.fake / "cut").exists())
                self.boot()
                self.assertEqual((self.version(), self.record()["state"]), (wanted, "installed"))
                self.assertFalse(any(path.exists() for path in self.unfinished()))


class Restoring(FakeBox):
    """dac-backup puts a backup back on a box that has a newer version by now."""

    def setUp(self):
        super().setUp()
        self.install()
        (self.root / "etc/systemd/system/spotify-dac-boot-apt.service").unlink()  # so that the restore has one to remove
        self.boot()
        self.backup()
        self.first, self.before, self.enabled = self.version(), self.snapshot(), self.services("enabled")
        self.publish({"files/systemd/soloist.service": "new\n"})
        self.dac("update")

    def backup(self, *args, **options):
        return self.start(sys.executable, "-B", self.root / "usr/local/sbin/dac-backup", *args, **options)

    def as_before(self):
        after = self.snapshot()
        self.assertEqual({name for name in after.keys() | self.before.keys() if after.get(name) != self.before.get(name)}, set())
        self.assertFalse(any(path.exists() for path in self.unfinished()))
        self.assertEqual(self.version(), self.first)
        self.assertEqual(self.services("enabled"), self.enabled)

    def test_it_can_be_undone_with_the_command_that_it_prints(self):
        second, new = self.version(), self.snapshot()
        output = self.backup("--restore", "latest", "--yes")
        self.as_before()
        self.assertIn("soloist", self.services())
        self.backup("--restore", re.search(r"To undo it: sudo dac-backup --restore (\S+)", output).group(1), "--yes")
        self.assertEqual((self.version(), self.snapshot()), (second, new))

    def test_a_version_from_before_the_text_for_the_screen(self):
        """Its dac-backup refuses a backup with a file that it does not know, and the restore must be possible to undo."""
        screen = [self.root / name for name in ("etc/systemd/system/spotify-dac-console.service", "etc/NetworkManager/dispatcher.d/90-spotify-dac")]
        store = self.root / "var/backups/spotify-dac"
        with tarfile.open(max(store.glob("*.tar.gz"))) as tar:
            self.assertFalse({str(path.relative_to(self.root)) for path in screen} & set(tar.getnames()))
        # the version in the backup, as if it did not know them
        listed = self.root / f"opt/spotify-dac/versions/{self.first}/system.json"
        listed.write_text(json.dumps({path: entry for path, entry in json.loads(listed.read_text()).items() if self.root / path[1:] not in screen}))
        program = self.root / f"opt/spotify-dac/versions/{self.first}/bin/dac-backup"
        text = program.read_text()
        self.assertEqual(text.count("    write_from_version()\n"), 1)
        program.write_text(text.replace("    write_from_version()\n", ""))
        self.dac("rollback", "--yes")
        self.assertEqual([path.exists() for path in screen], [False, False])
        self.backup()
        self.dac("update")
        self.assertEqual([path.exists() for path in screen], [True, True])
        self.assertTrue(os.access(screen[1], os.X_OK))
        issue = self.root / "run/issue.d/spotify-dac.issue"
        issue.parent.mkdir(exist_ok=True)
        issue.write_text("old")
        new = self.version()
        output = self.backup("--restore", "latest", "--yes")
        self.assertEqual([path.exists() for path in [*screen, issue]], [False] * 3)
        self.assertEqual(self.version(), self.first)
        self.backup("--restore", re.search(r"To undo it: sudo dac-backup --restore (\S+)", output).group(1), "--yes")
        self.assertEqual([self.version()] + [path.exists() for path in screen], [new, True, True])
        self.assertTrue((self.root / "usr/local/sbin/dac-backup").is_symlink())

    def test_after_a_power_cut_the_next_start_goes_on_with_it(self):
        # among the first files, after the last folder, and when only the services are left
        for call in ("systemctl disable spotify-dac-boot-apt", "netplan generate", "systemctl daemon-reload"):
            with self.subTest(call):
                (self.fake / "enabled/spotify-dac-airplay").touch()  # later than the backup
                (self.fake / "cut").write_text(call + "\n")
                self.backup("--restore", "latest", "--yes", "--wifi", ok=False)
                self.assertFalse((self.fake / "cut").exists())
                self.assertTrue(self.unfinished()[2].exists())
                self.boot()
                self.assertNotRegex(self.calls(), r"systemctl (stop|restart|disable)[^\n]* spotify-dac-setup")  # it runs in it
                self.as_before()
                self.dac("update")

    def test_one_that_was_cut_off_does_not_undo_a_later_update(self):
        self.unfinished()[2].write_text(next((self.root / "var/backups/spotify-dac").glob("*.tar.gz")).name)
        self.publish()
        self.dac("update")
        self.assertFalse(self.unfinished()[2].exists())


class Uninstalling(FakeBox):
    def test_it_keeps_the_settings_unless_they_are_to_go_too(self):
        clean = set(self.snapshot())
        self.install()
        self.boot()
        (self.root / "var/lib/soloist").mkdir()
        self.start(self.root / "opt/spotify-dac/current/bin/dac-console")  # as systemd and NetworkManager do it
        issue = self.root / "run/issue.d/spotify-dac.issue"
        self.assertIn(": ready\n", issue.read_text())
        self.start("bash", self.clone / "uninstall.sh", ok=False, answer="no\n")
        self.assertIn("soloist", self.services())
        self.start("bash", self.clone / "uninstall.sh", answer="yes\n")
        left = {name for name in set(self.snapshot()) - clean }
        self.assertTrue(all(name.startswith(("etc/spotify-dac/", "var/lib/", "boot/firmware/config.txt.")) for name in left), left)
        self.assertIn("etc/spotify-dac/config", left)
        self.assertEqual((self.root / "boot/firmware/config.txt").read_text(), CONFIG_TXT)
        self.assertEqual(self.services(), {"nespi-power"})  # it keeps the case powered until the box is switched off
        self.assertEqual(self.services("enabled"), set())
        self.assertFalse(issue.exists() or (self.root / "run/spotify-dac-console").exists())
        self.assertIn("agetty --reload", self.calls())
        self.install()  # and back again, with the settings that were kept
        self.start("bash", self.clone / "uninstall.sh", "--purge", answer="yes\n")
        left = {name for name in set(self.snapshot()) - clean }
        self.assertEqual(left, {"boot/firmware/config.txt.spotify-dac.bak"})


if __name__ == "__main__":
    unittest.main()
