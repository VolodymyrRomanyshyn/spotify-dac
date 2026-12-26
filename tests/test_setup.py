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
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
PARTS = ("bin", "dac", "files", "radio", "web", "install.sh", "uninstall.sh", "config.example")
PROGRAMS = ("systemctl", "dpkg-query", "dpkg", "apt-get", "id", "useradd", "usermod", "userdel", "loginctl", "uname", "curl", "openssl",
            "nmcli", "netplan", "runuser")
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
            self.start("env", "SPOTIFY_DAC_AT_BOOT=1", "sh", "-c", re.sub(r"/(usr|var)/", rf"{self.root}/\1/", command), ok=None)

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
        self.assertEqual(self.services("enabled"), running | {"soloist", "spotify-dac-volume", "spotify-dac-setup"})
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
        self.assertEqual(self.services("enabled"), {"spotify-dac-web", "spotify-dac-helper", "spotify-dac-radio", "spotify-dac-volume", "spotify-dac-setup", "spotify-dac-boot-apt"})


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
        self.assertIn(f"version {commit[:12]} (second)", output)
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

    def test_a_service_that_a_new_version_drops_is_removed(self):
        (self.github / "files/systemd/spotify-dac-airplay.service").unlink()
        self.publish()
        self.dac("update")
        self.assertFalse((self.root / "etc/systemd/system/spotify-dac-airplay.service").exists())
        self.dac("rollback", "--yes")
        self.assertTrue((self.root / "etc/systemd/system/spotify-dac-airplay.service").exists())

    def test_going_back_to_a_version_without_the_radio_service(self):
        """That one starts its own mpv: the station of this one must not go on where nobody can stop it."""
        unit = self.github / "files/systemd/spotify-dac-radio.service"
        text = unit.read_text()
        unit.unlink()
        self.publish(message="without")
        self.dac("update")
        self.assertNotIn("spotify-dac-radio", self.services() | self.services("enabled"))
        self.publish({"files/systemd/spotify-dac-radio.service": text}, message="with")
        self.dac("update")
        # the mpv of the old web interface must be gone before this one opens the same socket
        order = re.findall(r"^systemctl restart (spotify-dac-(?:web|radio))", self.calls(), re.M)
        self.assertEqual(order[-2:], ["spotify-dac-web", "spotify-dac-radio"])
        self.assertIn("spotify-dac-radio", self.services() & self.services("enabled"))
        self.dac("rollback", "--yes")
        self.assertNotIn("spotify-dac-radio", self.services() | self.services("enabled"))

    def test_the_station_goes_on_during_an_update(self):
        self.publish({"dac/player.py": (self.github / "dac/player.py").read_text() + "\n"})
        self.dac("update")
        self.assertNotIn("spotify-dac-radio", self.restarted())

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
        self.assertIn("soloist", self.services())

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
        self.assertEqual(self.restarted(), {"nespi-power"})  # the music needs the restart that the boot settings need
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
        self.assertIn(f"version {self.first}", self.dac("rollback", answer="yes\n"))
        self.assertEqual((self.version(), self.version("previous")), (self.first, commit[:12]))
        self.assertEqual(self.restarted(), {"soloist", "spotify-dac-web", "spotify-dac-helper"})
        self.assertEqual(self.snapshot("opt/spotify-dac/versions", "opt/spotify-dac/previous", "opt/spotify-dac/current"), self.before)
        self.dac("update")
        self.assertEqual((self.version(), self.version("previous")), (commit[:12], self.first))

    def test_a_version_before_that_does_not_work_any_more(self):
        commit = self.publish({"files/systemd/soloist.service": "new\n"})
        self.dac("update")
        (self.root / f"opt/spotify-dac/versions/{self.first}/bin/BROKEN").write_text("soloist\n")
        self.dac("rollback", "--yes", ok=False)
        self.assertEqual(self.version(), commit[:12])
        self.assertIn("soloist", self.services())


RADIO = '{"station": "%s", "url": "http://x/1", "addresses": ["http://x/1"]}'


