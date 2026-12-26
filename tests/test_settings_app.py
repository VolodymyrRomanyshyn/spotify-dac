"""Settings that the app changes: what is saved, and what the services do then (dac/settings.py, dac/api/apply.py)."""
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")

from dac import paths, settings, sources  # noqa: E402
from dac.api import apply, common, config, hardware, wifi  # noqa: E402
from dac.api.common import ApiError  # noqa: E402

BOX = {"DEVICE_NAME": "Old", "CASE": "nespi", "UPDATE_TRIGGER": "poweroff", "POWER_PIN": "3", "RESET_PIN": "2", "LED_PIN": "14", "FAN_PIN": "21"}


class AppTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.calls, self.broken, self.active = [], set(), {"nespi-power.service"}
        self.pins, self.taken = {}, set()  # what each program holds since its start, and what something else holds
        for target, name, value in (
                (paths, "CONF", self.dir), (paths, "CONFIG", self.dir / "config"), (paths, "API_KEY", self.dir / "soloist.env"),
                (paths, "HOTSPOT", self.dir / "hotspot.env"), (apply, "systemctl", self.systemctl), (apply, "CHECK_SECONDS", 0),
                (sources, "INSTALLED_CHECKS", dict.fromkeys(sources.INSTALLED_CHECKS, lambda: True)), (paths, "UNITS", self.dir),
                (wifi, "HOTSPOT_REQUEST_FILE", str(self.dir / "request"))):
            patch = unittest.mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.box()
        (self.dir / "spotify-dac-radio.service").touch()
        settings.write_api_key("test-key-1")

    def systemctl(self, *args, **kwargs):
        if args[0] == "is-active":
            return args[-1] in self.active, ""
        self.calls.append(" ".join(args).replace(".service", ""))
        if args[0] in ("stop", "restart"):
            name, others = args[-1].partition(".")[0], {pin for unit in self.active - {args[-1]} for pin in self.pins.get(unit.partition(".")[0], ())}
            self.pins[name] = {settings.current()[key] for key in self.PINS.get(name, ())}
            starts = args[0] == "restart" and args[-1] not in self.broken and not self.pins[name] & (others | self.taken)
            (self.active.add if starts else self.active.discard)(args[-1])
        return " ".join(args[:1] + args[-1:]) not in self.broken, "it went wrong"

    PINS = {"nespi-power": ("POWER_PIN", "RESET_PIN", "LED_PIN", "POWER_EN_PIN"), "nespi-fan": ("FAN_PIN",)}

    def box(self, **values):
        paths.CONFIG.write_text(settings.merge("", {**BOX, **values}))

    @staticmethod
    def request(body):
        return common.Request("POST", "/", {}, json.dumps(body).encode())

    def post(self, handler, refused=None, **body):
        self.calls.clear()
        if refused is None:
            return handler(self.request(body))[1]
        before = settings.stored()
        with self.assertRaises(ApiError) as error:
            handler(self.request(body))
        self.assertIn(refused, error.exception.message)
        self.assertEqual(settings.stored(), before)
        return error.exception.status


