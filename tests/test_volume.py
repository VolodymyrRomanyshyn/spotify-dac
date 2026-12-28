"""The level: what is kept over a restart, what Soloist starts with, and the first seconds of Spotify on this device."""
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dac import paths  # noqa: E402


class SpotifyStartTests(unittest.TestCase):
    """Spotify sends its own level just after playback has come to this device; the saved one stays."""

    def setUp(self):
        from dac import volume
        self.v = volume
        self.now = 100.0
        self.guard = volume.StartGuard(clock=lambda: self.now)

    def event(self, kind, **fields):
        return self.guard.event({"type": kind, **fields}, lambda: 25)

    def test_level_of_spotify_is_answered_with_the_saved_one(self):
        self.event("auth_state", is_active=False)
        self.assertIsNone(self.event("volume_changed", volume=30))  # not active: the usual watcher has it
        self.event("device_changed", is_active=True)
        self.now += 0.13
        self.assertEqual(self.event("volume_changed", volume=56), 25)
        self.assertIsNone(self.event("volume_changed", volume=25))  # our own answer

    def test_the_phone_changes_the_level_after_the_start(self):
        self.event("device_changed", is_active=True)
        self.now += self.v.START_SECONDS
        self.assertFalse(self.guard.starting())
        self.assertIsNone(self.event("volume_changed", volume=56))

    def test_a_new_song_or_a_second_event_is_not_a_new_start(self):
        self.event("device_changed", is_active=True)
        self.now += 60
        self.event("device_changed", is_active=True)
        self.assertFalse(self.guard.starting())
        self.event("playback_changed", status="playing")
        self.now += 60
        for status in ("playing", "paused", "playing"):
            self.event("playback_changed", status=status)
            self.assertFalse(self.guard.starting())

    def test_playback_that_comes_paused_starts_with_its_first_sound(self):
        """Seen on a box: 8 s after it had come, and 0.9 s after Play, Spotify set 100%."""
        self.event("playback_state", status="paused", is_active=False)
        self.event("device_changed", is_active=True)
        self.now += 7
        self.assertIsNone(self.event("volume_changed", volume=30))  # somebody turns it up before
        self.event("playback_changed", status="playing")
        self.now += 0.9
        self.assertEqual(self.event("volume_changed", volume=100), 25)

    def test_a_playing_that_was_not_heard_here_is_no_first_sound(self):
        """It is from the device before, or shows for a moment while playback comes. The first Play is later."""
        here, away = ("device_changed", {"is_active": True}), ("device_changed", {"is_active": False})
        playing, paused = ("playback_changed", {"status": "playing"}), ("playback_changed", {"status": "paused"})
        for before in ((("playback_state", {"status": "playing", "is_active": False}), here, paused), (here, playing, paused),
                       (here, playing, away, here, paused), (here, playing, ("playback_changed", {"status": "buffering"}))):
            with self.subTest(before):
                self.guard.lost()
                for kind, fields in before:
                    self.event(kind, **fields)
                    self.now += 0.2
                self.now += 7
                self.assertFalse(self.guard.starting())
                self.event("playback_changed", status="playing")
                self.now += 0.9
                self.assertEqual(self.event("volume_changed", volume=100), 25)

    def test_playback_that_comes_playing_has_one_start(self):
        for first, second in ((("playback_changed", {"status": "playing"}), ("device_changed", {"is_active": True})),
                              (("device_changed", {"is_active": True}), ("playback_changed", {"status": "playing"}))):
            self.guard.lost()
            self.event(first[0], **first[1])
            self.event(second[0], **second[1])
            self.now += self.v.START_SECONDS
            self.event("playback_changed", status="playing")
            self.assertFalse(self.guard.starting())

    def test_coming_back_is_a_new_start(self):
        for gone in (lambda: self.event("device_changed", is_active=False), self.guard.lost):
            self.event("device_changed", is_active=True)
            self.now += 60
            gone()
            self.event("device_changed", is_active=True)
            self.assertTrue(self.guard.starting())

    def test_answers_are_limited(self):
        self.event("device_changed", is_active=True)
        answers = [self.event("volume_changed", volume=56) for _ in range(self.v.START_TRIES + 5)]
        self.assertEqual(answers.count(25), self.v.START_TRIES)


class BootMarkTests(unittest.TestCase):
    def setUp(self):
        from dac import volume
        self.v = volume
        self.tmp = tempfile.TemporaryDirectory()
        self.mark = Path(self.tmp.name) / "started"
        self.patch = unittest.mock.patch.object(volume, "BOOT_MARK", self.mark)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_first_start_after_boot_is_true_once(self):
        self.assertTrue(self.v.first_start_since_boot())
        self.assertFalse(self.v.first_start_since_boot())  # a restart of the service in the same boot

    def test_marker_missing_again_means_a_new_boot(self):
        self.v.first_start_since_boot()
        self.mark.unlink()  # /run is cleared at boot
        self.assertTrue(self.v.first_start_since_boot())