class VersionFromBeforeTheHelper(FakeBox):
    """The web interface was root then, had its files at other places, and there was a network watcher."""

    def setUp(self):
        super().setUp()
        self.newest = {}
        for name in ("spotify-dac-helper", "spotify-dac-netwatch"):
            path = self.github / f"files/systemd/{name}.service"
            self.newest[f"files/systemd/{name}.service"] = path.read_text()
        (self.github / "files/systemd/spotify-dac-helper.service").unlink()
        self.publish({"files/systemd/spotify-dac-netwatch.service": "the watcher\n"}, "before the helper")
        git(self.clone, "pull", "-q")
        self.install()
        self.boot()
        self.run_folder, self.state = self.root / "run/spotify-dac", self.root / "var/lib/spotify-dac"

    def old_files(self):
        found = {name: self.root / path for name, path in {"level": "run/spotify-dac-level.env", "radio": "run/spotify-dac-radio.json",
                                                            "mark": "run/spotify-dac-volume-started", "volume": "var/lib/spotify-dac/volume.json"}.items()}
        return {name: path.read_text() for name, path in found.items() if path.exists()}

    def start_web(self, **files):
        """What the new web interface does at its start, and later."""
        for name, text in files.items():
            path = self.run_folder / name if name != "volume" else self.state / "app/volume.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def test_there_and_back(self):
        self.assertEqual(self.services(), {"soloist", "spotify-dac-web", "spotify-dac-netwatch", "spotify-dac-radio", "nespi-power", "spotify-dac-volume"})
        (self.root / "run/spotify-dac-radio.json").write_text(RADIO % "rock")
        (self.root / "run/spotify-dac-volume-started").touch()
        (self.state / "volume.json").write_text('{"percent": 25}')
        self.hook("systemctl restart spotify-dac-web", "(root / 'run/spotify-dac').mkdir()", "(root / 'run/spotify-dac/started').touch()")
        self.publish(self.newest)
        self.dac("update")
        self.assertEqual(self.services() & {"spotify-dac-helper", "spotify-dac-netwatch"}, {"spotify-dac-helper"})
        self.assertEqual(self.services("enabled") & {"spotify-dac-helper", "spotify-dac-netwatch"}, {"spotify-dac-helper"})
        self.assertEqual(self.old_files(), {})  # the web interface has taken them, and later they would be wrong

        self.start_web(started="", volume='{"percent": 62}', **{"radio.json": RADIO % "jazz"})
        self.dac("rollback", "--yes")
        self.assertEqual(self.services() & {"spotify-dac-helper", "spotify-dac-netwatch", "spotify-dac-web"}, {"spotify-dac-netwatch", "spotify-dac-web"})
        self.assertFalse((self.root / "etc/systemd/system/spotify-dac-helper.service").exists())
        self.assertEqual(self.old_files(), {"level": "DEFAULT_VOLUME=62\n", "volume": '{"percent": 62}', "radio": RADIO % "jazz", "mark": ""})
        self.assertFalse((self.run_folder / "started").exists())  # so that the next update takes them again
        self.assertLess(self.calls().index("systemctl stop spotify-dac-web"), self.calls().index("systemctl restart spotify-dac-web"))

    def test_what_the_web_interface_wrote_is_not_trusted(self):
        self.publish(self.newest)
        self.dac("update")
        secret = self.root / "etc/secret.json"
        secret.write_text('{"percent": 5}')
        self.start_web(started="")
        (self.state / "app").mkdir(exist_ok=True)
        (self.state / "app/volume.json").symlink_to(secret)
        (self.run_folder / "radio.json").mkdir()
        self.dac("rollback", "--yes")
        self.assertEqual(self.old_files(), {"mark": ""})
        self.assertEqual(secret.read_text(), '{"percent": 5}')

    def test_an_update_that_does_not_work_goes_back(self):
        self.publish({**self.newest, "bin/BROKEN": "spotify-dac-helper\n"})
        self.dac("update", ok=False)
        self.assertIn("The helper of the app does not start", self.record()["reason"])
        self.assertEqual(self.services(), {"soloist", "spotify-dac-web", "spotify-dac-netwatch", "spotify-dac-radio", "nespi-power", "spotify-dac-volume"})


