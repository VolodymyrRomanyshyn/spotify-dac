"""The setup page of the app, on the side of the box: the answers, the sound card, the melody, a whole run of the setup, and the
saved settings. No Pi needed: python3 -m unittest discover -s tests -p test_wizard.py
"""
import base64
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")

import fakes  # noqa: E402
import test_setup  # noqa: E402
from dac import backup_file, paths, sealed, settings, soundcard, system, wizard  # noqa: E402
from dac.api import auth  # noqa: E402
from dac.setup import steps  # noqa: E402
from dac.setup.box import undo_settings  # noqa: E402
from test_live_page import ENGINE  # noqa: E402

fakes.scrypt_for_a_mac()
KEY = "soloist-key-1234"
HASH = f"scrypt${'0a' * 16}${'0b' * 32}"  # this Mac may have no scrypt
HAT = {"AUDIO_OUTPUT": "hat", "AUDIO_HAT_OVERLAY": "iqaudio-dacplus"}
CARDS = """ 0 [Headphones     ]: bcm2835_headpho - bcm2835 Headphones
                      bcm2835 Headphones
 1 [Mic            ]: USB-Audio - Mic
                      A Microphone at usb-0000:01:00.0-1.1, full speed
 2 [E30            ]: USB-Audio - E30
                      Topping E30 at usb-0000:01:00.0-1.3, high speed
"""


