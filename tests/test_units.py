"""Unit tests for the web API checks. No Pi needed: python3 -m unittest discover -s tests"""
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dac.api import auth  # noqa: E402
from dac.api import radio  # noqa: E402
from dac.api.common import ApiError  # noqa: E402
from dac.setup.steps import BootConfig  # noqa: E402


class PasswordTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(__import__("hashlib"), "scrypt"), "needs a Python built with scrypt (the Pi has it)")
    def test_correct_password_passes(self):
        stored = auth.hash_password("correct horse")
        self.assertTrue(auth.check_password("correct horse", stored))
        self.assertFalse(auth.check_password("wrong", stored))

    def test_damaged_salt_fails_cleanly(self):
        self.assertFalse(auth.check_password("pw", "scrypt$zz$00"))
        self.assertFalse(auth.check_password("pw", "garbage"))


class RadioImportTests(unittest.TestCase):
    def test_radio_module_imports_without_the_soloist_user(self):
        self.assertIn("spotify-dac-mpv.sock", str(radio._mpv_socket()))


class WatcherLogTests(unittest.TestCase):
    def test_repeating_error_logs_one_traceback_then_one_line(self):
        import contextlib
        import io
        from dac.api import radio

        class Stop(BaseException):  # not an Exception, so the watcher's own handler cannot catch it
            pass

        sleeps = []

        def fake_sleep(_):
            sleeps.append(1)
            if len(sleeps) > 3:
                raise Stop()

        def failing_check():
            raise RuntimeError("soloist did not answer")

        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch.object(radio.time, "sleep", fake_sleep), \
                unittest.mock.patch.object(radio, "feature_on", lambda name: name == "spotify"), \
                unittest.mock.patch.object(radio, "_spotify_playing", failing_check), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(Stop):
                radio.watch_sources(interval=0)
        self.assertEqual(err.getvalue().count("Traceback"), 1)
        self.assertEqual(out.getvalue().count("watcher: same error again"), 2)


class StationCheckTests(unittest.TestCase):
    def good(self, **changes):
        item = {"id": "rmf-on", "name": "RMF ON", "url": "https://example.com/stream", "logo": "", "fallback": []}
        item.update(changes)
        return item

    def test_accepts_a_good_station(self):
        from dac.api import radio
        cleaned = radio._check_station(self.good(genre="News"))
        self.assertEqual(cleaned["id"], "rmf-on")
        self.assertEqual(cleaned["genre"], "News")

    def test_accepts_a_local_logo_and_backup_addresses(self):
        from dac.api import radio
        cleaned = radio._check_station(self.good(logo="/logos/rmf.png", fallback=["http://a.example/s"]))
        self.assertEqual(cleaned["logo"], "/logos/rmf.png")
        self.assertEqual(cleaned["fallback"], ["http://a.example/s"])

    def test_rejects_bad_records(self):
        from dac.api import radio
        bad = [
            "not an object",
            self.good(id="Bad Id"),
            self.good(id="../x"),
            self.good(name=""),
            self.good(name="x" * 61),
            self.good(url="ftp://example.com/s"),
            self.good(url="https://example.com/" + "a" * 500),
            self.good(logo="file:///etc/passwd"),
            self.good(logo="/logos/../secret.png"),
            self.good(fallback=["ftp://example.com/s"]),
            self.good(fallback=["https://example.com/s"] * 11),
        ]
        for item in bad:
            with self.subTest(item=item):
                with self.assertRaises(ApiError):
                    radio._check_station(item)


class StationSaveTests(unittest.TestCase):
    def test_duplicate_ids_are_refused_and_nothing_is_written(self):
        from dac.api import radio

        class Req:
            body = (
                b'[{"id": "a", "name": "A", "url": "https://x.example/a"},'
                b' {"id": "a", "name": "B", "url": "https://x.example/b"}]'
            )

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "radio.json"
            with unittest.mock.patch.object(radio, "STATIONS_FILE", target):
                with self.assertRaises(ApiError):
                    radio.put_stations(Req())
            self.assertFalse(target.exists())

    def test_valid_list_is_saved_and_the_old_file_backed_up(self):
        from dac.api import radio

        class Req:
            body = b'[{"id": "a", "name": "A", "url": "https://x.example/a"}]'

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "radio.json"
            target.write_text("[]", encoding="utf-8")
            with unittest.mock.patch.object(radio, "STATIONS_FILE", target):
                status, _ = radio.put_stations(Req())
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))[0]["id"], "a")
            backups = list(Path(tmp).glob("radio.json.bak-*"))
            self.assertEqual(len(backups), 1)


class BootConfigTests(unittest.TestCase):
    def test_adds_replaces_and_removes_one_managed_block(self):
        with_block = BootConfig.with_block
        old = "[pi4]\narm_boost=1\n"
        first = with_block(old, ["dtparam=audio=off"])
        self.assertEqual(first, old + "\n# >>> spotify-dac (managed block, edit via install.sh) >>>\n[all]\ndtparam=audio=off\n# <<< spotify-dac <<<\n")
        self.assertEqual(with_block(first, ["dtparam=audio=off"]), first)
        self.assertEqual(with_block(first, ["dtoverlay=gpio-fan"]), first.replace("dtparam=audio=off", "dtoverlay=gpio-fan"))
        self.assertEqual(with_block(first, []), old)


if __name__ == "__main__":
    unittest.main()