class BoxFromBeforeTheVersions(FakeBox):
    """rpi-1 and rpi-2 as the old install.sh left them."""

    def setUp(self):
        super().setUp()
        conf, opt, sbin = self.root / "etc/spotify-dac", self.root / "opt/spotify-dac", self.root / "usr/local/sbin"
        files = {conf / "config": '# /etc/spotify-dac/config - written by install.sh, re-run the installer to change.\nDEVICE_NAME="Old Box"\n'
                                  'SPOTIFY_ENABLED="yes"\nRADIO_ENABLED="yes"\nAIRPLAY_ENABLED="yes"\nACCENT_COLOR="grey"\nSOURCE_DIR="/old"\n'
                                  'AUDIO_OUTPUT="hat"\nAUDIO_HAT_OVERLAY="iqaudio-dacplus"\nDAC_SINK_PATTERN="alsa_output.platform-soc_sound"\nCASE="nespi"\n'
                                  'FAN_ENABLED="no"\nPOWEROFF_MODE="hardcut"\nUPDATE_TRIGGER="poweroff"\nSOLOIST_UPDATE_AFTER_DAYS="7"\nAPT_UPGRADE="yes"\n'
                                  'APT_UPGRADE_AFTER_DAYS="30"\nHOTSPOT_ENABLED="yes"\nWEB_UI="yes"\nWEB_PORT="8443"\nPOWER_PIN="17"\nRESET_PIN="27"\n'
                                  'LED_PIN="14"\nPOWER_EN_PIN="4"\nFAN_PIN="22"\nDEFAULT_VOLUME="25"\n',
                 conf / "soloist.env": 'SOLOIST_API_KEY="old-key-secret"\n', conf / "hotspot.env": 'HOTSPOT_PASSWORD="old-hot-secret"\n',
                 conf / "web.json": '{"use_password": false}\n', conf / "radio.json": '[{"id": "mine"}]', conf / "web/cert.pem": "cert", conf / "web/key.pem": "key",
                 opt / "web/server.py": "old", opt / "web/static/home.js": "old", opt / "radio/list": "old",
                 self.root / "var/lib/spotify-dac/volume.json": "25", self.root / "var/lib/soloist/login": "spotify login",
                 self.root / "var/lib/systemd/linger/soloist": "", self.root / "usr/local/bin/soloist": "#!/bin/sh\necho soloist 1.0\n",
                 **{sbin / name: f"old {name}" for name in ("dac-update", "dac-status", "dac-sink-volume", "dac-netwatch", "nespi-power", "nespi-fan")},
                 **{self.root / f"etc/systemd/system/{name}.service": f"old {name}" for name in (
                     "soloist", "spotify-dac-web", "spotify-dac-volume", "spotify-dac-boot-update", "spotify-dac-boot-apt", "spotify-dac-airplay",
                     "spotify-dac-netwatch", "nespi-power", "nespi-fan")}}
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        (self.root / "usr/local/bin/soloist").chmod(0o755)
        (self.root / "var/lib/spotify-dac/soloist.installed").write_text(str(int(time.time())))
        (self.fake / "user").touch()
        for name in ("soloist", "spotify-dac-web", "spotify-dac-volume", "spotify-dac-netwatch", "nespi-power"):
            (self.fake / "enabled" / name).touch()
            (self.fake / "active" / name).touch()
        (self.fake / "packages").write_text("\n".join((
            "curl", "ca-certificates", "git", "openssl", "alsa-utils", "pipewire", "pipewire-pulse", "wireplumber", "dbus-user-session",
            "pulseaudio-utils", "libpulse0", "python3-libgpiod", "mpv", "shairport-sync", "avahi-daemon")) + "\n")
        self.before = self.snapshot()

    def test_it_moves_without_a_question_and_keeps_everything(self):
        self.install("--update")
        after = self.snapshot()
        for name in ("soloist.env", "hotspot.env", "web.json", "radio.json", "web/cert.pem", "web/key.pem"):
            self.assertEqual(after[f"etc/spotify-dac/{name}"], self.before[f"etc/spotify-dac/{name}"])
            if name in ("web.json", "web/key.pem"):  # the web interface is not root any more
                self.assertEqual((self.root / "etc/spotify-dac" / name).stat().st_mode & 0o777, 0o640)
        self.assertEqual(after["var/lib/soloist/login"], b"spotify login")
        old = self.before["etc/spotify-dac/config"].decode().replace('SOURCE_DIR="/old"', f'SOURCE_DIR="{self.clone.resolve()}"')
        self.assertTrue(after["etc/spotify-dac/config"].decode().startswith(old), after["etc/spotify-dac/config"].decode())
        self.assertNotIn("opt/spotify-dac/web", after)
        self.assertEqual(self.services(), {"soloist", "spotify-dac-web", "spotify-dac-helper", "spotify-dac-radio", "nespi-power", "spotify-dac-volume"})
        self.assertNotIn("systemctl stop nespi-power", self.calls())
        self.assertNotIn("dac-update", self.calls())

    def test_and_back_to_exactly_what_it_was(self):
        self.install("--update")
        for _ in range(3):
            self.install("--update")
        self.assertIn("from its backup", self.dac("rollback", "--yes"))
        self.as_before()
        self.assertEqual(self.services(), {"soloist", "spotify-dac-web", "spotify-dac-netwatch", "nespi-power", "spotify-dac-volume"})

    def test_a_move_that_does_not_work_goes_back_by_itself(self):
        (self.clone / "bin/BROKEN").write_text("spotify-dac-web\n")
        git(self.clone, "add", "-A")
        self.install("--update", ok=False)
        self.as_before()
        self.assertIn("spotify-dac-web", self.services())

    def as_before(self, *kept):
        after = self.snapshot()
        for name in ("usr/local/sbin/dac-backup", "boot/firmware/config.txt.spotify-dac.bak", *kept):  # kept, to undo this
            after.pop(name, None)
        self.assertEqual({name for name in after.keys() | self.before.keys() if after.get(name) != self.before.get(name)}, set())
        self.assertFalse(any(path.exists() for path in self.unfinished()))

    def test_a_failed_update_does_not_take_the_way_back(self):
        self.install("--update")
        self.publish({"bin/BROKEN": "soloist\n", "files/systemd/soloist.service": "new\n"})
        self.dac("update", ok=False)
        self.assertIn("from its backup", self.dac("rollback", "--yes"))
        self.as_before()

    def test_a_power_cut_in_a_move_that_does_not_work(self):
        """The service that finishes it must not stop itself while it puts the backup back."""
        (self.clone / "bin/BROKEN").write_text("spotify-dac-web\n")
        git(self.clone, "add", "-A")
        (self.fake / "cut").write_text("systemctl restart spotify-dac-web\n")
        self.install("--update", ok=False)
        self.boot()
        self.assertNotRegex(self.calls(), r"systemctl (stop|restart)[^\n]* spotify-dac-setup")
        self.as_before("etc/systemd/system/spotify-dac-setup.service")  # it was running
        self.assertNotIn("spotify-dac-setup", self.services("enabled"))
        self.assertEqual(self.record()["state"], "failed")
        self.assertIn("spotify-dac-web", self.services())

    def test_a_power_cut_while_the_backup_is_put_back(self):
        (self.root / "etc/systemd/system/spotify-dac-boot-apt.service").unlink()
        self.before = self.snapshot()
        for call in ("systemctl disable spotify-dac-boot-apt", "systemctl disable spotify-dac-setup"):  # in the middle, the last file
            with self.subTest(call):
                self.install("--update")
                (self.fake / "cut").write_text(call + "\n")
                self.dac("rollback", "--yes", ok=False)
                self.assertFalse((self.fake / "cut").exists())
                self.boot()
                self.as_before("etc/systemd/system/spotify-dac-setup.service")
                (self.root / "etc/systemd/system/spotify-dac-setup.service").unlink()

    def test_a_restore_that_was_cut_off_does_not_undo_a_later_installation(self):
        self.install("--update")
        self.unfinished()[2].write_text((self.root / "opt/spotify-dac/previous-backup").read_text())
        self.publish()
        self.dac("update")
        self.assertFalse(self.unfinished()[2].exists())

    def test_a_restore_can_be_undone_with_the_command_that_it_prints(self):
        (self.root / "usr/local/sbin/dac-backup").write_text("an older dac-backup")
        self.install("--update")
        version = self.version()
        self.dac("rollback", "--yes")
        log = (self.root / "var/log/spotify-dac-install.log").read_text()
        name = re.findall(r"To undo it: sudo dac-backup --restore (\S+)", log)[-1]
        self.start(sys.executable, "-B", self.root / "usr/local/sbin/dac-backup", "--restore", name, "--yes")
        self.assertEqual(self.version(), version)
        self.assertTrue((self.root / "usr/local/sbin/dac-backup").is_symlink())

    def test_with_the_app_turned_off_it_is_an_installation_too(self):
        shutil.rmtree(self.root / "opt/spotify-dac")
        self.before = self.snapshot()
        self.install("--update")
        self.dac("rollback", "--yes")
        self.as_before(*(name for name in self.snapshot() if name.startswith("opt/spotify-dac/")))  # there was no such folder

    def test_a_power_cut_right_after_the_first_change(self):
        """The service that finishes the switch is the first file that is written."""
        (self.fake / "cut").write_text("systemctl enable spotify-dac-setup\n")
        self.install("--update", ok=False)
        units = self.root / "etc/systemd/system"
        self.assertTrue((units / "spotify-dac-setup.service").exists())
        self.assertEqual((units / "soloist.service").read_text(), "old soloist")
        self.start(sys.executable, "-B", self.root / "opt/spotify-dac/current/bin/dac", "finish")
        self.assertIn("User=soloist", (units / "soloist.service").read_text())
        self.assertIn("from its backup", self.dac("rollback", "--yes"))
        self.assertEqual((units / "soloist.service").read_text(), "old soloist")

    def test_the_backup_for_going_back_survives_later_backups(self):
        self.install("--update")
        needed = (self.root / "opt/spotify-dac/previous-backup").read_text().strip()
        for _ in range(7):
            self.start(sys.executable, "-B", self.clone / "bin/dac-backup")
        self.assertTrue((self.root / "var/backups/spotify-dac" / needed).exists())