class FileTests(AppTests):
    def test_changes_one_key_and_keeps_the_rest(self):
        paths.CONFIG.write_text('# mine\nDEVICE_NAME="Old"\nCASE="nespi"\nMINE="1"\n')
        self.post(config.post_config, DEVICE_NAME="Living Room 2")
        self.assertEqual(paths.CONFIG.read_text(), '# mine\nDEVICE_NAME="Living Room 2"\nCASE="nespi"\nMINE="1"\n')
        self.assertEqual(stat.S_IMODE(paths.CONFIG.stat().st_mode), 0o644)
        self.post(config.post_config, DEFAULT_VOLUME=30)
        self.assertEqual(settings.stored()["DEFAULT_VOLUME"], "30")

    def test_what_is_refused(self):
        for key, values in {
                "DEVICE_NAME": ["Kitchen\n", 'a"b', "a$b", "a`b", "a\\b", "", "   ", "x" * 33, "tab\there", 5.5, None, ["a"], "two\u2028lines"],
                "DEFAULT_VOLUME": [101, -1, "abc", True, 2.5, "", "007", "1\u0662", float("inf")], "AIRPLAY_ENABLED": ["true", True], "ACCENT_COLOR": ["pink"],
                "SOLOIST_UPDATE_AFTER_DAYS": [0, 90], "APT_UPGRADE_AFTER_DAYS": [3651], "SOLOIST_API_KEY": ["short", "with a space", 'abc"defgh', 5],
                "AUDIO_OUTPUT": ["usb"], "CASE": ["none"], "POWEROFF_MODE": ["x"], "NOTHING": ["1"]}.items():
            for value in values:
                with self.subTest(key, value=value):
                    self.assertEqual(self.post(config.post_config, refused="", **{"DEFAULT_VOLUME": "30", key: value}), 400)
        self.assertEqual(self.calls, [])
        self.assertEqual(settings.api_key(), "test-key-1")

    def test_a_refusal_says_what_is_allowed(self):
        self.post(config.post_config, refused="Default volume: a whole number from 0 to 100", DEFAULT_VOLUME=101)
        self.post(hardware.post_hardware, refused="Pin of the fan: a whole number from 0 to 27", fan_pin=None)

    def test_the_key_and_the_password_are_private(self):
        self.post(config.post_config, SOLOIST_API_KEY=" abcdefgh12345 ")
        self.assertEqual(paths.API_KEY.read_text(), 'SOLOIST_API_KEY="abcdefgh12345"\n')
        self.assertEqual(stat.S_IMODE(paths.API_KEY.stat().st_mode), 0o640)
        wifi.FileStore().set_password("hot-spot-pass")
        self.assertEqual((settings.hotspot_password(), stat.S_IMODE(paths.HOTSPOT.stat().st_mode)), ("hot-spot-pass", 0o600))
        answer = json.dumps(config.get_config(None))
        self.assertNotIn("abcdefgh12345", answer)
        self.assertNotIn("hot-spot-pass", answer)

    def test_values_from_an_editor_that_cannot_be_used_have_their_default(self):
        self.box(DEFAULT_VOLUME="loud", DEVICE_NAME="x" * 40, LED_PIN="99", ACCENT_COLOR="pink")
        values = config.get_config(None)[1]["values"]
        self.assertEqual((values["DEFAULT_VOLUME"], values["LED_PIN"], values["ACCENT_COLOR"]), ("25", "14", "blue"))
        self.assertLessEqual(len(wifi.hotspot_name()), 32)
        config.get_device(None)
        hardware.get_hardware(None)
        self.post(config.post_config, AIRPLAY_ENABLED="yes")  # and they are not in the way of another setting

    def test_a_name_with_accents(self):
        self.post(config.post_config, DEVICE_NAME="Volodymyr's K\u00fcche")
        self.assertEqual(config.get_device(None)[1]["name"], "Volodymyr's K\u00fcche")
        self.post(config.post_config, refused="counts as two", DEVICE_NAME="\u00e9" * 17)  # a Wi-Fi name has 32 bytes at most
        self.box(DEVICE_NAME="\u00e9" * 40)
        self.assertEqual((settings.current()["DEVICE_NAME"], wifi.hotspot_name()), ("\u00e9" * 16,) * 2)

    def test_a_conflict_from_an_editor_does_not_stop_other_settings(self):
        self.box(LED_PIN="4")
        self.post(config.post_config, DEVICE_NAME="New")
        self.post(hardware.post_hardware, refused="GPIO 2 is used for both", fan_enabled=True, fan_pin=2)

    def test_two_saves_at_once_keep_both(self):
        real = settings.merge

        def slow(content, values):
            time.sleep(0.01)
            return real(content, values)

        with unittest.mock.patch.object(settings, "merge", slow):
            threads = [threading.Thread(target=settings.save, args=({key: value},)) for key, value in
                       (("DEVICE_NAME", "New"), ("DEFAULT_VOLUME", "40"), ("ACCENT_COLOR", "teal"), ("AIRPLAY_ENABLED", "yes"))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        found = settings.stored()
        self.assertEqual([found[key] for key in ("DEVICE_NAME", "DEFAULT_VOLUME", "ACCENT_COLOR", "AIRPLAY_ENABLED")], ["New", "40", "teal", "yes"])


class ServiceTests(AppTests):
    """What systemd is told."""

    def test_a_new_name_restarts_only_spotify(self):
        self.assertEqual(self.post(config.post_config, DEVICE_NAME="New")["applied"], ["Spotify restarted"])
        self.assertEqual(self.calls, ["restart soloist"])
        self.assertEqual(self.post(config.post_config, DEVICE_NAME="New", DEFAULT_VOLUME=30, ACCENT_COLOR="red")["applied"], [])
        self.assertEqual(self.calls, [])

    def test_spotify_off_and_on(self):
        self.assertEqual(self.post(config.post_config, SPOTIFY_ENABLED="no")["applied"], ["Spotify off"])
        self.assertEqual(self.calls, ["disable soloist", "stop soloist"])
        self.post(config.post_config, DEVICE_NAME="New")
        self.assertEqual(self.calls, [])  # it is off
        self.assertEqual(self.post(config.post_config, SPOTIFY_ENABLED="yes")["applied"], ["Spotify on"])
        self.assertEqual(self.calls, ["enable soloist", "restart soloist"])

    def test_the_radio_off_and_on(self):
        with unittest.mock.patch.object(config.player, "stop_radio", return_value=True) as stop:
            self.assertEqual(self.post(config.post_config, RADIO_ENABLED="no")["applied"][0], "radio stopped")
        stop.assert_called_once_with()
        self.assertEqual(self.calls, ["disable spotify-dac-radio", "stop spotify-dac-radio"])
        self.box()
        # its service ended first, so the station is over already
        with unittest.mock.patch.object(config.player, "radio", unittest.mock.Mock(active=True, stop=lambda: False)):
            self.assertEqual(self.post(config.post_config, RADIO_ENABLED="no")["applied"][0], "radio stopped")
        self.post(config.post_config, RADIO_ENABLED="yes")
        self.assertEqual(self.calls, ["enable spotify-dac-radio", "restart spotify-dac-radio"])

    def test_spotify_without_a_key_starts_when_it_gets_one(self):
        self.box(SPOTIFY_ENABLED="no")
        paths.API_KEY.write_text('SOLOIST_API_KEY=""\n')
        self.assertEqual(self.post(config.post_config, SPOTIFY_ENABLED="yes")["applied"], ["Spotify on: add the API key to start it"])
        self.assertEqual(self.calls, ["enable soloist"])
        self.assertEqual(self.post(config.post_config, SOLOIST_API_KEY="another-key")["applied"], ["API key saved", "Spotify restarted"])
        self.assertEqual(self.calls, ["restart soloist"])

    def test_updates_at_boot_come_and_go_with_spotify(self):
        self.box(CASE="none", UPDATE_TRIGGER="boot")
        self.post(config.post_config, SPOTIFY_ENABLED="no")
        self.assertIn("disable spotify-dac-boot-update", self.calls)
        self.post(config.post_config, SPOTIFY_ENABLED="yes")
        self.assertIn("enable spotify-dac-boot-update", self.calls)

    def test_airplay_off_stops_it(self):
        self.assertIn("AirPlay allowed", self.post(config.post_config, AIRPLAY_ENABLED="yes")["applied"][0])
        self.assertEqual(self.calls, [])  # it starts on the Playing screen
        self.assertEqual(self.post(config.post_config, AIRPLAY_ENABLED="no")["applied"], ["AirPlay off"])
        self.assertEqual(self.calls, ["stop spotify-dac-airplay"])

    def test_one_source_stays_on(self):
        self.post(config.post_config, refused="at least one", SPOTIFY_ENABLED="no", RADIO_ENABLED="no")
        with unittest.mock.patch.object(config, "installed", return_value=False):
            self.assertEqual(self.post(config.post_config, refused="not installed", AIRPLAY_ENABLED="yes"), 409)

    def test_the_hotspot_needs_its_watcher(self):
        store = wifi.FileStore()
        Path(wifi.HOTSPOT_REQUEST_FILE).touch()
        store.set_allowed(True)
        self.assertEqual(self.calls, ["enable spotify-dac-netwatch", "restart spotify-dac-netwatch"])
        self.assertTrue(store.get_allowed())
        self.assertFalse(Path(wifi.HOTSPOT_REQUEST_FILE).exists())  # an old press of the button does not open it now
        self.calls.clear()
        store.set_allowed(False)
        self.assertEqual(self.calls, ["disable spotify-dac-netwatch", "stop --no-block spotify-dac-netwatch"])
        self.broken.add("restart spotify-dac-netwatch.service")
        with self.assertRaises(ApiError) as error:
            store.set_allowed(True)
        self.assertIn("The network watcher: start failed: it went wrong", error.exception.message)

    def test_a_forbidden_hotspot_ends_with_its_watcher(self):
        """The watcher may be starting it at that moment."""
        unit = (ROOT / "files/systemd/spotify-dac-netwatch.service").read_text()
        test, _, down = re.search(r"^ExecStopPost=-/bin/sh -c '(.*)'$", unit, re.M).group(1).partition(" || ")
        self.assertEqual(down, f"nmcli connection down {wifi.HOTSPOT_CON}")
        for allowed in ("yes", "no"):
            self.box(HOTSPOT_ENABLED=allowed)
            command = test.replace("/etc/spotify-dac/config", str(paths.CONFIG))
            self.assertEqual(subprocess.run(["sh", "-c", command], check=False).returncode == 0, allowed == "yes")

    def test_the_hotspot_stops_before_its_watcher(self):
        settings.save({"HOTSPOT_ENABLED": "yes"})
        backend = wifi.FakeWifi()
        backend.hotspot = True
        backend.stop_hotspot = lambda: self.calls.append("the hotspot stops")
        wifi.WifiService(backend, store=wifi.FileStore()).set_hotspot_allowed(False)
        self.assertEqual(self.calls[0], "the hotspot stops")

    def test_a_failure_is_told(self):
        self.broken.add("restart soloist.service")
        self.assertEqual(self.post(config.post_config, DEVICE_NAME="New")["applied"], ["Soloist (Spotify): restart failed: it went wrong"])


class CaseTests(AppTests):
    """The case and the fan can be turned on later, and turned off again."""

    def test_the_fan(self):
        self.assertEqual(self.post(hardware.post_hardware, fan_enabled=True)["restarted"], ["fan on"])
        self.assertEqual(self.calls, ["enable nespi-fan", "restart nespi-fan"])
        self.assertEqual(self.post(hardware.post_hardware, fan_enabled=True, fan_pin=20)["restarted"], ["fan restarted"])
        self.assertEqual(self.calls, ["restart nespi-fan"])
        self.assertEqual(self.post(hardware.post_hardware, fan_enabled=False, fan_pin=20)["restarted"], ["fan off"])
        self.assertEqual(self.calls, ["disable nespi-fan", "stop nespi-fan"])

    def test_no_case_does_not_cut_the_power(self):
        """nespi-power holds the pin that keeps the case powered."""
        self.assertEqual(self.post(hardware.post_hardware, case="none")["restarted"], ["power switch off from the next start of the box"])
        self.assertFalse([call for call in self.calls if call.startswith("stop")])
        self.assertIn("disable nespi-power", self.calls)

    def test_the_updates_follow_the_case(self):
        """At power off there is nobody to start them without the switch of the case."""
        self.post(hardware.post_hardware, case="none")
        self.assertEqual(settings.stored()["UPDATE_TRIGGER"], "boot")
        self.assertIn("enable spotify-dac-boot-update", self.calls)
        self.assertIn("enable spotify-dac-boot-apt", self.calls)
        self.assertEqual(self.post(hardware.post_hardware, case="nespi")["restarted"], ["power switch on"])
        self.assertEqual(settings.stored()["UPDATE_TRIGGER"], "poweroff")
        self.assertEqual([call for call in self.calls if "nespi" in call], ["enable nespi-power", "restart nespi-power"])
        self.assertIn("disable spotify-dac-boot-update", self.calls)
        self.box(UPDATE_TRIGGER="none")
        self.post(hardware.post_hardware, case="nespi", led_pin=15)
        self.assertEqual(settings.stored()["UPDATE_TRIGGER"], "none")  # chosen in the installer: it stays

    def test_pins(self):
        self.assertEqual(self.post(hardware.post_hardware, led_pin=15)["restarted"], ["power switch restarted"])
        self.assertEqual(self.calls, ["restart nespi-power"])
        self.post(hardware.post_hardware, refused="GPIO 4 is used for both the power enable and the case LED", led_pin=4)
        self.box(AUDIO_OUTPUT="hat", AUDIO_HAT_OVERLAY="x", POWER_PIN="17", RESET_PIN="27")
        self.post(hardware.post_hardware, refused="GPIO 21 is used by the sound card", fan_enabled=True, fan_pin=21)
        self.post(hardware.post_hardware, refused="true or false", fan_enabled="yes")
        self.box(SAFE_SHUTDOWN="no")
        self.post(hardware.post_hardware, fan_enabled=True, fan_pin=14)  # the LED is not used then

    def test_two_programs_can_exchange_a_pin(self):
        self.box(FAN_ENABLED="yes")
        self.assertEqual(self.post(hardware.post_hardware, fan_pin=14, led_pin=21)["restarted"], ["power switch restarted", "fan restarted"])
        self.assertEqual(self.calls, ["stop nespi-fan", "restart nespi-power", "restart nespi-fan"])
        self.box(FAN_ENABLED="yes", CASE="none", FAN_PIN="14", LED_PIN="15")
        self.active, self.pins = {"nespi-fan.service"}, {"nespi-fan": {"14"}}
        self.assertEqual(self.post(hardware.post_hardware, case="nespi", led_pin=14, fan_pin=21)["restarted"], ["power switch on", "fan restarted"])
        self.box(FAN_ENABLED="yes")
        self.post(hardware.post_hardware, fan_enabled=False, led_pin=21)
        self.assertLess(self.calls.index("stop nespi-fan"), self.calls.index("restart nespi-power"))

    def test_a_pin_that_cannot_be_used_is_taken_back(self):
        self.broken.add("nespi-power.service")
        before = settings.stored()
        self.assertEqual(self.post(hardware.post_hardware, refused="The power switch did not start with these pins", led_pin=15), 409)
        self.assertEqual(self.calls, ["restart nespi-power"] * 2)
        self.assertEqual(settings.stored(), before)

    def test_the_program_of_the_case_is_never_left_stopped(self):
        """After "No case" it still holds the pin that keeps the case powered."""
        self.post(hardware.post_hardware, case="none")
        real, self.broken = self.systemctl, {"nespi-power.service"}

        def later_the_pin_works(*args, **kwargs):
            answer = real(*args, **kwargs)
            if args == ("restart", "nespi-power.service"):
                self.broken.clear()
            return answer

        with unittest.mock.patch.object(apply, "systemctl", later_the_pin_works):
            self.post(hardware.post_hardware, refused="The power switch did not start", case="nespi", led_pin=15)
        self.assertNotIn("stop nespi-power", self.calls)
        self.assertEqual(self.calls.count("restart nespi-power"), 2)
        self.assertIn("nespi-power.service", self.active)

    def test_a_case_that_never_worked_is_not_tried_for_ever(self):
        self.box(CASE="none", UPDATE_TRIGGER="boot")
        self.active, self.broken = set(), {"nespi-power.service"}
        self.post(hardware.post_hardware, refused="The power switch did not start", case="nespi")
        self.assertGreater(self.calls.index("stop nespi-power"), self.calls.index("restart nespi-power"))
        self.assertNotIn("restart nespi-fan", self.calls)

    def test_a_fan_that_fails_takes_the_new_case_back(self):
        """The power switch got the pin that the fan had, and the fan cannot use its new one."""
        for power in (True, False):  # the program of the case still runs after "No case", or not
            with self.subTest(power=power):
                self.box(CASE="none", UPDATE_TRIGGER="boot", FAN_ENABLED="yes", FAN_PIN="21")
                self.active, self.pins = {"nespi-fan.service"}, {"nespi-fan": {"21"}}
                if power:
                    self.systemctl("restart", "nespi-power.service")
                self.taken = {"20"}
                self.post(hardware.post_hardware, refused="The fan did not start", case="nespi", led_pin=21, fan_pin=20)
                self.assertEqual("nespi-power.service" in self.active, power)
                self.assertIn("nespi-fan.service", self.active)
                self.assertEqual("stop nespi-power" in self.calls, not power)

    def test_every_change_that_fails_is_taken_back(self):
        """All combinations of case, fan and pins, with a pin that something else holds: the programs then hold what they held before."""
        states = [dict(CASE=case, FAN_ENABLED=fan, LED_PIN=led, FAN_PIN=pin) for case in ("none", "nespi") for fan in ("no", "yes")
                  for led in ("14", "20") for pin in ("14", "20", "21") if led != pin]
        refused = 0
        for old in states:
            for new in states:
                for power in ((True,) if old["CASE"] == "nespi" else (True, False)):
                    self.taken, self.active, self.pins = set(), set(), {}
                    self.box(**old, UPDATE_TRIGGER="poweroff" if old["CASE"] == "nespi" else "boot")
                    if power:
                        if old["CASE"] == "none" and old["FAN_ENABLED"] == "yes" and old["FAN_PIN"] == old["LED_PIN"]:
                            continue
                        self.systemctl("restart", "nespi-power.service")
                    if old["FAN_ENABLED"] == "yes":
                        self.systemctl("restart", "nespi-fan.service")
                    before = {name: self.pins[name] for name in ("nespi-power", "nespi-fan") if f"{name}.service" in self.active}
                    held = set().union(*before.values()) if before else set()
                    self.taken = {pin for pin in ("14", "20", "21") if pin not in held}
                    self.calls.clear()
                    try:
                        hardware.post_hardware(self.request(dict(case=new["CASE"], fan_enabled=new["FAN_ENABLED"] == "yes",
                                                                 led_pin=int(new["LED_PIN"]), fan_pin=int(new["FAN_PIN"]))))
                    except ApiError as err:
                        self.assertEqual(err.status, 409)
                        refused += 1
                        now = {name: self.pins[name] for name in ("nespi-power", "nespi-fan") if f"{name}.service" in self.active}
                        self.assertEqual(now, before, (old, new, power, self.calls))
                    if power:
                        self.assertNotIn("stop nespi-power", self.calls)
                        self.assertIn("nespi-power.service", self.active)
        self.assertGreater(refused, 100)

    def test_a_service_that_only_cannot_be_enabled_goes_on(self):
        self.box(CASE="none")
        self.broken = {"enable nespi-power.service"}
        self.assertIn("The power switch of the case: enable failed: it went wrong", self.post(hardware.post_hardware, case="nespi")["restarted"])
        self.assertIn("nespi-power.service", self.active)
        self.assertEqual(settings.stored()["CASE"], "nespi")

    def test_the_fan_cannot_have_a_pin_of_the_case_before_the_restart(self):
        self.box(FAN_ENABLED="yes")
        self.broken = {"nespi-fan.service"}
        self.post(hardware.post_hardware, refused="free after the next start", case="none", fan_pin=14)
        self.assertNotIn("stop nespi-power", self.calls)

    def test_systemd_that_does_not_answer_is_a_failure_too(self):
        def slow(*args, **kwargs):
            raise ApiError(504, "systemctl did not answer in 60 s")

        with unittest.mock.patch.object(apply, "systemctl", slow):
            self.assertEqual(self.post(hardware.post_hardware, refused="did not start", led_pin=15), 409)

    def test_a_value_that_could_not_be_used_is_repaired(self):
        self.box(LED_PIN="99")
        self.assertEqual(self.post(hardware.post_hardware, led_pin=14)["restarted"], ["power switch restarted"])
        self.assertEqual(settings.stored()["LED_PIN"], "14")

    def test_a_fan_that_does_not_start_is_turned_off_again(self):
        self.box(FAN_ENABLED="no")
        self.broken.add("nespi-fan.service")
        self.post(hardware.post_hardware, refused="The fan did not start", fan_enabled=True, fan_pin=20)
        self.assertEqual(self.calls[:2], ["enable nespi-fan", "restart nespi-fan"])
        self.assertEqual(set(self.calls[2:]), {"disable nespi-fan", "stop nespi-fan"})


class OneListTests(unittest.TestCase):
    """Every key and every default is in dac/settings.py, and nowhere else with another value."""

    def test_the_defaults_in_the_programs_are_the_same(self):
        values = settings.complete({"CASE": "nespi"}, "pi")
        found = {}
        for path in [*(ROOT / "bin").iterdir(), *(ROOT / "files/systemd").iterdir()]:
            text = path.read_text(encoding="utf-8")
            for key, value in (re.findall(r'env_(?:int|str)\("(\w+)", "?([^")]*)"?\)', text) + re.findall(r"\$\{([A-Z_]+):-([^}]*)\}", text)
                               + re.findall(r"(DEFAULT_VOLUME)=(\d+)", text)):
                if key in settings.SETTINGS and value != "?":
                    found[key] = True
                    self.assertEqual(value, values[key], f"{key} in {path.name}")
        self.assertGreater(len(found), 15)

    def test_the_backend_and_the_app_use_only_keys_of_the_list(self):
        known = set(settings.SETTINGS) | settings.ANSWERS | settings.NOT_USED_ANY_MORE
        for path in [*(ROOT / "dac").rglob("*.py"), *(ROOT / "web/static").glob("*.js"), ROOT / "bin/dac-netwatch"]:
            used = set(re.findall(r"""["']([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)["']|values\.([A-Z]+_[A-Z_]+)""", path.read_text(encoding="utf-8")))
            used = {name for pair in used for name in pair if name}
            others = {"LC_ALL", "GIT_TERMINAL_PROMPT", "DEBIAN_FRONTEND", "PRETTY_NAME", "VERSION_CODENAME", "TCP_USER_TIMEOUT"} | {name for name in used if name.startswith(("SPOTIFY_DAC_", "SOLOIST_CTL"))}
            self.assertEqual(used - known - others, set(), path.name)

    def test_the_app_is_told_what_is_allowed(self):
        self.assertEqual(set(config.editable()), {"SPOTIFY_ENABLED", "RADIO_ENABLED", "AIRPLAY_ENABLED", "DEVICE_NAME", "SOLOIST_UPDATE_AFTER_DAYS",
                                                  "APT_UPGRADE_AFTER_DAYS", "DEFAULT_VOLUME", "ACCENT_COLOR"})
        self.assertEqual(set(hardware.FIELDS.values()), {key for key, setting in settings.SETTINGS.items() if setting.screen == "hardware"})
        self.assertTrue(all(setting.title for setting in settings.SETTINGS.values() if setting.screen))

    def test_a_name_for_every_computer(self):
        for hostname, name in (("pi", "pi"), ("my.pi.local", "my-pi-local"), ("x" * 63, "x" * 32), ("", "DAC")):
            settings.check(settings.complete({}, hostname))
            self.assertEqual(settings.complete({}, hostname)["DEVICE_NAME"], name)


if __name__ == "__main__":
    unittest.main()