class BoxFolder(unittest.TestCase):
    """A folder that is the disk of a box, for the functions that run in this program."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        inside = {name: self.root / str(value).split("root-for-tests/", 1)[-1] for name, value in vars(paths).items()
                  if isinstance(value, Path) and "root-for-tests/" in str(value)}
        for name, value in {**inside, "ROOT": self.root}.items():
            patch = unittest.mock.patch.object(paths, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = unittest.mock.patch.object(auth, "AUTH_FILE", paths.PASSWORD)
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@unittest.skipIf(paths.ROOT == Path("/"), "only without a real box")
class AnswerTests(BoxFolder):
    def setUp(self):
        super().setUp()
        self.write("etc/spotify-dac/config", 'DEVICE_NAME="Box"\nSPOTIFY_ENABLED="no"\nRADIO_ENABLED="yes"\nAUDIO_OUTPUT="usb"\n'
                   'CASE="none"\nUPDATE_TRIGGER="boot"\nPOWER_PIN="3"\nRESET_PIN="2"\nFAN_PIN="21"\n')
        self.write("opt/spotify-dac/current/version.json")  # it is installed
        self.password = unittest.mock.patch.object(wizard.auth, "AUTH_FILE", self.root / "etc/spotify-dac/web.json")
        self.password.start()
        self.addCleanup(self.password.stop)

    def refused(self, **answers):
        with self.assertRaises(settings.SettingError) as error:
            wizard.check(answers)
        return str(error.exception)

    def test_only_what_the_page_asks(self):
        for key in ("SOURCE_DIR", "WEB_PORT", "GPIO_CHIP", "SOLOIST_WS_PORT", "UPDATE_TRIGGER", "DAC_SINK_PATTERN", "PATH", ""):
            self.assertIn("nobody has asked", self.refused(**{key: "/tmp/x"}), key)

    def test_values_that_cannot_be_used(self):
        for key, value in (("DEVICE_NAME", ""), ("DEVICE_NAME", "x" * 33), ("DEVICE_NAME", 'a"b'), ("DEVICE_NAME", "$(reboot)"), ("DEVICE_NAME", "two\nlines"),
                           ("DEVICE_NAME", "half \ud83d"), ("DEVICE_NAME", None), ("DEVICE_NAME", ["a"]), ("RADIO_ENABLED", True), ("ACCENT_COLOR", "pink"),
                           ("AUDIO_OUTPUT", "hdmi"), ("AUDIO_HAT_OVERLAY", "vc4-kms-v3d"), ("AUDIO_HAT_OVERLAY", "iqaudio-dacplus\ndtparam=x"),
                           ("POWER_PIN", "28"), ("POWER_PIN", "-1"), ("FAN_PIN", "x"), ("WEB_USE_PASSWORD", "maybe"), ("WEB_PASSWORD", "a\0b")):
            text = self.refused(**{key: value})
            self.assertNotIn("_", text)  # the texts are for people
        self.assertIn("Device name", self.refused(DEVICE_NAME=""))
        self.assertIn("object", self.assertRaises(settings.SettingError, wizard.check, ["a"]) or "object")

    def test_a_sound_card_on_the_pins(self):
        self.assertEqual(self.refused(AUDIO_OUTPUT="hat"), "Choose the sound card.")
        given = wizard.check({**HAT, "CASE": "nespi", "FAN_ENABLED": "yes"})
        self.assertEqual([given[key] for key in ("POWER_PIN", "RESET_PIN", "FAN_PIN")], ["17", "27", "22"])
        self.assertIn("GPIO 3 is used by the sound card", self.refused(**HAT, CASE="nespi", POWER_PIN="3"))
        self.assertIn("GPIO 14 is used for both", self.refused(CASE="nespi", RESET_PIN="14"))
        self.assertNotIn("AUDIO_HAT_OVERLAY", wizard.check({"AUDIO_OUTPUT": "usb", "AUDIO_HAT_OVERLAY": "iqaudio-dacplus"}))

    def test_a_new_case_updates_at_power_off(self):
        self.assertEqual(wizard.check({"CASE": "nespi"})["UPDATE_TRIGGER"], "poweroff")
        self.write("etc/spotify-dac/config", 'CASE="nespi"\nUPDATE_TRIGGER="none"\n')
        self.assertNotIn("UPDATE_TRIGGER", wizard.check({"CASE": "nespi"}))

    def test_something_must_play(self):
        self.assertIn("at least one", self.refused(SPOTIFY_ENABLED="no", RADIO_ENABLED="no", AIRPLAY_ENABLED="no"))

    def test_the_key(self):
        self.assertIn("Paste the key", self.refused(SPOTIFY_ENABLED="yes"))
        self.assertIn("Paste the key", self.refused(SPOTIFY_ENABLED="yes", SOLOIST_API_KEY="  "))
        text = self.refused(SPOTIFY_ENABLED="yes", SOLOIST_API_KEY='secret"part')
        self.assertNotIn("secret", text)
        self.assertEqual(wizard.check({"SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": f" {KEY} "})["SOLOIST_API_KEY"], KEY)
        self.assertNotIn("SOLOIST_API_KEY", wizard.check({"SPOTIFY_ENABLED": "no", "SOLOIST_API_KEY": "x"}))
        self.write("etc/spotify-dac/soloist.env", f'SOLOIST_API_KEY="{KEY}"\n')
        self.assertNotIn("SOLOIST_API_KEY", wizard.check({"SPOTIFY_ENABLED": "yes"}))  # the stored one stays

    def test_the_password_of_the_app(self):
        for typed in ({}, {"WEB_PASSWORD": ""}, {"WEB_PASSWORD": "1234567"}):
            self.assertIn("at least 8", self.refused(WEB_USE_PASSWORD="yes", **typed))
        self.assertEqual(wizard.check({"WEB_USE_PASSWORD": "yes", "WEB_PASSWORD": "12345678"})["WEB_PASSWORD"], "12345678")
        self.assertEqual(wizard.check({"WEB_USE_PASSWORD": "no", "WEB_PASSWORD": "12345678"}), {"WEB_USE_PASSWORD": "no"})
        self.write("etc/spotify-dac/web.json", json.dumps({"use_password": True, "password": HASH}))
        self.assertEqual(wizard.check({"WEB_USE_PASSWORD": "yes"}), {"WEB_USE_PASSWORD": "yes"})
        self.assertIn("at least 8", self.refused(WEB_USE_PASSWORD="yes", WEB_PASSWORD="short"))
        self.write("etc/spotify-dac/web.json", "{")  # nobody can sign in with that one
        self.assertIn("at least 8", self.refused(WEB_USE_PASSWORD="yes"))

    def test_the_password_of_the_hotspot(self):
        self.assertIn("8 to 63", self.refused(HOTSPOT_ENABLED="yes"))
        self.assertIn("8 to 63", self.refused(HOTSPOT_ENABLED="yes", HOTSPOT_PASSWORD="short"))
        self.assertNotIn("HOTSPOT_PASSWORD", wizard.check({"HOTSPOT_ENABLED": "no", "HOTSPOT_PASSWORD": "short"}))
        self.write("etc/spotify-dac/hotspot.env", 'HOTSPOT_PASSWORD="12345678"\n')
        self.assertEqual(wizard.check({"HOTSPOT_ENABLED": "yes", "HOTSPOT_PASSWORD": ""}), {"HOTSPOT_ENABLED": "yes"})


@unittest.skipIf(paths.ROOT == Path("/"), "only without a real box")
class SoundCardTests(BoxFolder):
    def test_a_usb_card_that_can_play(self):
        self.assertEqual(soundcard.found(), [])
        self.write("proc/asound/cards", CARDS)
        self.write("proc/asound/card0/pcm0p/info")
        self.write("proc/asound/card1/usbid", "1234:5678")
        self.write("proc/asound/card1/pcm0c/info")
        self.assertEqual(soundcard.found(), [])  # the headphone jack of the Pi, and a microphone
        self.write("proc/asound/card2/usbid", "152a:8750")
        self.write("proc/asound/card2/pcm0p/info")
        self.assertEqual(soundcard.found(), [{"id": "usb", "title": "Topping E30"}])

    def test_a_card_on_the_pins_comes_first(self):
        self.test_a_usb_card_that_can_play()
        self.write("proc/device-tree/hat/vendor", "IQaudIO Limited www.iqaudio.com\0")
        self.write("proc/device-tree/hat/product", "Pi-DAC PRO\0")
        self.assertEqual(soundcard.found(), [{"id": "iqaudio-dacplus", "title": "IQaudIO Pi-DAC PRO"}, {"id": "usb", "title": "Topping E30"}])

    def test_only_a_sure_name_is_a_card(self):
        for product, maker, overlay in (("Pi-DAC+", "IQaudIO Limited", "iqaudio-dacplus"), ("Raspberry Pi DAC Pro", "Raspberry Pi Ltd.", "iqaudio-dacplus"),
                                        ("HiFiBerry DAC+", "HiFiBerry", "hifiberry-dacplus"), ("Digi+", "HiFiBerry", "hifiberry-digi"),
                                        ("Pi-DigiAMP+", "IQaudIO Limited", None), ("Sense HAT", "Raspberry Pi", None), ("DAC+ DSP", "HiFiBerry", None),
                                        ("Pi-DAC PRO", None, None), (None, "HiFiBerry", None), (None, None, None)):
            self.assertEqual(soundcard.overlay_of(product, maker), overlay, product)
        self.assertLessEqual({overlay for _, _, overlay in soundcard.KNOWN}, {overlay for overlay, _ in soundcard.HATS})

    def test_the_melody(self):
        data = soundcard.melody()
        self.assertEqual(len(data), 4 * int(soundcard.RATE * soundcard.SECONDS))
        self.assertLess(max(data[-4:]), 5)  # the end is silent
        calls = []

        def pacat(command, input, **more):
            calls.append((command, len(input)))
            return subprocess.CompletedProcess(command, 0, b"", b"")
        with unittest.mock.patch.object(soundcard.audio, "sink", lambda: "alsa_output.usb-E30"), unittest.mock.patch.object(soundcard.subprocess, "run", pacat), \
                unittest.mock.patch.object(soundcard, "in_session", lambda *command: list(command)):
            for level in (0, 25, 100):
                soundcard.play(level)
        self.assertEqual([re.search(r"--volume=(\d+)", " ".join(command)).group(1) for command, _ in calls], ["9830", "16384", "26214"])
        self.assertIn("--device=alsa_output.usb-E30", calls[0][0])

    def test_no_melody_without_a_card(self):
        with unittest.mock.patch.object(soundcard.audio, "sink", lambda: None), self.assertRaises(system.ApiError) as error:
            soundcard.play(25)
        self.assertEqual(error.exception.status, 409)
        self.assertTrue(soundcard._plays.acquire(blocking=False))  # the next try may play
        soundcard._plays.release()


class SetupPage(test_setup.FakeBox):
    """What the helper and the program that it starts do, on a box that is new from the image."""

    def setUp(self):
        super().setUp()
        self.answers.write_text('RADIO_ENABLED="yes"\nAIRPLAY_ENABLED="yes"\nSPOTIFY_ENABLED="no"\nAUDIO_OUTPUT="usb"\nWEB_USE_PASSWORD="no"\n')
        self.install()
        self.boot()
        self.wizard = self.root / "var/lib/spotify-dac-setup/wizard.json"
        self.set_state("new")
        self.given = self.root / "run/spotify-dac-setup-answers.json"

    def set_state(self, state):
        self.wizard.parent.mkdir(parents=True, exist_ok=True)
        self.wizard.write_text(json.dumps({"state": state}))

    def state(self):
        return json.loads(self.wizard.read_text())["state"] if self.wizard.exists() else None

    def ask(self, what, *values):
        """Runs a function of dac/wizard.py in the installed version, as the helper does. systemd-run only notes what it is to start."""
        code = (f"import json, sys\nsys.path.append({str(HERE)!r})\nimport fakes\nfakes.scrypt_for_a_mac()\nfrom dac import backup_file, updates, wizard\nfrom dac.system import ApiError\n"
                "updates._start = lambda command: print('started', *command, file=sys.stderr)\n"
                "try:\n    print(json.dumps(getattr(backup_file if sys.argv[1].startswith('file_') else wizard, sys.argv[1].removeprefix('file_'))(*json.loads(sys.argv[2]))))\n"
                "except ApiError as err:\n    print(json.dumps({'status': err.status, 'error': err.message}))")
        done = subprocess.run([sys.executable, "-B", "-c", code, what, json.dumps(values)], env=self.env, capture_output=True, text=True,
                              cwd=self.root / "opt/spotify-dac/current", check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.said = done.stderr
        return json.loads(done.stdout.splitlines()[-1])

    def mark(self):
        return self.ask("look")["mark"]

    def set_up(self, answers, ok=True):
        self.assertEqual(self.ask("start", answers, self.mark()), {"started": True})
        self.assertIn("started setup", self.said)
        self.dac("setup", ok=ok)

    def config(self):
        return settings.parse((self.root / "etc/spotify-dac/config").read_text())

    def test_a_usb_card_needs_no_restart(self):
        self.set_up({"DEVICE_NAME": "Kitchen", "AUDIO_OUTPUT": "usb", "RADIO_ENABLED": "yes", "AIRPLAY_ENABLED": "no", "SPOTIFY_ENABLED": "no",
                     "ACCENT_COLOR": "green", "WEB_USE_PASSWORD": "no"})
        self.assertEqual((self.config()["DEVICE_NAME"], self.config()["ACCENT_COLOR"]), ("Kitchen", "green"))
        self.assertNotIn("systemctl reboot", self.calls())
        self.assertEqual(self.state(), "listen")
        look = self.ask("look")
        self.assertEqual((look["state"], look["busy"], look["run"]["state"], look["run"]["kind"], look["run"]["restart"]), ("listen", False, "installed", "setup", False))
        self.assertIn("name, sources, colour", self.ask("backups")["backups"][0]["before"])
        self.assertEqual(self.ask("done"), {})
        self.assertIsNone(self.state())

    def test_a_card_on_the_pins_restarts_the_box(self):
        self.set_up({**HAT, "SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY, "HOTSPOT_ENABLED": "yes", "HOTSPOT_PASSWORD": "hotspot-secret"})
        self.assertIn("systemctl reboot", self.calls())
        self.assertIn("dtoverlay=iqaudio-dacplus", (self.root / "boot/firmware/config.txt").read_text())
        self.assertIn(KEY, (self.root / "etc/spotify-dac/soloist.env").read_text())
        self.assertTrue(self.ask("look")["run"]["restart"])
        self.boot()
        look = self.ask("look")
        self.assertEqual((look["state"], look["run"]["state"], look["run"]["restart"]), ("listen", "installed", False))

    def test_the_secrets_are_nowhere_else(self):
        self.assertEqual(self.ask("start", {"SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY, "HOTSPOT_ENABLED": "yes", "HOTSPOT_PASSWORD": "hotspot-secret"},
                                  self.mark()), {"started": True})
        self.assertNotRegex(self.said, KEY)
        self.assertEqual(self.given.stat().st_mode & 0o777, 0o600)
        self.dac("setup")
        self.assertFalse(self.given.exists())
        for path in self.root.rglob("*"):
            if path.is_file() and not path.is_symlink() and path.name not in ("soloist.env", "hotspot.env"):
                self.assertNotRegex(path.read_bytes().decode("utf-8", "replace"), f"{KEY}|hotspot-secret", path)
        self.assertNotRegex(self.output, f"{KEY}|hotspot-secret")

    def test_the_second_phone(self):
        """Its page is from before the first one has set up the box: a new one, and one that was set up already."""
        for state, name in (("new", "Kitchen"), (None, "Bathroom")):
            self.assertEqual(self.state(), state)
            old = self.mark()
            self.set_up({"DEVICE_NAME": name})
            self.ask("done")
            late = self.ask("start", {"DEVICE_NAME": "Bedroom", "WEB_USE_PASSWORD": "no"}, old)
            self.assertEqual(late["status"], 409)
            self.assertIn("meanwhile", late["error"])
            self.assertFalse(self.given.exists())
            self.assertEqual(self.config()["DEVICE_NAME"], name)
            self.assertIsNone(self.state())  # on a box that was set up already no other phone is asked anything

    def test_a_service_that_was_broken_before(self):
        """The page is there "when something does not work": what this run does not touch is not its fault."""
        self.set_up({"FAN_ENABLED": "yes"})
        (self.fake / "active/nespi-fan").unlink()
        (self.fake / "fail").write_text("systemctl restart nespi-fan\nsystemctl start nespi-fan\n")
        self.set_up({"DEVICE_NAME": "Kitchen"})
        self.assertEqual((self.config()["DEVICE_NAME"], self.ask("look")["run"]["state"]), ("Kitchen", "installed"))
        self.set_up({"DEVICE_NAME": "Bedroom", "FAN_PIN": "20"}, ok=False)  # now it is what was asked for
        reason = self.ask("look")["run"]["reason"]
        self.assertIn("The fan of the case does not start.", reason)
        self.assertIn("The box went back to the settings before", reason)
        self.assertEqual(self.config()["DEVICE_NAME"], "Kitchen")

    def test_a_wrong_key_does_not_stop_the_rest(self):
        """With and without a power cut in the middle."""
        for cut in (False, True):
            self.set_state("new")
            (self.root / "opt/spotify-dac/current/bin/BROKEN").write_text("soloist\n")
            if cut:
                (self.fake / "cut").write_text("systemctl restart spotify-dac-web\n")
            name = "Kitchen" if cut else "Bedroom"
            self.set_up({"DEVICE_NAME": name, "SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY + str(cut), **(HAT if cut else {})}, ok=not cut)
            (self.fake / "cut").unlink(missing_ok=True)
            self.boot()
            look = self.ask("look")
            self.assertEqual((look["state"], look["run"]["state"], self.config()["DEVICE_NAME"]), ("listen", "installed", name), look["run"])

    def test_while_one_runs_no_other_starts(self):
        self.assertEqual(self.ask("start", {"DEVICE_NAME": "Kitchen"}, self.mark()), {"started": True})
        self.assertEqual(self.ask("start", {"DEVICE_NAME": "Bedroom"}, self.mark())["status"], 409)
        self.assertIn("Kitchen", self.given.read_text())  # the second one has not touched them
        look = self.ask("look")
        self.assertEqual((look["busy"], look["run"]["state"], look["run"]["stage"]), (True, "running", "system"))

    def test_a_failure_puts_everything_back(self):
        before = self.snapshot()
        (self.fake / "fail").write_text("systemctl restart spotify-dac-web\nsystemctl restart nespi-power\n")
        self.set_up({"DEVICE_NAME": "Kitchen", "CASE": "nespi", "POWER_PIN": "5"}, ok=False)
        (self.fake / "fail").unlink()
        look = self.ask("look")
        self.assertEqual((look["state"], look["run"]["state"]), ("new", "failed"))
        self.assertIn("The power switch of the case does not start.", look["run"]["reason"])
        self.assertIn("systemctl stop nespi-power.service", self.calls())  # systemd would try it again and again
        after = self.snapshot()
        config = "etc/spotify-dac/config"
        self.assertEqual(settings.parse(before[config].decode()), settings.parse(after[config].decode()))
        self.assertLessEqual({"spotify-dac-web", "spotify-dac-helper"}, self.services())
        self.set_up({"DEVICE_NAME": "Kitchen"})  # and the next try can work
        self.assertEqual(self.state(), "listen")

    def test_without_internet_for_spotify(self):
        (self.root / "usr/local/bin/soloist").unlink(missing_ok=True)
        (self.fake / "fail").write_text("curl -sS\n")
        self.set_up({"DEVICE_NAME": "Kitchen", "SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY}, ok=False)
        self.assertIn("no internet", self.ask("look")["run"]["reason"])
        self.assertNotEqual(self.config()["DEVICE_NAME"], "Kitchen")
        self.assertEqual(self.state(), "new")

    def test_a_power_cut_before_the_switch(self):
        (self.fake / "cut").write_text("dac-update\n")
        self.assertEqual(self.ask("start", {"DEVICE_NAME": "Kitchen", **HAT, "SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY}, self.mark()), {"started": True})
        self.dac("setup", ok=False)
        self.assertEqual(self.config()["DEVICE_NAME"], "Kitchen")
        self.assertIn("dtoverlay", (self.root / "boot/firmware/config.txt").read_text())
        self.boot()
        look = self.ask("look")
        self.assertEqual((look["state"], look["run"]["state"], look["run"]["kind"]), ("new", "failed", "setup"))
        self.assertIn("as it was before", look["run"]["reason"])
        self.assertNotEqual(self.config()["DEVICE_NAME"], "Kitchen")
        self.assertNotIn("dtoverlay", (self.root / "boot/firmware/config.txt").read_text())
        self.assertIn("systemctl reboot", self.calls())  # the box has started with the new ones
        self.assertTrue(look["run"]["restart"])

    def test_the_box_has_started_and_does_not_finish_yet(self):
        """The app runs before "dac finish": this must not be a failure for the page, however long the power was off."""
        for number, file in enumerate(self.unfinished()[:2]):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("{}")
            record = {"state": "running", "stage": "switch", "reason": None, "from": None, "to": None, "at": 1000, "kind": "setup"}
            (self.root / "var/lib/spotify-dac/code.update").write_text(json.dumps(record))
            uptime = self.root / "proc/uptime"
            uptime.parent.mkdir(exist_ok=True)
            uptime.write_text("40.5 100.0\n")
            self.assertEqual(self.ask("look")["run"]["state"], "running")
            uptime.write_text("4000.5 100.0\n")
            run = self.ask("look")["run"]
            self.assertEqual((run["state"], run["reason"]), ("failed", "It stopped in the middle. Restart the box to finish it."))
            file.unlink()

    def test_the_answers_never_stay(self):
        """Also not when something from before has to be finished first, and that does not work."""
        (self.fake / "cut").write_text("systemctl restart spotify-dac-web\n")
        self.set_up({"DEVICE_NAME": "Kitchen", **HAT}, ok=False)
        self.assertTrue(self.unfinished()[0].exists())
        (self.root / "opt/spotify-dac/current/bin/BROKEN").write_text("spotify-dac-web\n")
        self.given.write_text(json.dumps({"kind": "setup", "answers": {"DEVICE_NAME": "Bedroom"}}))
        self.dac("setup", ok=False)
        self.assertNotEqual(self.config()["DEVICE_NAME"], "Bedroom")
        self.assertFalse(self.given.exists())

    def test_a_power_cut_in_the_switch(self):
        (self.fake / "cut").write_text("systemctl restart spotify-dac-web\n")
        self.assertEqual(self.ask("start", {"DEVICE_NAME": "Kitchen", **HAT}, self.mark()), {"started": True})
        self.dac("setup", ok=False)
        self.assertEqual(self.state(), "new")
        self.boot()
        look = self.ask("look")
        self.assertEqual((look["state"], look["run"]["state"], look["run"]["kind"]), ("listen", "installed", "setup"))
        self.assertEqual(self.config()["DEVICE_NAME"], "Kitchen")

    def test_an_update_does_not_lead_into_the_setup(self):
        self.set_state("listen")
        self.ask("done")
        self.publish()
        self.dac("update")
        self.assertIsNone(self.state())
        self.assertIsNone(self.ask("look")["run"])  # an update is not a run of this page

    def test_the_settings_in_a_terminal_are_a_setup_too(self):
        self.install()  # with an answers file nobody was asked
        self.assertEqual(self.state(), "new")
        code = ("import sys\nfrom dac import cli\ncli.terminal = lambda: True\ncli.with_questions = lambda box, always: box.set_answers({'DEVICE_NAME': 'Kitchen'})\n"
                "cli.report = lambda *more: None\nsys.argv[1:] = ['settings']\nsys.exit(cli.main())")
        done = subprocess.run([sys.executable, "-B", "-c", code], env=self.env, capture_output=True, text=True, cwd=self.root / "opt/spotify-dac/current", check=False)
        self.assertEqual(self.config()["DEVICE_NAME"], "Kitchen", done.stdout + done.stderr)
        self.assertIsNone(self.state())

    def test_the_command_alone_does_nothing(self):
        before = self.snapshot()
        self.assertIn("sudo dac settings", self.dac("setup", ok=False))
        self.assertEqual(self.snapshot(), before)

    def test_answers_that_became_wrong_are_told_in_the_app(self):
        self.given.write_text(json.dumps({"kind": "setup", "answers": {"POWER_PIN": "99", "CASE": "nespi"}}))
        self.dac("setup", ok=False)
        self.assertIn("POWER_PIN", self.record()["reason"])

    # ---------- the saved settings ----------

    def test_back_to_the_settings_before(self):
        web, clone = self.root / "etc/spotify-dac/web.json", self.config()["SOURCE_DIR"]
        web.write_text(json.dumps({"use_password": True, "password": HASH}) + "\n")
        self.set_up({"DEVICE_NAME": "Kitchen", **HAT, "SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY, "WEB_USE_PASSWORD": "no"})
        self.boot()
        self.ask("done")
        saved = self.ask("backups")["backups"]
        self.assertEqual([entry["kind"] for entry in saved], ["auto"])
        self.assertEqual(saved[0]["before"], "name, sound card, sources, password")
        self.assertEqual(self.ask("go_back", saved[0]["name"]), {"started": True})
        self.dac("setup")
        self.assertIn("systemctl reboot", self.calls())
        config = self.config()
        self.assertNotEqual(config["DEVICE_NAME"], "Kitchen")
        self.assertEqual((config["AUDIO_OUTPUT"], config["SPOTIFY_ENABLED"], config["SOURCE_DIR"]), ("usb", "no", clone))
        self.assertEqual(json.loads(web.read_text())["password"], HASH)
        self.assertNotIn("dtoverlay=iqaudio", (self.root / "boot/firmware/config.txt").read_text())
        self.assertIsNone(self.state())
        self.assertEqual(self.ask("backups")["backups"][0]["before"], "going back")
        self.assertEqual(self.ask("look")["run"]["kind"], "restore")

    def test_only_a_backup_of_the_list(self):
        for name in ("../../etc/passwd", "latest", "20200101-000000.tar.gz", "--restore"):
            self.assertEqual(self.ask("go_back", name)["status"], 404, name)
            self.assertEqual(self.ask("delete", name)["status"], 404, name)

    def test_a_backup_without_the_setup(self):
        """Settings > Setup and backup: Save now, and the bin. Nothing of the box changes, and nothing restarts."""
        self.set_state(None)
        before = self.config()
        saved = self.ask("save", " sound card e30 ")["backups"]
        self.assertEqual([(entry["kind"], entry["before"], entry["title"]) for entry in saved], [("by-hand", "", "sound card e30")])
        self.assertEqual((self.config(), self.record()["kind"]), (before, None))
        self.set_up({"DEVICE_NAME": "Kitchen"})
        self.assertEqual([entry["kind"] for entry in self.ask("backups")["backups"]], ["auto", "by-hand"])
        self.assertEqual([entry["kind"] for entry in self.ask("delete", saved[0]["name"])["backups"]], ["auto"])
        self.assertEqual(self.ask("delete", saved[0]["name"])["status"], 404)

    def test_a_name_for_a_backup(self):
        name = self.ask("save", "")["backups"][0]["name"]
        for title in ("before the party", "--restore", "-x", "\u00fcber $(id) \"'`", ""):
            self.assertEqual({entry["name"]: entry["title"] for entry in self.ask("rename", name, title)["backups"]}[name], title)
            self.assertIn(title, [entry["title"] for entry in self.ask("save", title)["backups"]])
        for title in ("x" * 41, "a\nb"):
            self.assertEqual((self.ask("rename", name, title)["status"], self.ask("save", title)["status"]), (400, 400))
        self.assertEqual(self.ask("rename", "latest", "x")["status"], 404)

    def test_what_is_in_a_backup(self):
        """The settings, and of a secret only that it is there."""
        web = self.root / "etc/spotify-dac/web.json"
        web.unlink(missing_ok=True)
        plain = self.ask("save", "")["backups"][0]["name"]
        web.write_text(json.dumps({"use_password": True, "password": HASH}) + "\n")
        self.set_up({"DEVICE_NAME": "Kitchen", **HAT, "SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY, "HOTSPOT_ENABLED": "yes", "HOTSPOT_PASSWORD": "very secret 1"})
        self.boot()
        full = self.ask("save", "")["backups"][0]["name"]
        look = self.ask("look_into", plain)
        self.assertEqual((look["card"], look["password"], look["api_key_set"], look["hotspot_password_set"]), ("usb", None, False, False))
        look = self.ask("look_into", full)
        self.assertEqual((look["card"], look["password"], look["api_key_set"], look["hotspot_password_set"]), ("iqaudio-dacplus", True, True, True))
        self.assertEqual((look["answers"]["DEVICE_NAME"], set(look["answers"])), ("Kitchen", set(wizard.KEYS)))
        for secret in (KEY, HASH, "very secret 1"):
            self.assertNotIn(secret, json.dumps(look))
        self.assertEqual(self.ask("look_into", "../config")["status"], 404)

    def test_a_backup_without_settings(self):
        """From before the installation, for example. Going back must not lead to the defaults."""
        config = self.root / "etc/spotify-dac/config"
        there = config.read_text()
        config.unlink()
        self.dac_backup()
        config.write_text(there)
        name = self.ask("backups")["backups"][0]["name"]
        self.assertEqual((self.ask("look_into", name)["status"], self.ask("go_back", name)["status"]), (409, 409))

    def dac_backup(self):
        subprocess.run([sys.executable, "-B", str(self.root / "opt/spotify-dac/current/bin/dac-backup")], env=self.env, check=True, capture_output=True)

    def test_no_backup_is_saved_or_deleted_while_the_box_works(self):
        saved = self.ask("save", "")["backups"]
        self.assertEqual(self.ask("start", {"DEVICE_NAME": "Kitchen"}, self.mark()), {"started": True})
        self.assertEqual((self.ask("save", "")["status"], self.ask("delete", saved[0]["name"])["status"]), (409, 409))
        self.assertEqual(self.ask("backups")["backups"], saved)

    def test_a_password_that_is_none(self):
        for text in ("{", "[]", "{}", '{"use_password": true}', '{"use_password": true, "password": "x"}', '{"use_password": "no"}'):
            with self.assertRaises(system.ApiError):
                wizard.password_of(text)
        self.assertEqual(json.loads(wizard.password_of('{"use_password": false, "more": 1}')), {"use_password": False})


    # ---------- the file for a new card ----------

    def test_a_new_card_becomes_the_old_box(self):
        HASH = auth.hash_password("of the owner")
        web, mine = self.root / "etc/spotify-dac/web.json", [{"id": "mine", "name": "Mine", "url": "http://example.com/a", "genre": "", "logo": "", "fallback": []}]
        stations_file = self.root / paths.STATIONS.relative_to(paths.ROOT)
        fresh = self.config()
        self.set_up({"DEVICE_NAME": "Kitchen", **HAT, "SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY, "HOTSPOT_ENABLED": "yes", "HOTSPOT_PASSWORD": "very secret 1",
                     "ACCENT_COLOR": "teal"})
        self.boot()
        web.write_text(json.dumps({"use_password": True, "password": HASH}) + "\n")
        stations_file.parent.mkdir(parents=True, exist_ok=True)
        stations_file.write_text(json.dumps(mine))
        made = self.ask("file_make", "open sesame", "of the owner")
        self.assertRegex(made["name"], r"^kitchen-\d{4}-\d\d-\d\d\.backup$")
        for secret in (KEY, HASH, "very secret 1", "Kitchen"):
            self.assertNotIn(secret.encode(), base64.b64decode(made["file"]))
        # another card
        for name in ("soloist.env", "hotspot.env", "web.json"):
            (self.root / "etc/spotify-dac" / name).unlink()
        stations_file.unlink()
        (self.root / "etc/spotify-dac/config").write_text("".join(f'{key}="{value}"\n' for key, value in fresh.items()))
        self.set_state("new")
        look = self.ask("file_look", made["file"], "open sesame")
        self.assertEqual((look["answers"]["DEVICE_NAME"], look["card"], look["password"], look["api_key_set"], look["stations"]), ("Kitchen", "iqaudio-dacplus", True, True, 1))
        for secret in (KEY, HASH, "very secret 1"):
            self.assertNotIn(secret, json.dumps(look))
        self.assertEqual(self.ask("file_restore", made["file"], "open sesame", "old")["status"], 409)
        self.assertEqual(self.ask("file_restore", made["file"], "open sesame", self.mark()), {"started": True})
        self.dac("setup")
        self.boot()
        config = self.config()
        self.assertEqual((config["DEVICE_NAME"], config["AUDIO_HAT_OVERLAY"], config["ACCENT_COLOR"], config["SOURCE_DIR"]),
                         ("Kitchen", "iqaudio-dacplus", "teal", fresh["SOURCE_DIR"]))
        self.assertIn(KEY, (self.root / "etc/spotify-dac/soloist.env").read_text())
        self.assertIn("very secret 1", (self.root / "etc/spotify-dac/hotspot.env").read_text())
        self.assertEqual(json.loads(web.read_text())["password"], HASH)
        self.assertEqual([station["id"] for station in json.loads(stations_file.read_text())], ["mine"])
        self.assertEqual((self.state(), self.ask("look")["run"]["kind"]), ("listen", "restore"))
        self.assertFalse(self.given.exists())

    def test_no_secret_in_a_file_of_a_box_without_a_password(self):
        """Everybody in the network could ask for one, with a password that they know."""
        self.set_up({"HOTSPOT_ENABLED": "yes", "HOTSPOT_PASSWORD": "very secret 1", "SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY})
        made = self.ask("file_make", "open sesame")["file"]
        inside = json.loads(sealed.unseal(base64.b64decode(made), "open sesame"))
        self.assertEqual((inside["api_key"], inside["hotspot_password"]), ("", ""))
        self.assertNotIn(KEY, json.dumps(inside))
        (self.root / "etc/spotify-dac/hotspot.env").unlink()  # another card: no hotspot without its password
        self.assertEqual(self.ask("file_look", made, "open sesame")["answers"]["HOTSPOT_ENABLED"], "no")

    def test_the_stations_go_back_when_a_file_does_not_work(self):
        stations_file = self.root / paths.STATIONS.relative_to(paths.ROOT)
        self.set_up({"FAN_ENABLED": "yes"})
        made = self.ask("file_make", "open sesame")["file"]
        self.set_up({"FAN_ENABLED": "no"})
        for before in (None, "[]\n"):
            if before is None:
                stations_file.unlink()
            else:
                stations_file.write_text(before)
            (self.root / "opt/spotify-dac/current/bin/BROKEN").write_text("nespi-fan\n")
            self.assertEqual(self.ask("file_restore", made, "open sesame", self.mark()), {"started": True})
            self.dac("setup", ok=False)
            self.assertEqual(stations_file.read_text() if stations_file.exists() else None, before)


    # ---- the secrets of a box that was open ----

    SECRETS = {"HOTSPOT_ENABLED": "yes", "HOTSPOT_PASSWORD": "very secret 1", "SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY}
    BOTH = ["HOTSPOT_PASSWORD", "SOLOIST_API_KEY"]

    def start_file(self, **content):
        """Starts to restore a file that somebody has made on their own."""
        file = json.dumps({"version": 1, "at": 1, "settings": {}, "stations": [], **content}).encode()
        self.assertEqual(self.ask("file_restore", base64.b64encode(sealed.seal(file, "open sesame")).decode(), "open sesame", self.mark()), {"started": True})

    def close(self, password):
        """Sets a password of the app as a stranger can do it. This Python may have no scrypt for "dac setup"."""
        self.start_file(password=json.dumps({"use_password": True, "password": auth.hash_password(password)}))
        self.dac("setup")

    def in_a_file(self, app_password):
        made = self.ask("file_make", "open sesame", app_password)
        content = json.loads(sealed.unseal(base64.b64decode(made["file"]), "open sesame"))
        return content["api_key"], content["hotspot_password"], made["without"]

    def test_a_stranger_cannot_close_the_box_to_get_its_secrets(self):
        self.set_up(self.SECRETS)
        self.close("of a stranger")
        self.assertEqual(self.in_a_file("of a stranger"), ("", "", self.BOTH))
        # a run that types another key and fails: the old one is back, and still left out
        (self.root / "opt/spotify-dac/current/bin/BROKEN").write_text("nespi-fan\n")
        self.set_up({"SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": "another-key-5678", "FAN_ENABLED": "yes"}, ok=False)
        (self.root / "opt/spotify-dac/current/bin/BROKEN").unlink()
        self.assertIn(KEY, (self.root / "etc/spotify-dac/soloist.env").read_text())
        self.assertEqual(self.in_a_file("of a stranger"), ("", "", self.BOTH))
        # the owner types the same key again
        self.set_up({"SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": KEY})
        self.assertEqual(self.in_a_file("of a stranger"), (KEY, "", ["HOTSPOT_PASSWORD"]))

    def test_an_older_key_out_of_a_backup_is_left_out_too(self):
        self.set_up(self.SECRETS)
        name = self.ask("save", "")["backups"][0]["name"]
        self.set_up({"SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": "another-key-5678"})
        self.close("of a stranger")
        self.set_up({"SPOTIFY_ENABLED": "yes", "SOLOIST_API_KEY": "key-of-a-stranger"})
        self.assertEqual(self.in_a_file("of a stranger"), ("key-of-a-stranger", "", ["HOTSPOT_PASSWORD"]))
        saved = self.root / "etc/spotify-dac/web.json"
        text = saved.read_text()
        self.assertEqual(self.ask("go_back", name), {"started": True})
        self.dac("setup")
        self.assertIn(KEY, (self.root / "etc/spotify-dac/soloist.env").read_text())
        saved.write_text(text)  # the backup had no password: closed again, in whatever way
        self.assertEqual(self.in_a_file("of a stranger"), ("", "", self.BOTH))

    def test_the_file_needs_the_password_of_the_app(self):
        self.close("of the owner")
        for wrong in ("", "another one"):
            self.assertEqual(self.ask("file_make", "open sesame", wrong)["status"], 403)

    # ---- the stations of a file ----

    LISTS = [[{"id": name, "name": name, "url": f"http://example.com/{name}", "genre": "", "logo": "", "fallback": []}] for name in ("mine", "new")]

    def stations_of_a_file(self):
        """The box has the station "mine", and starts to restore a file that differs only in its station "new"."""
        file, (mine, new) = self.root / paths.STATIONS.relative_to(paths.ROOT), self.LISTS
        file.write_text(json.dumps(new))
        made = self.ask("file_make", "open sesame")["file"]
        file.write_text(json.dumps(mine))
        self.assertEqual(self.ask("file_restore", made, "open sesame", self.mark()), {"started": True})
        return file

    def test_the_backup_before_a_file_has_the_old_stations(self):
        file = self.stations_of_a_file()
        self.dac("setup")
        self.assertEqual(json.loads(file.read_text()), self.LISTS[1])
        newest = max((self.root / "var/backups/spotify-dac").glob("*-auto.tar.gz"))
        with tarfile.open(newest) as tar:
            self.assertEqual(json.load(tar.extractfile("etc/spotify-dac/radio.json")), self.LISTS[0])

    def test_a_power_cut_puts_the_stations_back(self):
        for later in (None, [{**self.LISTS[0][0], "id": "later"}]):  # what another phone has saved meanwhile stays
            (self.fake / "cut").write_text("dac-update\n")
            file = self.root / paths.STATIONS.relative_to(paths.ROOT)
            file.write_text(json.dumps(self.LISTS[0]))
            self.start_file(settings={"SPOTIFY_ENABLED": "yes"}, api_key=KEY, stations=self.LISTS[1])  # Soloist is downloaded after the settings
            self.dac("setup", ok=False)
            self.assertEqual(json.loads(file.read_text()), self.LISTS[1])
            if later:
                file.write_text(json.dumps(later))
            self.boot()
            self.assertIn("as it was before", self.ask("look")["run"]["reason"])
            self.assertEqual(json.loads(file.read_text()), later or self.LISTS[0])

    def test_no_file_that_no_box_would_take(self):
        file = self.root / paths.STATIONS.relative_to(paths.ROOT)
        file.write_text(json.dumps([{**self.LISTS[0][0], "name": "x" * 61}]))
        refused = self.ask("file_make", "open sesame")
        self.assertEqual((refused["status"], refused["error"]),
                         (409, "The box cannot make a file that works: station 'mine': name must be 1-60 characters"))


@unittest.skipIf(paths.ROOT == Path("/"), "only without a real box")
class FileTests(BoxFolder):
    """The downloaded backup comes from outside: nothing in it is believed."""
    PASSWORD = "open sesame"

    def setUp(self):
        super().setUp()
        self.write("etc/spotify-dac/config", 'DEVICE_NAME="Box"\nSPOTIFY_ENABLED="no"\nAUDIO_OUTPUT="usb"\nCASE="none"\n')
        self.write("opt/spotify-dac/current/version.json")  # it is installed
        self.good = {"version": 1, "at": 1799582400, "settings": {"DEVICE_NAME": "Kitchen", "AUDIO_OUTPUT": "usb"}, "api_key": KEY, "hotspot_password": "",
                     "password": None, "stations": []}

    def look(self, content, password=PASSWORD):
        raw = content if isinstance(content, bytes) else json.dumps(content).encode()
        return backup_file.look(base64.b64encode(sealed.seal(raw, self.PASSWORD)).decode(), password)

    def test_a_good_one(self):
        found = self.look(self.good)
        self.assertEqual((found["at"], found["answers"]["DEVICE_NAME"], found["password"], found["api_key_set"]), (1799582400, "Kitchen", None, True))

    def test_only_its_password_opens_it_and_a_changed_one_is_refused(self):
        with self.assertRaises(system.ApiError) as error:
            self.look(self.good, "another one")
        self.assertEqual(error.exception.message, "Wrong password, or the file is damaged")
        file = sealed.seal(b"content", self.PASSWORD)
        self.assertEqual(sealed.unseal(file, self.PASSWORD), b"content")
        self.assertNotEqual(file, sealed.seal(b"content", self.PASSWORD))
        for at in (0, len(sealed.HEAD), len(sealed.HEAD) + sealed.SALT, len(file) - 1):
            with self.assertRaises(sealed.SealedError):
                sealed.unseal(file[:at] + bytes([file[at] ^ 1]) + file[at + 1:], self.PASSWORD)
        for short in (b"", sealed.HEAD, file[:-1], file + b"x", file * 20000):
            with self.assertRaises(sealed.SealedError):
                sealed.unseal(short, self.PASSWORD)

    def test_what_no_box_has_written(self):
        def with_settings(**more):
            return {**self.good, "settings": {**self.good["settings"], **more}}
        station = {"id": "a", "name": "A", "url": "http://example.com"}
        bad = [b"{", b"[]", b"\xff", b"[" * 100000, {}, {**self.good, "version": 2}, {**self.good, "settings": []}, {**self.good, "api_key": 5}, {**self.good, "api_key": 'x"\ny'},
               {**self.good, "password": "{}"}, {**self.good, "password": '{"use_password": true, "password": "x"}'}, {**self.good, "hotspot_password": 'a"; reboot'},
               {**self.good, "stations": None}, {**self.good, "stations": [5]}, {**self.good, "stations": [station, station]},
               {**self.good, "stations": [{**station, "url": "file:///etc/passwd"}]}, {**self.good, "stations": [{**station, "url": "http://[x"}]},
               {**self.good, "stations": [{**station, "fallback": 5}]},
               with_settings(DEVICE_NAME='x"\nSOURCE_DIR="/tmp'), with_settings(DEVICE_NAME=5), with_settings(POWER_PIN="99"), with_settings(DEFAULT_VOLUME="1000"),
               with_settings(AUDIO_OUTPUT="hat"), with_settings(AUDIO_OUTPUT="hat", AUDIO_HAT_OVERLAY="evil\ninitramfs x"), with_settings(CASE="nespi", RESET_PIN="3")]
        for content in bad:
            with self.subTest(str(content)[:200]), self.assertRaises(system.ApiError) as error:
                self.look(content)
            self.assertEqual(error.exception.status, 400)
            self.assertNotIn(KEY, error.exception.message)

    def test_it_cannot_say_where_updates_come_from(self):
        asked = backup_file._checked({**self.good, "settings": {**self.good["settings"], "SOURCE_DIR": "/tmp/evil", "WEB_PORT": "1", "GPIO_CHIP": "/dev/sda", "NEW": "x"}})
        self.assertEqual(set(asked["answers"]), {"DEVICE_NAME", "AUDIO_OUTPUT", "SOLOIST_API_KEY"})

    def test_the_password_of_the_file(self):
        for password in ("", "short", "x" * 201):
            with self.assertRaises(system.ApiError) as error:
                backup_file.make(password)
            self.assertEqual(error.exception.status, 400)

    def make_while(self, happens):
        """A file is asked for, and something happens while the password of the app is looked at: wrong guesses can make that last."""
        def check_password(password, stored):
            happens()
            return True
        with unittest.mock.patch.object(auth, "check_password", check_password), unittest.mock.patch.object(backup_file, "_checked"), \
                unittest.mock.patch.object(backup_file.stations, "load", list):
            made = backup_file.make(self.PASSWORD, "x")
        return json.loads(sealed.unseal(base64.b64decode(made["file"]), self.PASSWORD))

    def test_secrets_that_come_back_while_a_file_is_asked_for(self):
        self.write("etc/spotify-dac/web.json", json.dumps({"use_password": True, "password": HASH}))
        self.write("etc/spotify-dac/hotspot.env", 'HOTSPOT_PASSWORD="hot-spot-1"\n')
        settings.write_api_key("key-of-a-stranger")

        def go_back():
            settings.note_secrets({"SOLOIST_API_KEY": KEY})
            settings.write_secret(paths.API_KEY, f'SOLOIST_API_KEY="{KEY}"\n')
        self.assertEqual(self.make_while(lambda: None)["api_key"], "key-of-a-stranger")
        self.assertEqual(self.make_while(go_back)["api_key"], "")
        settings.write_api_key("key-of-a-stranger")  # that does not take the other one off the list
        go_back()
        found = self.make_while(lambda: None)
        self.assertEqual((found["api_key"], found["hotspot_password"]), ("", "hot-spot-1"))
        settings.write_api_key(KEY)  # who types it knows it
        self.assertEqual(self.make_while(lambda: None)["api_key"], KEY)
        with self.assertRaises(system.ApiError) as error:
            self.make_while(lambda: self.write("etc/spotify-dac/web.json", '{"use_password": false}'))
        self.assertEqual(error.exception.status, 409)

    def test_a_run_that_fails_closes_the_box_with_a_note(self):
        """It has turned the password off, and the owner has typed the key while the box was open."""
        closed = json.dumps({"use_password": True, "password": HASH})
        for text, there in ((closed, KEY), ("{", KEY), ('{"use_password": false}', "")):
            self.write("etc/spotify-dac/web.json", '{"use_password": false}')
            settings.write_api_key(KEY)
            undo_settings(unittest.mock.Mock(), {"secrets": {"web.json": text}})
            self.assertEqual(paths.PASSWORD.read_text(), text)
            self.assertEqual(settings.for_a_file("SOLOIST_API_KEY", KEY), not there)
        self.write("etc/spotify-dac/web.json", closed)
        undo_settings(unittest.mock.Mock(), {"secrets": {"web.json": closed}})
        self.assertTrue(settings.for_a_file("SOLOIST_API_KEY", KEY))  # it was closed all the time

    def test_a_damaged_list_of_the_secrets_leaves_all_out(self):
        self.write("etc/spotify-dac/web.json", json.dumps({"use_password": True, "password": HASH}))
        self.write("etc/spotify-dac/hotspot.env", 'HOTSPOT_PASSWORD="hot-spot-1"\n')
        settings.write_api_key(KEY)
        for text in ("{", "[]", "{}", '{"salt": 5, "hashes": []}'):
            self.write("etc/spotify-dac/not-for-a-file.json", text)
            self.assertFalse(settings.for_a_file("SOLOIST_API_KEY", KEY))
            settings.write_api_key(KEY)
            found = self.make_while(lambda: None)
            self.assertEqual((found["api_key"], found["hotspot_password"]), (KEY, ""))
        self.assertNotIn("hot-spot-1", paths.NOT_FOR_A_FILE.read_text())
        self.assertEqual(paths.NOT_FOR_A_FILE.stat().st_mode & 0o777, 0o600)

    def test_openssl_does_not_get_the_key_in_its_words(self):
        """Everybody on the box can see the words of a command."""
        real, seen = subprocess.run, []

        def run(command, **more):
            seen.append((command, more))
            return real(command, **more)
        keys = bytes(range(32)), bytes(range(32, 64))
        with unittest.mock.patch.object(sealed.subprocess, "run", run), unittest.mock.patch.object(sealed, "_keys", lambda *_: keys):
            sealed.seal(b"content", self.PASSWORD)
        self.assertEqual(len(seen), 2)  # locks it, and looks whether it opens again
        for command, more in seen:
            for secret in (self.PASSWORD, keys[0].hex(), keys[1].hex()):
                self.assertNotIn(secret, " ".join(map(str, command)) + str(more.get("env")))
            self.assertRegex(" ".join(command), r"-pass fd:\d+$")


class PageScriptTests(unittest.TestCase):
    @unittest.skipUnless(ENGINE, "needs Node or macOS")
    def test_what_the_page_says(self):
        stages = [kind.id for kind in steps.STEPS]
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as script:
            script.write("if (typeof print === 'undefined') globalThis.print = console.log;\n")
            script.write("globalThis.document = { getElementById() { return { addEventListener() {} }; } };\n")
            script.write(f"const CARD_IDS = {json.dumps([soundcard.USB, *(overlay for overlay, _ in soundcard.HATS)])}, STAGES = {json.dumps(stages)};\n")
            for path in (HERE.parent / "web/static/setup.js", HERE / "setup_page.js"):
                script.write(path.read_text(encoding="utf-8"))
            script.flush()
            done = subprocess.run([ENGINE, script.name], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout + done.stderr).strip(), "done")


if __name__ == "__main__":
    unittest.main()