class OldUpdateButton(FakeBox):
    """rpi-1 has the version b1b4ce5. Its Update button copies only web/ and radio/: it must refuse this version."""

    def test_the_old_code_does_not_install_the_new_structure(self):
        old = subprocess.run(["git", "-C", str(PROJECT), "show", "b1b4ce5:web/api/update.py"], capture_output=True, text=True, check=False)
        common = subprocess.run(["git", "-C", str(PROJECT), "show", "b1b4ce5:web/api/common.py"], capture_output=True, text=True, check=False)
        if old.returncode or common.returncode:
            self.skipTest("the history is not here")
        package = self.dir / "old/api"
        package.mkdir(parents=True)
        for name, text in (("__init__.py", ""), ("update.py", old.stdout), ("common.py", common.stdout)):
            (package / name).write_text(text)
        opt = self.dir / "opt"
        for name in ("web", "radio"):
            (opt / name).mkdir(parents=True)
            (opt / name / "page").write_text("old")
        self.publish({"config.example": "newer\n"})
        script = f"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, {str(self.dir / 'old')!r})
from api import update
update.WEB_DIR, update.RADIO_DIR = Path({str(opt / 'web')!r}), Path({str(opt / 'radio')!r})
update.RESULT_FILE, update.CHECK_FILE = Path({str(self.dir / 'code.update')!r}), Path({str(self.dir / 'code.check')!r})
update.read_config = lambda: {{"SOURCE_DIR": {str(self.clone)!r}}}
update._restart = lambda: sys.exit("restarted")
class Request:
    json = staticmethod(lambda: {{"confirm": True}})
