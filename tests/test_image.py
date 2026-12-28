"""The image for the SD card: its first start, what must not be in it, and the list for Raspberry Pi Imager. No Pi needed:
python3 -m unittest discover -s tests -p test_image.py
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import test_setup  # noqa: E402
from dac import settings  # noqa: E402
from dac.api import auth  # noqa: E402
from dac.setup import questions  # noqa: E402

IMAGE = HERE.parent / "image"
KEY = "key-secret-1"


class FirstStart(test_setup.FakeBox):
    def setUp(self):
        super().setUp()
        self.env["SPOTIFY_DAC_SOURCE"] = str(self.clone)
        self.card = self.root / "boot/firmware/spotify-dac.conf"
        self.problem = self.root / "boot/firmware/spotify-dac-problem.txt"
        self.done = self.root / "var/lib/spotify-dac-image/done"
        self.issue = self.root / "run/issue.d/spotify-dac.issue"
        self.wizard = self.root / "var/lib/spotify-dac-setup/wizard.json"
        shutil.copy(IMAGE / "card.answers", self.card)
        (self.fake / "packages").write_text("\n".join(("curl ca-certificates git openssl alsa-utils pipewire pipewire-pulse wireplumber dbus-user-session "
                                                       "pulseaudio-utils libpulse0 python3-libgpiod mpv shairport-sync avahi-daemon").split()) + "\n")
        (self.fake / "bin/cloud-init").symlink_to(HERE / "fakeroot/fake")
        self.boot_settings("usb")

    def boot_settings(self, output):
        """As the build leaves them."""
        code = ("from types import SimpleNamespace\nfrom dac.setup.steps import BootConfig\n"
                f"BootConfig.write(BootConfig().wanted(SimpleNamespace(values={{'AUDIO_OUTPUT': {output!r}}})))")
        subprocess.run([sys.executable, "-B", "-c", code], cwd=self.clone, env=self.env, check=True)

    def fill_in(self, **answers):
        text = self.card.read_text()
        for key, value in answers.items():
            text, count = re.subn(rf'^{key}=""$', lambda _, line=f'{key}="{value}"': line, text, flags=re.M)
            self.assertEqual(count, 1, key)
        self.card.write_text(text)

    def first_start(self, code=0):
        (self.fake / "calls").write_text("")
        done = subprocess.run([sys.executable, "-B", str(IMAGE / "first-start")], env=self.env, capture_output=True, text=True, check=False)
        output = done.stdout + done.stderr
        self.assertEqual((done.returncode, self.done.exists()), (code, code == 0), output)
        return output

    def config(self):
        return settings.parse_answers((self.root / "etc/spotify-dac/config").read_text())

    def test_the_screen_of_a_box_that_was_set_up_just_before_the_power_went_off(self):
        self.first_start()
        state = self.root / "run/spotify-dac-console/setup"
        state.write_text("a problem of an earlier try")
        self.first_start()
        self.assertFalse(state.exists())
        self.assertNotIn("not set up", self.issue.read_text())

    def test_an_empty_card_gives_a_box_with_radio_and_airplay(self):
        self.first_start()
        config = self.config()
        self.assertEqual([config[key] for key in ("SPOTIFY_ENABLED", "RADIO_ENABLED", "AIRPLAY_ENABLED", "AUDIO_OUTPUT", "HOTSPOT_ENABLED")],
                         ["no", "yes", "yes", "usb", "no"])
        self.assertIsNotNone(self.version())
        self.assertFalse(self.card.exists() or self.problem.exists())
        self.assertNotRegex(self.calls(), r"(?m)^(apt-get|systemctl reboot)")  # works without internet, and needs no restart
        self.assertTrue(re.match(r"(systemctl show .*\n|agetty --reload\n)*cloud-init status --wait\n", self.calls()), self.calls())

    def test_a_connected_screen_says_how_far_it_is(self):
        self.hook("cloud-init", "(root / 'fake/screen-1').write_text((root / 'run/issue.d/spotify-dac.issue').read_text())")
        self.first_start()
        self.assertIn(": being set up", (self.fake / "screen-1").read_text())
        self.assertIn(": waiting for you", self.issue.read_text())

    def test_the_app_opens_with_its_questions(self):
        self.hook("cloud-init", "assert not (root / 'var/lib/spotify-dac-setup/wizard.json').exists()")
        self.first_start()
        self.assertEqual(json.loads(self.wizard.read_text()), {"state": "new"})
        self.wizard.unlink()  # they are answered
        self.first_start()
        self.assertFalse(self.wizard.exists())

    def test_also_after_a_first_try_that_did_not_succeed(self):
        (self.fake / "fail").write_text("openssl req\n")
        self.first_start(code=1)
        (self.fake / "fail").unlink()
        self.first_start()
        self.assertTrue(self.wizard.exists())

    def test_a_restart_belongs_to_the_setup(self):
        self.fill_in(AUDIO_HAT_OVERLAY="iqaudio-dacplus")
        self.first_start()
        self.assertIn("systemctl reboot", self.calls())
        self.assertIn(": being set up", self.issue.read_text())

    def test_a_connected_screen_says_what_is_wrong_but_no_values(self):
        self.card.write_text(f'WEB_PORT="{KEY}"\n')
        self.first_start(code=2)
        self.assertIn(KEY, self.problem.read_text())
        shown = " ".join(self.issue.read_text().split())
        self.assertIn("not set up yet", shown)
        self.assertIn("WEB_PORT must be", shown)
        self.assertNotIn(KEY, shown)

    def test_a_key_in_the_wrong_place_is_not_on_the_screen(self):
        self.card.write_text("ABCD2345===\n")
        self.first_start(code=2)
        self.assertIn("ABCD2345", self.problem.read_text())
        self.assertIn("not a setting", self.issue.read_text())
        self.assertNotIn("ABCD2345", self.issue.read_text())

    def test_a_new_try_does_not_hide_the_problem(self):
        (self.fake / "fail").write_text("useradd\n")
        self.first_start(code=1)
        self.assertIn("The user could not be created", self.issue.read_text())
        self.hook("cloud-init", "(root / 'fake/screen-2').write_text((root / 'run/issue.d/spotify-dac.issue').read_text())")
        (self.fake / "fail").unlink()
        self.first_start()
        self.assertIn("The user could not be created", (self.fake / "screen-2").read_text())
        self.assertNotIn("The user could not be created", self.issue.read_text())

    def test_the_answers_on_the_card_turn_things_on(self):
        self.fill_in(DEVICE_NAME="Kitchen", AUDIO_HAT_OVERLAY="iqaudio-dacplus", SOLOIST_API_KEY=KEY, HOTSPOT_PASSWORD="hotspot-secret")
        output = self.first_start()
        config = self.config()
        self.assertEqual([config[key] for key in ("DEVICE_NAME", "AUDIO_OUTPUT", "AUDIO_HAT_OVERLAY", "SPOTIFY_ENABLED", "HOTSPOT_ENABLED")],
                         ["Kitchen", "hat", "iqaudio-dacplus", "yes", "yes"])
        self.assertIn("dtoverlay=iqaudio-dacplus", (self.root / "boot/firmware/config.txt").read_text())
        self.assertIn("systemctl reboot", self.calls())
        for secret in (KEY, "hotspot-secret"):
            self.assertNotIn(secret, output)
            self.assertNotIn(secret, (self.root / "var/log/spotify-dac-install.log").read_text())
        self.assertFalse(self.card.exists())
        self.assertFalse((self.root / "run/spotify-dac-first-start.conf").exists())

    @unittest.skipUnless(hasattr(hashlib, "scrypt"), "this Python has no scrypt (the Pi's has)")
    def test_a_password_for_the_app(self):
        self.fill_in(WEB_PASSWORD="app-secret")
        self.assertNotIn("app-secret", self.first_start())
        saved = json.loads((self.root / "etc/spotify-dac/web.json").read_text())
        self.assertTrue(saved["use_password"])
        self.assertTrue(auth.check_password("app-secret", saved["password"]))

    def test_quotes_of_a_text_editor_and_windows_lines(self):
        self.card.write_bytes("\ufeffDEVICE_NAME=“Kitchen”\r\nCASE=\"nespi\"\r\n".encode())
        self.first_start()
        self.assertEqual((self.config()["DEVICE_NAME"], self.config()["CASE"]), ("Kitchen", "nespi"))

    def test_a_mistake_on_the_card_is_told_on_the_card(self):
        for text, reason in (('DEVICE_NAME="Kitchen\n', "line 1"), ('AUDIO_HAT_OVERLAY="other-card"\n', "iqaudio-dacplus"),
                             ('HOTSPOT_PASSWORD="short"\n', "8"), ('COLOUR="red"\n', "COLOUR")):
            with self.subTest(text):
                self.card.write_text(text)
                self.first_start(code=2)
                self.assertIn(reason, self.problem.read_text())
                self.assertTrue(self.card.exists())
                self.assertIsNone(self.version())
        self.card.write_text('DEVICE_NAME="Kitchen"\n')  # corrected
        self.first_start()
        self.assertFalse(self.problem.exists())

    def test_it_tries_again_after_a_failure(self):
        self.fill_in(DEVICE_NAME="Kitchen")
        (self.fake / "fail").write_text("useradd\n")
        self.first_start(code=1)
        self.assertTrue(self.card.exists() and self.problem.exists())
        self.assertFalse((self.root / "run/spotify-dac-first-start.conf").exists())
        (self.fake / "fail").unlink()
        self.first_start()
        self.assertEqual(self.config()["DEVICE_NAME"], "Kitchen")
        self.assertFalse(self.problem.exists())

    def test_a_power_cut_before_the_answers_are_gone(self):
        self.fill_in(DEVICE_NAME="Kitchen", AUDIO_HAT_OVERLAY="iqaudio-dacplus", HOTSPOT_PASSWORD="hotspot-secret")
        answers = self.card.read_text()
        self.first_start()
        before = self.snapshot()
        for left in (answers, "#" * len(answers)):
            self.card.write_text(left)
            self.first_start()
            self.assertFalse(self.card.exists())
            self.assertRegex(self.calls(), r"\A(systemctl show .* spotify-dac-web\.service\n|agetty --reload\n)*\Z")  # only for the screen
            self.assertEqual(self.snapshot(), before)

    @unittest.skipIf(os.geteuid() == 0, "root can write everything")
    def test_a_card_that_cannot_be_written(self):
        self.fill_in(AUDIO_HAT_OVERLAY="iqaudio-dacplus")
        self.card.chmod(0o400)
        self.assertIn("still on the card", self.first_start())
        self.assertIn("systemctl reboot", self.calls())

    def test_an_unexpected_error_is_told_on_the_card(self):
        shutil.rmtree(self.clone / ".git")
        (self.clone / ".git").write_text("damaged")
        self.first_start(code=1)
        self.assertIn("not set up yet", self.problem.read_text())
        self.assertTrue(self.card.exists())
        self.assertRegex(self.issue.read_text(), r"Unexpected error: \w+\.\n")
        self.assertNotIn(str(self.dir), self.issue.read_text())

    def test_the_same_problem_is_written_once(self):
        (self.fake / "fail").write_text("useradd\n")
        self.first_start(code=1)
        os.utime(self.problem, (1, 1))
        self.first_start(code=1)
        self.assertEqual(self.problem.stat().st_mtime, 1)

    def test_a_card_in_another_encoding(self):
        self.card.write_bytes('WEB_PASSWORD="Küche"\n'.encode("latin-1"))
        self.first_start(code=2)
        self.assertIn("UTF-8", self.problem.read_text())

    def test_the_first_update_works(self):
        self.first_start()
        new = self.publish({"config.example": "# newer\n"})
        self.dac("update")
        self.assertEqual(self.version(), new[:12])


class Files(unittest.TestCase):
    def test_the_answers_files_are_right(self):
        self.assertEqual(set("".join(settings.parse_answers((IMAGE / "card.answers").read_text()).values())), set())
        self.assertLessEqual(set(settings.parse_answers((IMAGE / "box.answers").read_text())), set(settings.SETTINGS) | settings.ANSWERS)
        for name, _ in questions.HATS:
            self.assertIn(name, (IMAGE / "card.answers").read_text())

    def test_the_note_on_the_card(self):
        """Every computer can show it: simple letters, short lines. And what it says is still so."""
        note = (IMAGE / "open-me.txt").read_text(encoding="ascii")
        self.assertLessEqual(max(map(len, note.splitlines())), 80)
        self.assertIn(f"https://kitchen.local:{settings.SETTINGS['WEB_PORT'].default}", note)
        self.assertIn('"spotify-dac-problem.txt"', note)
        self.assertIn('"$ROOT/boot/firmware/OPEN-ME.txt"', (IMAGE / "build.sh").read_text())
        self.assertNotIn("Spotify", note)  # the public name will be another one

    def test_wrong_answers_are_not_tried_again(self):
        code = re.search(r"^WRONG_ANSWERS = (\d+)", (IMAGE / "first-start").read_text(), re.M).group(1)
        self.assertIn(f"RestartPreventExitStatus={code}\n", (IMAGE / "spotify-dac-first-start.service").read_text())


class Check(unittest.TestCase):
    """image/check.sh finds what must not be in the image."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="image-"))
        self.addCleanup(shutil.rmtree, self.root)
        for name in ("etc/systemd/system/timers.target.wants/spotify-dac-first-start.timer", "usr/local/lib/spotify-dac-image/first-start",
                     "usr/local/lib/spotify-dac-image/box.answers", "boot/firmware/spotify-dac.conf", "boot/firmware/OPEN-ME.txt",
                     "usr/local/src/spotify-dac/install.sh", "usr/local/src/spotify-dac/dac/console.py",
                     "usr/bin/mpv", "usr/bin/shairport-sync", "usr/bin/wireplumber"):
            self.put(name)
        self.put("etc/machine-id", "uninitialized\n")
        self.put("etc/passwd", "root:x:0:0::/root:/bin/bash\n")
        self.put("etc/ssh/sshd_config")
        self.put("boot/firmware/config.txt", "[all]\ndtparam=audio=off\n")
        self.put("usr/local/src/spotify-dac/.git/config", '[remote "origin"]\n\turl = https://github.com/x/y.git\n')
        for folder in ("root", "home", "var/lib"):
            (self.root / folder).mkdir(parents=True)

    def put(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def check(self):
        done = subprocess.run(["bash", str(IMAGE / "check.sh"), str(self.root)], capture_output=True, text=True, check=False)
        return done.returncode, done.stdout + done.stderr

    def test_a_clean_image(self):
        (self.root / "root/.ssh").mkdir()  # the official image has it, empty
        self.assertEqual(self.check(), (0, "The image is clean.\n"))

    def test_the_project_itself_is_clean(self):
        """The whole project is in the image, with its tests."""
        names = subprocess.run(["git", "-C", str(HERE.parent), "ls-files", "-z"], capture_output=True, text=True, check=True).stdout.split("\0")
        for name in filter(None, names):
            target = self.root / "usr/local/src/spotify-dac" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(HERE.parent / name, target)
        self.assertEqual(self.check(), (0, "The image is clean.\n"))

    def test_what_must_not_be_there(self):
        kind = "PRIVATE KEY"  # in two parts, so that this file is not found itself
        for name, text in (("etc/ssh/ssh_host_rsa_key", ""), ("usr/local/bin/soloist", ""), ("opt/x/soloist", ""), ("etc/spotify-dac/config", ""),
                           ("etc/machine-id", "0123\n"), ("etc/ssl/private/x.key", f"-----BEGIN {kind}-----\n"), ("root/.ssh/authorized_keys", ""),
                           ("etc/NetworkManager/system-connections/home.nmconnection", ""),
                           ("usr/local/src/spotify-dac/.git/config", "url = https://token@github.com/x/y.git\n")):
            with self.subTest(name):
                before = (self.root / name).read_text() if (self.root / name).exists() else None
                self.put(name, text)
                code, output = self.check()
                self.assertEqual(code, 1, output)
                self.assertIn("not clean", output)
                if before is None:
                    top = self.root / name
                    top.unlink()
                    while not any(top.parent.iterdir()) and top.parent.name not in ("root", "home", "lib"):
                        top = top.parent
                        top.rmdir()
                else:
                    self.put(name, before)
        self.assertEqual(self.check()[0], 0)

    def test_what_must_be_there(self):
        (self.root / "usr/bin/mpv").unlink()
        code, output = self.check()
        self.assertEqual(code, 1)
        self.assertIn("/usr/bin/mpv is missing", output)


class ImagerList(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="image list-"))  # with a space, as in "Application Support"
        self.addCleanup(shutil.rmtree, self.dir)
        self.image = self.dir / "dac-image-1.img.xz"
        self.image.write_bytes(b"packed")
        text = self.make("facts", "--image", self.image, "--extract-size", "123", "--extract-sha256", "ab" * 32, "--base", "base.img.xz").stdout
        (self.dir / "dac-image-1.json").write_text(text)

    def make(self, *args):
        return subprocess.run([sys.executable, "-B", str(IMAGE / "make_list.py"), *map(str, args)], capture_output=True, text=True, check=False)

    def test_the_list_for_this_computer(self):
        done = self.make("local", self.image)
        self.assertEqual(done.returncode, 0, done.stderr)
        found = json.loads((self.dir / "spotify-dac.rpi-imager-manifest").read_text())
        entry = found["os_list"][0]["subitems"][0]
        self.assertEqual(found["os_list"][0]["name"], "Media player OS")
        self.assertEqual((entry["extract_size"], entry["image_download_size"], entry["init_format"]), (123, 6, "cloudinit-rpi"))
        self.assertTrue(entry["url"].startswith("file:///") and " " not in entry["url"])
        self.assertEqual(set(entry["devices"]), {tag for device in found["imager"]["devices"] for tag in device["tags"]})

    def test_a_damaged_download(self):
        self.image.write_bytes(b"other")
        done = self.make("local", self.image)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("damaged", done.stderr)


if __name__ == "__main__":
    unittest.main()