class StartLevelTests(unittest.TestCase):
    """Soloist starts at the level in use, or at the default after a boot; never at its own 40."""

    def setUp(self):
        from dac import volume
        self.v = volume
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        folder, self.start_file = Path(self.tmp.name), volume.START_FILE
        for name, path in (("VOLUME_FILE", folder / "volume.json"), ("START_FILE", folder / "level")):
            patch = unittest.mock.patch.object(volume, name, path)
            patch.start()
            self.addCleanup(patch.stop)
        self.unit = (Path(__file__).resolve().parents[1] / "files/systemd/soloist.service").read_text()

    def test_every_change_of_the_level_is_ready_for_the_next_start(self):
        for level in (25, 0, 62):
            self.v.Level().set(level)
            self.assertEqual(self.v.START_FILE.read_text(), f"{level}\n")
            self.assertEqual(self.v.stored(), level)

    def test_level_is_saved_when_the_start_file_cannot_be_written(self):
        blocked = Path(self.tmp.name) / "file"
        blocked.write_text("")
        with unittest.mock.patch.object(self.v, "START_FILE", blocked / "level"), unittest.mock.patch("builtins.print"):
            self.v.Level().set(30)
        self.assertEqual(self.v.stored(), 30)

    def start_soloist(self, default, level=None):
        """Runs the start command of the service with a stand-in for Soloist. Returns the arguments it gets."""
        fake, given, state = (Path(self.tmp.name) / name for name in ("soloist", "given", "level-in-use"))
        fake.write_text(f'#!/bin/sh\nif [ "$1" = setup-api-key ]; then echo "$@" > {given}; cat >> {given}; else printf "%s\\n" "$@"; env; fi\n')
        fake.chmod(0o755)
        state.unlink(missing_ok=True)
        if level is not None:
            state.write_text(level)
        command = re.search(r"^ExecStart=((?:.*\\\n)*.*)$", self.unit, re.M).group(1)
        self.assertNotIn("%", command)  # systemd would put something in its place
        command = command.replace("\\\n", " ").replace("$$", "$").replace("/usr/local/bin/soloist", str(fake))  # as systemd reads it
        self.assertIn(f"/{self.start_file.relative_to(paths.ROOT)}", command)
        command = command.replace(f"/{self.start_file.relative_to(paths.ROOT)}", str(state))
        env = {"DEVICE_NAME": "Living room", "SOLOIST_API_KEY": "secret-key-1", "SOLOIST_WS_PORT": "9090", "DEFAULT_VOLUME": default}
        done = subprocess.run(shlex.split(command), env=env, capture_output=True, text=True, check=True)
        self.assertEqual(given.read_text(), "setup-api-key\nsecret-key-1\n")
        self.assertNotIn("secret-key-1", done.stdout + done.stderr)  # neither in its command line nor in its environment
        return done.stdout.splitlines()[:6]

    def test_service_gives_soloist_the_default_level(self):
        for level in ("0", "7", "25", "99", "100"):
            self.assertEqual(self.start_soloist(level), ["--device-name", "Living room", "--ws", "127.0.0.1:9090", "--initial-volume", level])

    def test_the_level_in_use_wins_over_the_config(self):
        self.assertEqual(self.start_soloist("30", level="62\n")[-1], "62")

    def test_a_level_soloist_refuses_becomes_25(self):
        for level in ("", "101", "250", "25%", "abc", "-5", "2 5", "1000"):
            self.assertEqual(self.start_soloist(level)[-1], "25", level)
            self.assertEqual(self.start_soloist("30", level=level + "\n")[-1], "25", level)

    def begin(self, first_start):
        with unittest.mock.patch.object(self.v, "first_start_since_boot", return_value=first_start), \
                unittest.mock.patch.object(self.v.settings, "current", return_value={"DEFAULT_VOLUME": "25"}):
            level = self.v.Level()
            level.begin()
        return level.percent, self.v.stored(), self.v.START_FILE.read_text()

    def test_saved_level_is_ready_after_a_restart_of_the_web_service(self):
        self.v.Level().set(15)
        self.v.START_FILE.unlink()  # as after the install of this version
        self.assertEqual(self.begin(first_start=False), (15, 15, "15\n"))

    def test_default_is_ready_after_a_boot(self):
        self.v.Level().set(60)
        self.assertEqual(self.begin(first_start=True), (25, 25, "25\n"))

    def test_a_damaged_file_is_the_default(self):
        for text in ("", "{}", "[]", '{"percent": "x"}'):
            self.v.VOLUME_FILE.write_text(text)
            self.assertEqual(self.begin(first_start=False)[0], 25)


if __name__ == "__main__":
    unittest.main()
