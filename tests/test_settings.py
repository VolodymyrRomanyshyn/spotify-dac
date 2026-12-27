"""The list of settings (dac/settings.py), the questions of the installer, and the parts of the setup that need no fake box."""
import fcntl
import importlib.machinery
import importlib.util
import io
import os
import re
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")  # not the files of a box that these tests run on

from dac import settings  # noqa: E402
from dac.setup import engine, questions, services, source, versions  # noqa: E402


def program(name, **modules):
    """A program of bin/ as a module, with stand-ins for modules that only a Pi has."""
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(ROOT / "bin" / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    with unittest.mock.patch.dict(sys.modules, modules), unittest.mock.patch.object(sys, "dont_write_bytecode", True):
        loader.exec_module(module)
    return module


class SettingsTests(unittest.TestCase):
    def box(self, **given):
        return settings.complete(given, "pi")

    def test_a_box_with_nothing_set_has_settings_that_work(self):
        values = self.box()
        settings.check(values)
        self.assertEqual((values["DEVICE_NAME"], values["UPDATE_TRIGGER"], values["DEFAULT_VOLUME"], values["APT_UPGRADE_AFTER_DAYS"]), ("pi", "boot", "25", "7"))
        self.assertEqual(self.box(APT_UPGRADE_AFTER_DAYS="0")["APT_UPGRADE_AFTER_DAYS"], "0")

    def test_what_follows_from_the_case_and_the_sound_card(self):
        self.assertEqual(self.box(CASE="nespi")["UPDATE_TRIGGER"], "poweroff")
        self.assertEqual(self.box(CASE="nespi", SAFE_SHUTDOWN="no", UPDATE_TRIGGER="poweroff")["UPDATE_TRIGGER"], "boot")
        self.assertEqual(self.box(CASE="none", UPDATE_TRIGGER="poweroff")["UPDATE_TRIGGER"], "boot")
        hat = self.box(AUDIO_OUTPUT="hat", AUDIO_HAT_OVERLAY="iqaudio-dacplus", CASE="nespi", FAN_ENABLED="yes")
        settings.check(hat)
        self.assertEqual((hat["POWER_PIN"], hat["RESET_PIN"], hat["FAN_PIN"], hat["DAC_SINK_PATTERN"]), ("17", "27", "22", "alsa_output.platform-soc_sound"))

    def test_what_is_refused(self):
        for text, given in (("GPIO 3 is used by the sound card", dict(AUDIO_OUTPUT="hat", AUDIO_HAT_OVERLAY="x", CASE="nespi", POWER_PIN="3")),
                            ("used for both", dict(CASE="nespi", LED_PIN="4")), ("at least one", dict(SPOTIFY_ENABLED="no", RADIO_ENABLED="no")),
                            ("AUDIO_HAT_OVERLAY", dict(AUDIO_OUTPUT="hat")), ("from 1 to 89", dict(SOLOIST_UPDATE_AFTER_DAYS="90")),
                            ("from 60 to 300", dict(HOTSPOT_FALLBACK_SECONDS="10")), ("no double quotes", dict(DEVICE_NAME='a"b')), ("1-32 characters", dict(DEVICE_NAME="x" * 33)),
                            ("yes or no", dict(HOTSPOT_ENABLED="maybe")), ("0 to 27", dict(FAN_PIN="28")), ("1024", dict(WEB_PORT="80"))):
            with self.assertRaises(settings.SettingError) as refused:
                settings.check(self.box(**given))
            self.assertIn(text, str(refused.exception))
        settings.check(self.box(LED_PIN="4"))  # without the case its pins are free

    def test_the_hotspot_password(self):
        settings.check_hotspot_password("long-enough")
        for text, password in (("8 to 63", ""), ("8 to 63", "short"), ("8 to 63", "x" * 64), ("quotes", 'with"quote')):
            with self.assertRaises(settings.SettingError) as refused:
                settings.check_hotspot_password(password)
            self.assertIn(text, str(refused.exception))

    def test_merge_changes_only_what_is_new(self):
        text = '# mine\nCASE="none"\nUNKNOWN="1"\nCASE="none"\n'
        self.assertEqual(settings.merge(text, {"CASE": "nespi", "FAN_PIN": "3"}), '# mine\nCASE="nespi"\nUNKNOWN="1"\nFAN_PIN="3"\n')
        once = settings.merge("", self.box())
        self.assertEqual(settings.merge(once, self.box()), once)
        self.assertEqual(settings.parse(once), self.box())

    def test_the_example_can_be_used(self):
        given = settings.parse_answers((ROOT / "config.example").read_text())
        self.assertEqual(set(given) - set(settings.SETTINGS) - settings.ANSWERS, set())
        self.assertEqual(settings.ANSWERS - set(given), set())
        settings.check(settings.complete(given, "pi"))

    def test_the_list_has_every_setting_that_is_used(self):
        """What the services, the programs and the web interface read has to be written by the installer."""
        for path in [*(ROOT / "bin").iterdir(), *(ROOT / "files/systemd").iterdir()]:
            text = path.read_text(encoding="utf-8")
            used = set(re.findall(r'env_(?:int|str)\("(\w+)"', text) + re.findall(r"\$\$?\{?([A-Z]+_[A-Z_]+)", text))
            own = set(re.findall(r"^\s*(?:local )?([A-Z]+_[A-Z_]+)=", text, re.M)) | {"SOLOIST_API_KEY", "EXIT_STATUS", "STATE_DIRECTORY", "CACHE_DIRECTORY"}
            self.assertEqual(used - own - set(settings.SETTINGS), set(), path.name)


class QuestionTests(unittest.TestCase):
    """The dialogs, with answers from a list."""

    def ask(self, answers, **given):
        values = settings.complete(given, "pi")
        box = types.SimpleNamespace(values=values, hostname="pi", old_key="", answers={})
        asked = []

        def dialog(*args):
            kind = next(arg for arg in args if arg in ("--yesno", "--menu", "--inputbox", "--passwordbox", "--msgbox"))
            text = args[args.index(kind) + 1]
            asked.append(text)
            if "--msgbox" in args:
                return 0, ""
            for part, answer in answers.items():
                if part in text:
                    answer = answer.pop(0) if isinstance(answer, list) else answer
                    return ({"yes": 0, "no": 1}[answer], "") if "--yesno" in args else (0, answer)
            if "--yesno" in args:
                return (1 if "--defaultno" in args else 0), ""
            return 0, args[1] if "--menu" in args else args[-1] if "--inputbox" in args else "a-password"

        with unittest.mock.patch.object(questions, "dialog", dialog):
            return questions.ask_all(box), asked

    def test_only_enter_gives_the_settings_that_were_there(self):
        given = dict(AUDIO_OUTPUT="hat", AUDIO_HAT_OVERLAY="iqaudio-dacplus", CASE="nespi", FAN_ENABLED="yes", HOTSPOT_ENABLED="yes", LED_PIN="15")
        answers, _ = self.ask({}, **given)
        self.assertEqual({key: answers[key] for key in settings.SETTINGS}, settings.complete(given, "pi"))

    def test_a_sound_card_on_the_pins_moves_the_case(self):
        answers, _ = self.ask({"Sound card": "hifiberry-dac", "Case:": "nespi"})
        settings.check(settings.complete(answers, "pi"))
        self.assertEqual((answers["POWER_PIN"], answers["AUDIO_HAT_OVERLAY"]), ("17", "hifiberry-dac"))

    def test_with_a_new_case_the_updates_run_at_power_off(self):
        """Without a case it was "boot", because there was no other way."""
        self.assertEqual(self.ask({"Case:": "nespi"})[0]["UPDATE_TRIGGER"], "poweroff")
        self.assertEqual(self.ask({}, CASE="nespi", UPDATE_TRIGGER="none")[0]["UPDATE_TRIGGER"], "none")

    def test_a_wrong_answer_is_asked_again(self):
        answers, asked = self.ask({"volume": ["loud", "30"], "Case:": "nespi", "LED": ["99", "15"]})
        self.assertEqual((answers["DEFAULT_VOLUME"], answers["LED_PIN"]), ("30", "15"))
        self.assertEqual(sum("does not work" in text for text in asked), 2)

    def test_with_nothing_to_do_it_offers_a_check(self):
        box = types.SimpleNamespace(values=settings.complete({}, "pi"), hostname="pi", old_key="", answers={},
                                    version=types.SimpleNamespace(id="1", subject="first"))
        for todo, button, text in (([], "Check", "only a check"), ([(types.SimpleNamespace(name="Packages"), ["mpv"])], "Install", "- Packages")):
            with unittest.mock.patch.object(questions, "dialog", return_value=(0, "")) as dialog:
                self.assertEqual(questions.confirm(box, todo), "install")
            self.assertEqual(dialog.call_args[0][1], button)
            self.assertTrue(any(text in str(arg) for arg in dialog.call_args[0]))

    def test_escape_cancels(self):
        with unittest.mock.patch.object(questions, "dialog", lambda *args: (255, "")), self.assertRaises(questions.Cancelled):
            questions.ask_all(types.SimpleNamespace(values=settings.complete({}, "pi"), hostname="pi", old_key="", answers={}))


class PartsTests(unittest.TestCase):
    def test_the_backup_knows_every_file_and_service_of_a_version(self):
        backup = program("dac-backup")
        wanted = versions.system_files(ROOT, 999, settings.complete({}, "pi"))
        self.assertEqual({path.lstrip("/") for path in wanted} - set(backup.FILES), set(backup.FROM_VERSION))
        self.assertEqual({Path(path).stem for path in wanted if path.endswith(".service")} - set(backup.UNITS), {"spotify-dac-console"})

    def test_every_service_has_a_wish_and_its_parts_exist(self):
        units = {path.stem for path in (ROOT / "files/systemd").glob("*.service")}
        self.assertEqual(units, set(services.wanted(settings.complete({}, "pi"))[0]) - {"shairport-sync"})
        for parts, keys in services.USES.values():
            self.assertTrue(all((ROOT / part).exists() for part in parts))
            self.assertEqual(set(keys) - set(settings.SETTINGS) - {"SOLOIST_API_KEY"}, set())
        self.assertTrue(all((ROOT / "bin" / name).exists() for name in versions.PROGRAMS))
        self.assertTrue(all((ROOT / part).exists() for part in source.PARTS))
        self.assertTrue(all((ROOT / f"files/systemd/{name}.service").exists() for name in services.USES))

    def test_the_case_waits_for_an_installation(self):
        fake = types.ModuleType("gpiod")
        fake.line, fake.LineRequest = types.ModuleType("gpiod.line"), object
        for name in ("Bias", "Direction", "Edge"):
            setattr(fake.line, name, None)
        fake.line.Value = types.SimpleNamespace(ACTIVE=1, INACTIVE=0)
        nespi = program("nespi-power", **{"gpiod": fake, "gpiod.line": fake.line})
        with tempfile.TemporaryDirectory() as folder:
            lock = str(Path(folder) / "lock")
            self.assertTrue(nespi.wait_for_setup(5, lock))  # none since the start
            with open(lock, "a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                self.assertFalse(nespi.wait_for_setup(0, lock))
            self.assertTrue(nespi.wait_for_setup(0, lock))
            with open(lock, "a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # it was not kept
            self.assertTrue(nespi.wait_for_setup(0, lock, keep=True))
            with open(lock, "a") as handle, self.assertRaises(OSError):
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            nespi.held.pop().close()

    def test_the_screen_shows_the_step_that_runs(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True

        out = Terminal()
        screen = engine.Screen(out)
        screen.begin(3, 11, "Packages")
        screen.doing("installing mpv (2 of 3)")
        screen.end("ok")
        self.assertIn(" [ 3/11] Packages                         installing mpv (2 of 3) ... 0:00", out.getvalue())
        self.assertTrue(out.getvalue().endswith("\r\033[K [ 3/11] Packages                         ok\n"))
        plain = io.StringIO()
        screen = engine.Screen(plain)
        screen.begin(3, 11, "Packages")
        screen.doing("installing")
        screen.end("ok")
        self.assertEqual(plain.getvalue(), " [ 3/11] Packages                         ok\n")

    def test_the_app_has_a_text_for_every_step(self):
        from dac.setup.box import Back
        from dac.setup.steps import STEPS
        text = (ROOT / "web/static/updates.js").read_text(encoding="utf-8")
        names = re.findall(r"(\w+): \"", re.search(r"const CODE_STAGES = \{(.*?)\n  \};", text, re.S).group(1))
        self.assertEqual(names, ["download", *(step.id for step in STEPS), Back.id])


if __name__ == "__main__":
    unittest.main()