update.post_update(Request)
while update._lock.locked():
    time.sleep(0.05)
print(json.dumps(update.get_status(None)[1]["last_update"]))
"""
        done = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, check=True)
        result = json.loads(done.stdout.splitlines()[-1])
        self.assertEqual(result["state"], "failed")
        self.assertIn("does not start on this device", result["reason"])
        self.assertEqual([p.name for p in sorted((opt / "web").iterdir())], ["page"])
        self.assertEqual((opt / "radio/page").read_text(), "old")


class Uninstalling(FakeBox):
    def test_it_keeps_the_settings_unless_they_are_to_go_too(self):
        clean = set(self.snapshot())
        self.install()
        self.boot()
        (self.root / "var/lib/soloist").mkdir()
        self.start("bash", self.clone / "uninstall.sh", ok=False, answer="no\n")
        self.assertIn("soloist", self.services())
        self.start("bash", self.clone / "uninstall.sh", answer="yes\n")
        left = {name for name in set(self.snapshot()) - clean }
        self.assertTrue(all(name.startswith(("etc/spotify-dac/", "var/lib/", "boot/firmware/config.txt.")) for name in left), left)
        self.assertIn("etc/spotify-dac/config", left)
        self.assertEqual((self.root / "boot/firmware/config.txt").read_text(), CONFIG_TXT)
        self.assertEqual(self.services(), {"nespi-power"})  # it keeps the case powered until the box is switched off
        self.assertEqual(self.services("enabled"), set())
        self.install()  # and back again, with the settings that were kept
        self.start("bash", self.clone / "uninstall.sh", "--purge", answer="yes\n")
        left = {name for name in set(self.snapshot()) - clean }
        self.assertEqual(left, {"boot/firmware/config.txt.spotify-dac.bak"})


if __name__ == "__main__":
    unittest.main()
