"""The player: Spotify, the radio, AirPlay and the level together, with a Soloist and an mpv that speak the real protocols."""
import contextlib
import io
import json
import os
import random
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")

import fakes  # noqa: E402
from fakes import until  # noqa: E402

from dac import audio, helper, paths, player, settings, system, volume  # noqa: E402
from dac import sources  # noqa: E402
from dac.sources import airplay, radio, spotify, websocket  # noqa: E402
from dac.system import ApiError  # noqa: E402

ROCK = {"id": "rock", "url": "http://ok/rock", "fallback": ["http://ok/rock2"]}


class Sound:
    """PipeWire: the names of the streams that play."""
    def __init__(self, changed):
        self.names, self.changed, self.given = {}, changed, []

    def plays(self, name=""):
        return any(name in other for other in self.names)

    def levels(self, name):
        return {other: level for other, level in self.names.items() if name in other}

    def set_volume(self, name, percent):
        self.given.append((name, percent))
        self.names.update(dict.fromkeys(self.levels(name), percent))
        self.changed()

    def follow(self):
        pass

    close = follow

    def stream(self, name, plays=True, level=100):
        if plays:
            self.names[name] = level
        else:
            self.names.pop(name, None)
        self.changed()


class PlayerCase(unittest.TestCase):
    """A whole player, with its threads, on a box in a temporary folder."""
    soloist = dict(volume=25)
    saved = 25          # the level before the start
    default = 30        # Settings: the level after a boot
    boot = False
    station = None      # the state file from before the start

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.features, self.values = {"spotify", "radio", "airplay"}, {}
        self.airplay_on, self.calls = False, []
        for target, name, new in (
                (volume, "VOLUME_FILE", self.folder / "volume.json"), (volume, "START_FILE", self.folder / "level"),
                (volume, "BOOT_MARK", self.folder / "started"), (radio, "STATE_FILE", self.folder / "radio.json"),
                (radio, "session_folder", lambda: self.folder), (radio, "RECONNECT_WAIT", 0.05), (radio, "START_SECONDS", 1),
                (player, "PAUSE_SECONDS", 0.3), (player, "APPLY_SECONDS", 0.02), (player, "Sound", Sound),
                (volume, "START_SECONDS", 0.4), (spotify, "SKIP_POLL", 0.002), (spotify, "ANSWER_SECONDS", 1),
                (airplay.AirPlay, "read_events", lambda source: source._closed.wait()),
                (helper, "call", self.ask_helper), (airplay, "service_runs", lambda name: self.airplay_on),
                (settings, "current", lambda: dict(settings.defaults("pi"), DEFAULT_VOLUME=str(self.default),
                                                   SOLOIST_WS_PORT=str(self.phone.port), **self.values)),
                *((module, "feature_on", lambda name: name in self.features) for module in (player, spotify, airplay))):
            patch = unittest.mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)
        self.out = io.StringIO()
        output = contextlib.redirect_stdout(self.out)
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        if not self.boot:
            volume.BOOT_MARK.touch()
        volume.VOLUME_FILE.write_text(json.dumps({"percent": self.saved}))
        if self.station:
            radio.STATE_FILE.write_text(json.dumps(self.station))
        self.phone = fakes.Soloist(**self.soloist)
        self.mpv = fakes.Mpv(self.folder)
        self.addCleanup(self.mpv.close)
        self.addCleanup(self.phone.close)
        self.before_start()
        self.p = player.Player()
        self.p.start()
        self.addCleanup(self.p.close)
        self.is_soon(lambda: self.p.spotify.volume is not None and self.p.radio._socket, "the player does not connect")

    def before_start(self):
        pass

    def ask_helper(self, action, on):
        self.calls.append(f"{'start' if on else 'stop'} spotify-dac-{action}.service")
        self.airplay_on = on
        return {}

    def is_soon(self, question, message=None):
        self.assertTrue(until(question), message or self.out.getvalue())

    def stays(self, question, seconds=0.3):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.assertTrue(question(), self.out.getvalue())
            time.sleep(0.01)

    def level(self):
        """The level everywhere, when it is the same everywhere."""
        found = {self.p.level.percent, self.phone.volume}
        return found.pop() if len(found) == 1 else None


class OneSourceTests(PlayerCase):
    def test_a_station_pauses_spotify_and_turns_airplay_off(self):
        self.phone.change(status="playing", active=True)
        self.airplay_on = True
        self.is_soon(lambda: self.p.spotify.playing)
        self.is_soon(lambda: not self.airplay_on)  # Spotify turned it off
        self.airplay_on = True
        self.assertEqual(self.p.play_station(ROCK), ("rock", "http://ok/rock"))
        self.assertEqual((self.phone.status, self.airplay_on, self.mpv.playing), ("paused", False, "http://ok/rock"))
        self.stays(lambda: self.p.radio.now()["playing"] == "rock", 0.6)  # the pause of Spotify is no new start
        self.assertEqual(self.p.now()["radio"], {"playing": "rock", "title": None, "reconnecting": False})

    def test_a_pause_that_takes_a_moment_is_no_new_start(self):
        self.phone.pause_seconds = 0.15
        self.phone.change(status="playing", active=True)
        self.is_soon(lambda: self.p.spotify.playing)
        self.p.play_station(ROCK)
        self.phone.change(position=5000)  # it is still playing, and says so
        self.stays(lambda: self.mpv.playing == "http://ok/rock", 0.6)

    def test_spotify_stops_the_radio_for_good_and_airplay(self):
        self.p.play_station(ROCK)
        time.sleep(0.35)
        self.airplay_on = True
        self.phone.change(status="playing", active=True)
        self.is_soon(lambda: self.mpv.playing is None and not self.airplay_on)
        self.assertFalse(radio.STATE_FILE.exists())
        self.phone.change(status="paused")
        self.stays(lambda: self.mpv.playing is None)

    def test_a_song_on_another_device_leaves_the_radio_alone(self):
        self.p.play_station(ROCK)
        time.sleep(0.35)
        self.phone.change(status="playing", active=False)
        self.stays(lambda: self.mpv.playing is not None)

    def test_airplay_stops_the_radio_and_spotify(self):
        self.p.play_station(ROCK)
        self.phone.status = "playing"
        self.p.turn_airplay(True)
        self.assertEqual((self.airplay_on, [name for name in self.phone.commands if isinstance(name, str)][-1]), (True, "pause"))
        self.is_soon(lambda: self.mpv.playing is None)
        self.p.turn_airplay(False)
        self.assertFalse(self.airplay_on)

    def test_an_apple_device_stops_the_radio(self):
        self.p.play_station(ROCK)
        time.sleep(0.35)
        self.airplay_on = True
        self.p.sound.stream("shairport-sync", False)
        self.stays(lambda: self.mpv.playing is not None, 0.1)
        self.p.sound.stream("shairport-sync")
        self.is_soon(lambda: self.mpv.playing is None)

    def test_a_station_while_airplay_plays_and_soloist_is_slow(self):
        """The others need longer to stop than PAUSE_SECONDS."""
        self.airplay_on = True
        self.p.sound.stream("shairport-sync")
        ask, stop = self.p.spotify.ask, self.p.airplay.stop
        self.p.spotify.ask = lambda *args, **more: (time.sleep(0.5), ask(*args, **more))
        self.p.airplay.stop = lambda: (time.sleep(0.5), stop(), self.p.sound.stream("shairport-sync", False))
        threading.Thread(target=self.p.play_station, args=(ROCK,)).start()
        self.is_soon(lambda: self.mpv.playing)
        self.p.sound.changed()
        self.stays(lambda: self.mpv.playing, 1.5)
        self.assertFalse(self.airplay_on)

    def test_a_station_chosen_while_airplay_is_turned_on(self):
        ask = self.p.spotify.ask
        self.p.spotify.ask = lambda *args, **more: (time.sleep(0.2), ask(*args, **more))[1]
        first = threading.Thread(target=self.p.turn_airplay, args=(True,))
        first.start()
        self.is_soon(lambda: self.p._switching)
        self.p.play_station(ROCK)
        first.join(5)
        self.assertEqual((self.airplay_on, self.mpv.playing), (False, "http://ok/rock"))

    def test_spotify_that_does_not_pause_wins_after_a_moment(self):
        """Never two at once."""
        self.phone.refuse["pause"] = "no"
        self.phone.change(status="playing", active=True)
        self.is_soon(lambda: self.p.spotify.playing)
        self.p.play_station(ROCK)
        self.is_soon(lambda: self.mpv.playing is None)

    def test_the_newest_station_wins(self):
        answers = []
        slow = threading.Thread(target=lambda: answers.append(self.p.play_station({"id": "slow", "url": "http://slow"})))
        slow.start()
        self.is_soon(lambda: self.mpv.playing == "http://slow")
        self.assertEqual(self.p.play_station(ROCK)[0], "rock")
        slow.join(5)
        self.assertEqual(answers, [("rock", "http://slow")])  # what plays now
        self.assertEqual(self.mpv.playing, "http://ok/rock")

    def test_stop_ends_a_start_that_takes_long(self):
        answers = []
        slow = threading.Thread(target=lambda: answers.append(self.p.play_station({"id": "slow", "url": "http://slow"})[0]))
        slow.start()
        self.is_soon(lambda: self.mpv.playing == "http://slow")
        self.assertTrue(self.p.stop_radio())
        slow.join(5)
        self.assertEqual(answers, [None])
        self.is_soon(lambda: self.mpv.playing is None)

    def test_a_source_that_is_off_is_not_shown(self):
        self.features.discard("spotify")
        now = self.p.now()
        self.assertIsNone(now["spotify"])
        self.assertEqual(now["features"], {"spotify": False, "radio": True, "airplay": True})

    def test_soloist_that_is_gone_does_not_hide_the_others(self):
        self.p.play_station(ROCK)
        self.phone.close()
        self.is_soon(lambda: self.p.now()["spotify"] is None)
        self.assertEqual(self.p.now()["radio"]["playing"], "rock")
        self.assertEqual(self.p.play_station(ROCK)[0], "rock")  # and nothing waits for it


class LevelTests(PlayerCase):
    def test_the_app_changes_all(self):
        self.p.play_station(ROCK)
        self.assertTrue(self.p.set_volume(40))
        self.is_soon(lambda: self.level() == 40 and self.mpv.volume == 40)
        self.stays(lambda: self.level() == 40, 0.1)

    def test_a_station_starts_at_the_level(self):
        self.p.set_volume(33)
        self.is_soon(lambda: self.mpv.volume == 33)
        self.mpv.levels.clear()
        self.p.play_station(ROCK)
        self.assertEqual(set(self.mpv.levels), {33})  # never at another one, not even for a moment

    def test_the_phone_changes_the_radio_too(self):
        self.p.play_station(ROCK)
        self.phone.change(volume=61)
        self.is_soon(lambda: self.p.level.percent == 61 and self.mpv.volume == 61)

    def test_a_level_that_soloist_does_not_carry_out(self):
        self.p.play_station(ROCK)
        self.phone.refuse["set_volume"] = "not now"
        self.assertFalse(self.p.set_volume(60))
        self.phone._send(self.phone.state())  # for another reason, with its old level
        self.stays(lambda: (self.p.level.percent, self.mpv.volume) == (60, 60), 0.2)
        self.phone.refuse.clear()
        self.p.set_volume(61)
        self.is_soon(lambda: self.level() == 61)
        self.p.spotify.ask = lambda *args, **more: {}  # it says yes, and does nothing
        self.assertTrue(self.p.set_volume(70))
        self.phone._send(self.phone.state())
        self.is_soon(lambda: self.mpv.volume == 70)
        self.stays(lambda: (self.p.level.percent, self.mpv.volume) == (70, 70), 0.2)

    def test_a_refused_level_is_sent_again(self):
        with unittest.mock.patch.object(player, "APPLY_SECONDS", 0.2):
            self.phone.refuse["set_volume"] = "not now"
            self.assertFalse(self.p.set_volume(60))
            self.phone.refuse.clear()
            self.is_soon(lambda: self.level() == 60)

    def test_a_level_that_was_never_carried_out_is_forgotten(self):
        """Later it may be one that the phone chooses."""
        ask = self.p.spotify.ask
        with unittest.mock.patch.object(player, "ECHO_SECONDS", 0.05):
            self.p.spotify.ask = lambda *args, **more: {}
            self.p.set_volume(70)
            self.p.spotify.ask = ask
            time.sleep(0.1)
            for level in (40, 70):
                self.phone.change(volume=level)
                self.is_soon(lambda: self.p.level.percent == level)
            self.stays(lambda: self.level() == 70, 0.2)

    def test_spotify_starts_when_soloist_has_not_taken_the_level(self):
        """It reports no other level then, so only the start itself says that there is something to do."""
        self.phone.refuse["set_volume"] = "not active"
        self.assertFalse(self.p.set_volume(60))
        self.is_soon(lambda: self.p._tries == player.MAX_APPLY_TRIES)
        time.sleep(0.1)  # the last try is counted before it is sent
        self.phone.refuse.clear()
        self.stays(lambda: self.phone.volume == 25, 0.1)
        self.phone.change(status="playing", active=True)
        self.is_soon(lambda: self.level() == 60)

    def test_the_phone_goes_back_to_the_level_of_the_guard(self):
        self.phone.change(status="playing", active=True)
        self.phone.change(volume=40)
        self.is_soon(lambda: self.level() == 25)
        time.sleep(0.45)  # the guard is over
        for level in (40, 25):
            self.phone.change(volume=level)
            self.is_soon(lambda: self.p.level.percent == level)
            self.stays(lambda: self.level() == level, 0.1)

    def test_a_retry_that_is_carried_out_late(self):
        with unittest.mock.patch.object(player, "ECHO_SECONDS", 0.1), unittest.mock.patch.object(player, "APPLY_SECONDS", 60):
            self.p._next_try = time.monotonic() + 60
            self.phone.refuse["set_volume"] = "not now"
            self.p.set_volume(60)
            self.phone.refuse.clear()
            ask = self.p.spotify.ask  # the wait is before ask(): in it, the reports of Soloist would wait too
            self.p.spotify.ask = lambda *args, **more: (time.sleep(0.3), ask(*args, **more))[1]
            retry = threading.Thread(target=self.p._tell_spotify)
            retry.start()
            time.sleep(0.05)
            self.p.set_volume(30)
            retry.join(5)
            self.stays(lambda: self.p.level.percent == 30, 0.2)
            self.is_soon(lambda: self.level() == 30)

    def test_signing_out_and_in(self):
        self.p.set_volume(33)
        self.phone.logged_in = False
        self.phone._send(self.phone.auth())
        self.is_soon(lambda: self.p.spotify.volume is None)
        self.phone.logged_in, self.phone.volume = True, 70
        self.phone._send(self.phone.auth())
        self.phone._send(self.phone.state())
        self.is_soon(lambda: self.level() == 33)

    def test_a_slow_soloist(self):
        """It carries a level out later than ECHO_SECONDS."""
        ask = self.p.spotify.ask  # the wait is before ask(): in it, the reports of Soloist would wait too
        self.p.spotify.ask = lambda *args, **more: (time.sleep(0.4), ask(*args, **more))[1]
        with unittest.mock.patch.object(player, "ECHO_SECONDS", 0.2):
            first = threading.Thread(target=self.p.set_volume, args=(60,))
            first.start()
            self.is_soon(lambda: self.p.level.percent == 60)
            self.p.set_volume(30)
            first.join(5)
            self.is_soon(lambda: self.level() == 30)
            self.stays(lambda: self.level() == 30, 0.2)

    def test_a_finger_on_the_slider(self):
        """What Soloist reports is older than what it was told last: it must not go back."""
        seen = set()
        for level in range(30, 60):
            self.p.set_volume(level)
            seen.add(self.p.level.percent)
        self.assertEqual(seen, set(range(30, 60)))
        self.stays(lambda: self.p.level.percent == 59, 0.2)
        self.assertEqual(self.phone.volume, 59)

    def test_changes_at_the_same_time_end_at_one_level(self):
        ask = self.p.spotify.ask
        self.p.spotify.ask = lambda *args, **fields: (time.sleep(random.random() / 100), ask(*args, **fields))
        for _ in range(10):
            jobs = [threading.Thread(target=self.p.set_volume, args=(level,)) for level in range(40, 48)]
            for job in jobs:
                job.start()
            for job in jobs:
                job.join(5)
            last = self.p.level.percent
            self.assertEqual(self.phone.volume, last)
            self.is_soon(lambda: not self.p._sent)
            self.assertEqual(self.p.level.percent, last)

    def test_spotify_starts_at_the_level(self):
        self.phone.level_at_start = 56
        self.phone.change(status="playing", active=True)
        self.is_soon(lambda: self.phone.volume == 25)
        self.assertIn("Spotify started with 56%, back to 25%", self.out.getvalue())
        self.stays(lambda: self.p.level.percent == 25, 0.5)
        self.phone.change(volume=70)  # later the phone may change it
        self.is_soon(lambda: self.p.level.percent == 70)

    def test_spotify_comes_paused_and_is_loud_at_the_first_play(self):
        self.phone.change(status="paused", active=True)
        time.sleep(0.45)
        self.assertFalse(self.p.guard.starting())
        self.phone.change(status="playing")
        self.phone.change(volume=100)
        self.is_soon(lambda: self.phone.volume == 25)
        self.stays(lambda: self.p.level.percent == 25, 0.5)
        self.phone.change(volume=70)  # later the phone may change it
        self.is_soon(lambda: self.p.level.percent == 70)

    def test_spotify_that_played_elsewhere_comes_paused(self):
        self.phone.change(status="playing", active=False)
        self.phone.change(active=True)
        self.phone.change(status="paused")
        time.sleep(0.45)
        self.assertFalse(self.p.guard.starting())
        self.phone.change(status="playing")
        self.phone.change(volume=100)
        self.is_soon(lambda: self.phone.volume == 25)
        self.stays(lambda: self.p.level.percent == 25, 0.5)

    def test_the_app_can_change_it_while_spotify_starts(self):
        self.phone.level_at_start = 56
        self.phone.change(status="playing", active=True)
        self.p.set_volume(45)
        self.is_soon(lambda: self.level() == 45)
        self.stays(lambda: self.level() == 45, 0.6)

    def test_soloist_that_comes_back_gets_the_level(self):
        self.p.set_volume(47)
        self.phone.volume = 40  # its own default
        self.phone.drop()
        self.is_soon(lambda: self.level() == 47)

    def test_a_restart_of_the_app_while_spotify_plays(self):
        """Playback did not just come here, but nobody can tell: the level must not wait for that."""
        self.p.set_volume(47)
        self.phone.active, self.phone.volume = True, 40
        with unittest.mock.patch.object(volume, "START_SECONDS", 60):
            self.phone.drop()
            self.is_soon(lambda: self.level() == 47)

    def test_soloist_that_comes_back_active_is_a_new_start(self):
        self.phone.change(status="playing", active=True)
        time.sleep(0.45)
        self.assertFalse(self.p.guard.starting())
        self.phone.drop()
        self.is_soon(lambda: self.p.guard.starting())
        self.phone.change(volume=56)
        self.is_soon(lambda: self.level() == 25)

    def test_the_answer_of_the_guard_that_comes_back_late(self):
        """The app changed the level meanwhile: what Soloist reports then is older."""
        self.phone.close()
        self.is_soon(lambda: not self.p.spotify.reachable)
        tell = lambda **event: self.p.spotify._event(json.dumps(event))  # noqa: E731
        tell(type="playback_state", volume=25, status="paused", is_active=False)
        tell(type="device_changed", is_active=True)
        tell(type="volume_changed", volume=56)
        self.p.set_volume(45)
        time.sleep(0.45)
        tell(type="volume_changed", volume=25)
        self.assertEqual(self.p.level.percent, 45)

    def test_a_refused_level_is_sent_five_times(self):
        self.phone.refuse["set_volume"] = "not now"
        self.phone.volume, self.phone.commands[:] = 40, []
        self.phone.drop()
        self.is_soon(lambda: len(self.phone.commands) >= player.MAX_APPLY_TRIES)
        self.stays(lambda: self.phone.commands == [("set_volume", "command", 25)] * player.MAX_APPLY_TRIES)
        self.phone.change(volume=55)  # the phone still can
        self.is_soon(lambda: self.p.level.percent == 55)

    def test_the_level_is_kept_for_the_next_start(self):
        self.p.set_volume(62)
        self.p.set_volume(63)
        self.p.close()
        self.assertEqual(volume.stored(), 63)
        self.assertEqual(volume.START_FILE.read_text(), "63\n")

    def test_a_finger_does_not_wear_the_card_out(self):
        with unittest.mock.patch.object(volume.files, "write", wraps=volume.files.write) as write:
            for level in range(100):
                self.p.level.set(level)
            self.assertLessEqual(write.call_count, 2)  # one for each of the two files
            self.is_soon(lambda: self.p.level.save_soon() == 3600)
            self.assertEqual(volume.stored(), 99, self.out.getvalue())
            written = write.call_count
            self.p.level.save()  # nothing new
            self.assertEqual(write.call_count, written)


class AfterABootTests(PlayerCase):
    boot, saved = True, 80

    def test_it_begins_at_the_default(self):
        self.assertEqual((self.p.level.percent, volume.stored()), (30, 30))
        self.is_soon(lambda: self.level() == 30)
        self.assertFalse(volume.first_start_since_boot())


class AfterARestartTests(PlayerCase):
    saved, station = 45, {"station": "rock", "url": "http://ok/rock", "addresses": ["http://ok/rock", "http://ok/2"]}

    def before_start(self):
        self.mpv.playing = "http://ok/rock"

    def test_the_music_went_on(self):
        self.is_soon(lambda: self.p.radio.now() == {"playing": "rock", "title": None, "reconnecting": False})
        self.assertEqual((self.mpv.loaded, self.p.level.percent, self.mpv.volume), ([], 45, 45))
        self.mpv.end()
        self.is_soon(lambda: self.mpv.loaded == ["http://ok/rock"])


class AfterARestartWithoutMpvTests(PlayerCase):
    """Also the update from the version before: there the music ends with the web interface."""
    station = AfterARestartTests.station

    saved = 45

    def test_the_level_too(self):
        self.is_soon(lambda: self.mpv.playing)
        self.assertEqual(set(self.mpv.levels), {45})

    def test_the_station_starts_again(self):
        self.assertTrue(until(lambda: self.mpv.playing == "http://ok/rock", radio.RESTORE_SECONDS / 2))


class AfterARestartWithoutAStationTests(PlayerCase):
    def before_start(self):
        self.mpv.playing = "http://ok/rock"

    def test_what_nobody_wants_is_stopped(self):
        self.is_soon(lambda: self.mpv.playing is None)


class RadioTests(PlayerCase):
    def play(self, *addresses):
        return self.p.play_station({"id": "rock", "url": addresses[0], "fallback": list(addresses[1:])})

    def test_the_next_address_is_tried(self):
        self.assertEqual(self.play("http://bad", "http://ok/2"), ("rock", "http://ok/2"))
        self.assertEqual(self.p.radio.now()["playing"], "rock")

    def test_an_address_that_never_answers(self):
        started = time.monotonic()
        self.assertEqual(self.play("http://slow", "http://ok/2")[1], "http://ok/2")
        self.assertLess(time.monotonic() - started, 2)

    def test_a_state_that_cannot_be_written(self):
        """A full /run must not end the thread of the radio."""
        with unittest.mock.patch.object(radio.files, "write", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(self.play("http://ok/1")[1], "http://ok/1")
        self.assertIn("No space left", self.out.getvalue())
        self.assertEqual(self.play("http://ok/2")[1], "http://ok/2")
        self.assertTrue(radio.STATE_FILE.exists())

    def test_a_title_in_an_old_encoding(self):
        self.play("http://ok/1")
        self.mpv.tell(event="property-change", id=1, name="media-title", data="Song 1")
        self.is_soon(lambda: self.p.radio.now()["title"] == "Song 1")
        for link in self.mpv._links:
            link.sendall(b'{"event": "property-change", "id": 1, "name": "media-title", "data": "Mi\xb3o\xb6\xe6"}\n')
        self.is_soon(lambda: self.p.radio.now()["title"].startswith("Mi"))

    def test_no_address_answers(self):
        with self.assertRaises(ApiError) as caught:
            self.play("http://bad", "http://bad2")
        self.assertEqual(caught.exception.status, 502)
        self.assertEqual((self.p.radio.now()["playing"], radio.STATE_FILE.exists(), self.mpv.playing), (None, False, None))

    def test_only_web_addresses(self):
        with self.assertRaises(ApiError) as caught:
            self.play("file:///etc/passwd")
        self.assertEqual((caught.exception.status, self.mpv.loaded), (400, []))

    def test_a_stream_that_ends_comes_back(self):
        self.play("http://ok/1", "http://ok/2")
        self.mpv.end()
        self.is_soon(lambda: self.mpv.loaded == ["http://ok/1"] * 2 and self.p.radio.now()["reconnecting"] is False)
        self.assertEqual(json.loads(radio.STATE_FILE.read_text()), {"station": "rock", "url": "http://ok/1", "addresses": ["http://ok/1", "http://ok/2"]})

    def test_a_stream_that_drops_at_once_changes_the_address_and_ends(self):
        self.play("http://ok/1", "http://ok/2")
        for tries in range(1, radio.RECONNECT_TRIES + 1):
            self.mpv.end("error")
            self.is_soon(lambda: len(self.mpv.loaded) == tries + 1 and self.p.radio.choice.phase == radio.PLAYING)
        self.mpv.end()
        self.is_soon(lambda: not self.p.radio.active)
        self.assertEqual(self.mpv.loaded[1:], ["http://ok/1", "http://ok/2"] * 3)
        self.assertFalse(radio.STATE_FILE.exists())

    def test_a_steady_stream_gets_all_tries_again(self):
        self.play("http://ok/1")
        self.p.radio.choice.tries = radio.RECONNECT_TRIES
        self.p.radio.choice.since -= radio.RECONNECT_STEADY
        self.mpv.end()
        self.is_soon(lambda: len(self.mpv.loaded) == 2 and self.p.radio.choice.tries == 1)

    def test_a_station_that_waits_is_shown_and_can_be_stopped(self):
        self.play("http://ok/1")
        with unittest.mock.patch.object(radio, "RECONNECT_WAIT", 60):
            self.p.radio.choice.addresses = ["http://bad"]
            self.mpv.end()
            self.is_soon(lambda: self.p.radio.now() == {"playing": "rock", "title": None, "reconnecting": True} and len(self.mpv.loaded) == 2)
            self.assertTrue(self.p.stop_radio())
        self.assertEqual(self.p.radio.now()["playing"], None)
        self.assertFalse(self.p.stop_radio())

    def test_it_does_not_come_back_over_another_source_or_when_it_is_off(self):
        for change in (lambda: self.features.discard("radio"), lambda: (setattr(self.phone, "status", "playing"), setattr(self.phone, "active", True))):
            self.features.add("radio")
            self.play("http://ok/1")
            loaded = len(self.mpv.loaded)
            with self.p._switch():  # so that this rule is alone
                change()
                self.phone._send(self.phone.state())
                self.is_soon(lambda: self.p.spotify.playing == (self.phone.status == "playing"))
                self.mpv.end()
                self.is_soon(lambda: not self.p.radio.active)
            self.assertEqual(len(self.mpv.loaded), loaded)

    def test_the_power_switch_is_not_a_drop(self):
        """nespi-power removes the file and stops the service."""
        self.play("http://ok/1")
        radio.STATE_FILE.unlink()
        self.mpv.close()
        self.is_soon(lambda: not self.p.radio.active)
        self.mpv.start()
        self.stays(lambda: self.mpv.playing is None)

    def test_mpv_that_was_restarted_gets_the_station_again(self):
        self.play("http://ok/1")
        self.p.set_volume(52)
        self.mpv.close()
        self.is_soon(lambda: self.p.radio.now()["reconnecting"])
        self.mpv.volume = 100
        self.mpv.start()
        self.is_soon(lambda: self.mpv.playing == "http://ok/1" and self.mpv.volume == 52)

    def test_a_lost_connection_is_no_silence(self):
        self.play("http://ok/1")
        self.mpv.drop()
        self.is_soon(lambda: self.p.radio._socket and not self.p.radio.now()["reconnecting"])
        self.assertEqual(self.mpv.playing, "http://ok/1")

    def test_a_station_chosen_while_mpv_starts(self):
        self.mpv.close()
        self.is_soon(lambda: self.p.radio._socket is None)
        threading.Timer(0.3, self.mpv.start).start()
        self.assertEqual(self.play("http://ok/1")[0], "rock")

    def test_without_mpv_it_says_so(self):
        self.mpv.close()
        with self.assertRaises(ApiError):
            self.play("http://ok/1")

    def test_the_title(self):
        self.mpv.title = "Queen - One Vision"
        self.play("http://ok/1")
        self.assertEqual(self.p.now()["radio"]["title"], "Queen - One Vision")
        self.mpv.tell(event="property-change", id=1, name="media-title", data="News")
        self.is_soon(lambda: self.p.now()["radio"]["title"] == "News")


class RadioStepTests(unittest.TestCase):
    """One event after the other, with a clock that stands still."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for patch in (unittest.mock.patch.object(radio, "STATE_FILE", Path(folder.name) / "radio.json"), unittest.mock.patch("builtins.print")):
            patch.start()
            self.addCleanup(patch.stop)
        self.clock = 1000.0
        self.r = radio.Radio(clock=lambda: self.clock)
        self.sent = []
        self.r._send = lambda *command, then=None: self.sent.append((command[0], then))
        self.r._socket = object()
        self.r._news.acquire()  # as the thread that follows mpv
        self.entry = 0

    def event(self, name, **more):
        self.r._event({"event": name, **more})

    def answer(self, command, data):
        """What mpv says to the last of these commands."""
        next(then for name, then in reversed(self.sent) if name == command)({"data": data})

    def plays(self):
        self.entry += 1
        self.answer("loadfile", {"playlist_entry_id": self.entry})
        self.event("start-file", playlist_entry_id=self.entry)
        self.event("playback-restart")

    def drops(self):
        self.event("end-file", reason="eof")
        self.answer("get_property", True)

    def test_what_the_station_before_does_is_not_taken_for_the_new_one(self):
        self.r.play("a", ["http://a"], 25)
        self.plays()
        choice = self.r.play("b", ["http://b"], 25)
        self.answer("loadfile", {"playlist_entry_id": 2})
        self.event("playback-restart")  # of "a"
        self.assertEqual(choice.phase, radio.STARTING)
        self.event("start-file", playlist_entry_id=2)
        self.event("playback-restart")
        self.assertEqual(choice.phase, radio.PLAYING)

    def test_the_first_try_is_at_once_and_the_next_ones_wait(self):
        choice = self.r.play("a", ["http://a"], 25)
        self.plays()
        self.clock += 5
        self.drops()
        self.assertEqual(self.r._tick(), radio.START_SECONDS)  # it is starting again already
        self.plays()
        self.clock += 1
        self.drops()
        self.assertEqual((choice.phase, self.r._tick()), (radio.WAITING, radio.RECONNECT_WAIT - 1))

    def test_a_try_that_takes_too_long_is_stopped(self):
        """Otherwise the station could begin later, when the app shows it as waiting or as over."""
        choice = self.r.play("a", ["http://a"], 25)
        self.plays()
        for tries in range(1, radio.RECONNECT_TRIES + 1):
            self.drops() if tries == 1 else None
            self.clock = choice.due
            self.r._tick()  # it tries again
            self.assertEqual((choice.phase, choice.tries), (radio.STARTING, tries))
            self.clock = choice.due
            self.r._tick()
            self.assertEqual((choice.phase, self.sent[-1][0]), (radio.WAITING, "stop"))
        self.clock = choice.due
        self.sent.append(("nothing", None))
        self.r._tick()
        self.assertEqual((self.r.active, self.sent[-1][0]), (False, "stop"))

    def test_a_late_answer_about_the_start_before(self):
        choice = self.r.play("a", ["http://a"], 25)
        self.plays()
        self.event("end-file", reason="error")
        late = self.sent[-1][1]
        self.drops()
        self.r._tick()
        self.assertEqual(choice.phase, radio.STARTING)
        self.answer("loadfile", {"playlist_entry_id": 2})
        late({"data": True})
        self.assertEqual(choice.phase, radio.STARTING)

    def test_dead_addresses_at_the_start_are_no_drops(self):
        choice = self.r.play("a", [f"http://{number}" for number in range(7)], 25)
        for _ in range(6):
            self.clock = choice.due
            self.r._tick()
        self.plays()
        self.assertEqual((choice.url, choice.addresses[:2], choice.tries), ("http://6", ["http://6", "http://0"], 0))
        self.drops()
        self.r._tick()
        self.assertEqual((choice.phase, choice.url, choice.tries), (radio.STARTING, "http://6", 1))

    def test_the_power_switch_wins_in_every_moment(self):
        def start():
            self.r.play("a", ["http://a"], 25)
            self.plays()
            self.assertTrue(radio.STATE_FILE.exists())

        start()
        radio.STATE_FILE.unlink()
        self.drops()
        self.assertFalse(self.r.active)
        start()  # while it waits
        self.drops()
        radio.STATE_FILE.unlink()
        self.assertEqual(self.r._tick(), 30)
        self.assertFalse(self.r.active)
        start()  # while it starts again
        self.drops()
        self.r._tick()
        radio.STATE_FILE.unlink()
        self.plays()
        self.assertEqual((self.r.active, self.sent[-1][0], radio.STATE_FILE.exists()), (False, "stop", False))


class SpotifyTests(PlayerCase):
    def test_a_song(self):
        now = self.p.now()["spotify"]
        self.assertEqual(now, {"name": "Song 0", "artists": ["Artist", "Guest"], "uri": "spotify:track:song0", "status": "paused",
                               "cover": "https://i.scdn.co/image/0", "duration_ms": 200000, "position_ms": 1000, "volume": 25})

    def test_the_position_moves_only_while_it_plays(self):
        self.phone.change(status="playing", active=True, position=5000)
        self.is_soon(lambda: 5050 < self.p.spotify.now()["position_ms"] < 9000)
        self.phone.change(status="paused", position=199000)
        self.is_soon(lambda: self.p.spotify.now()["position_ms"] == 199000)
        self.stays(lambda: self.p.spotify.now()["position_ms"] == 199000, 0.05)

    def test_a_clock_that_is_set_does_not_move_the_song(self):
        """A Pi has no clock that runs without power: its time jumps when the network is there."""
        for wrong in (-10**9, 10**9):
            self.p.spotify._anchor({"position_ms": 7000, "timestamp_ms": time.time() * 1000 + wrong, "speed": 1})
            self.assertLess(abs(self.p.spotify.now()["position_ms"] - 7000), 100)

    def test_the_position_ends_with_the_song(self):
        self.p.spotify._anchor({"position_ms": 199999, "timestamp_ms": time.time() * 1000 - 1900, "speed": 1})
        self.assertEqual(self.p.spotify.now()["position_ms"], 200000)

    def test_controls(self):
        for action, sent in (("play", "play"), ("next", "skip_next"), ("prev", "skip_prev"), ("pause", "pause")):
            self.p.spotify.control(action)
            self.assertEqual(self.phone.commands[-1], sent)
        self.p.spotify.control("seek", 30000)
        self.assertEqual(self.phone.commands[-1], ("seek", "command", 30000))
        self.p.spotify.control("play", uri="spotify:album:abc")
        self.assertEqual(self.phone.commands[-1], ("play", "command", "spotify:album:abc"))

    def test_a_refusal_says_why(self):
        self.phone.refuse["play"] = "no active context"
        with self.assertRaises(ApiError) as caught:
            self.p.spotify.control("play")
        self.assertEqual((caught.exception.status, caught.exception.message), (502, "Soloist did not accept 'play': no active context"))
        self.p.spotify.control("pause")  # the next one works

    def test_soloist_that_says_nothing_is_left_and_tried_again(self):
        self.phone.deaf = True
        with self.assertRaises(ApiError) as caught:
            self.p.spotify.control("play")
        self.assertEqual(caught.exception.status, 504)
        with unittest.mock.patch.object(spotify, "CHECK_SECONDS", 0.05), unittest.mock.patch.object(spotify, "ANSWER_SECONDS", 0.1):
            self.phone.drop()
            self.is_soon(lambda: "it does not answer" in self.out.getvalue())
            self.phone.deaf = False
            self.is_soon(lambda: self.p.spotify.reachable)
        self.assertIn("get_state", self.phone.commands)  # in case that an event was lost

    def test_the_user_signs_out(self):
        self.phone.logged_in = False
        self.phone._send(self.phone.auth())
        self.is_soon(lambda: self.p.now()["spotify"] is None)

    def test_the_end_of_the_app_is_no_error(self):
        started = time.monotonic()
        self.p.close()
        self.assertLess(time.monotonic() - started, 1)
        self.assertNotIn("ended", self.out.getvalue())

    def test_nobody_is_signed_in(self):
        self.phone.logged_in = False
        self.phone.drop()
        self.is_soon(lambda: self.p.spotify.logged_in is False)
        self.assertTrue(self.p.spotify.reachable)
        self.assertIsNone(self.p.now()["spotify"])

    def test_a_queue(self):
        songs = self.p.spotify.queue()
        self.assertEqual((len(songs), songs[0]["uid"], songs[0]["name"]), (10, "u1", "Song 1"))


class SocketTests(unittest.TestCase):
    """The frames of a WebSocket."""

    def link(self, *parts):
        ours, theirs = websocket.socket.socketpair()
        link = websocket.WebSocket.__new__(websocket.WebSocket)
        link._buffer, link._parts, link._sending, link._socket = b"", b"", threading.Lock(), ours
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)

        def send():
            for part in parts:
                theirs.sendall(part)
                time.sleep(0.005)
        threading.Thread(target=send, daemon=True).start()
        return link, theirs

    def test_messages_of_every_length_in_pieces(self):
        for size in (0, 125, 126, 65535, 65536, 200000):
            data = fakes.Soloist.frame(b"x" * size)
            link, _ = self.link(data[:1], data[1:3], data[3:9], data[9:])
            self.assertEqual(link.receive(5), "x" * size)

    def test_a_pause_in_the_middle_loses_nothing(self):
        data = fakes.Soloist.frame(b"hello")
        link, theirs = self.link(data[:4])
        self.assertIsNone(link.receive(0.05))
        theirs.sendall(data[4:] + fakes.Soloist.frame(b"next"))
        self.assertEqual((link.receive(1), link.receive(1)), ("hello", "next"))

    def test_parts_pings_and_the_end(self):
        frame = fakes.Soloist.frame
        link, theirs = self.link(frame(b"a", 0x01) + frame(b"are you there", 0x89) + frame(b"b", 0x80) + frame(b"", 0x88))
        self.assertEqual(link.receive(1), "ab")
        answer = theirs.recv(100)
        self.assertEqual((answer[0], bytes(byte ^ answer[2:6][i % 4] for i, byte in enumerate(answer[6:]))), (0x8A, b"are you there"))
        with self.assertRaises(ConnectionError):
            link.receive(1)

    def test_a_length_that_cannot_be(self):
        link, _ = self.link(b"\x81\x7f" + b"\xff" * 8)
        with self.assertRaises(ConnectionError):
            link.receive(1)

    def test_something_else_on_the_port(self):
        server = websocket.socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def answer():
            link = server.accept()[0]
            link.recv(1000)
            link.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            link.close()
        threading.Thread(target=answer, daemon=True).start()
        with self.assertRaises(ConnectionError):
            websocket.WebSocket("127.0.0.1", server.getsockname()[1])


class SoundTests(unittest.TestCase):
    INPUTS = ("Sink Input #12\n\tCorked: no\n\t\tapplication.name = \"Shairport Sync\"\n"
              "Sink Input #13\n\tCorked: yes\n\t\tapplication.name = \"soloist\"\n")

    def setUp(self):
        self.calls, self.inputs, self.sinks = [], self.INPUTS, "50\talsa_output.usb-Topping\tPipeWire\n"
        for target, name, new in ((audio, "in_session", lambda *command: list(command)), (audio, "run", self.run_command),
                                  (audio.settings, "current", lambda: {"DAC_SINK_PATTERN": "alsa_output.usb-"})):
            patch = unittest.mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def run_command(self, args, timeout=10):
        self.calls.append(" ".join(args[1:]))
        return 0, {"list sink-inputs": self.inputs, "list short sinks": self.sinks}.get(self.calls[-1], ""), ""

    def test_streams(self):
        changes = []
        sound = audio.Sound(lambda: changes.append(1))
        self.assertIsNone(sound.plays())  # not known yet
        sound.look()
        sound.look()
        self.assertEqual((sound.plays(), sound.plays("shairport"), sound.plays("soloist"), len(changes)), (True, True, False, 1))
        sound.set_volume("shairport", 40)
        self.assertEqual(self.calls[-1], "set-sink-input-volume 12 40%")

    def test_a_box_in_another_language(self):
        """pactl translates what it says."""
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "pactl"
            script.write_text("#!/bin/sh\n[ \"$LC_ALL\" = C.UTF-8 ] || { echo 'Ziel-Eingabe #12'; exit; }\ncat <<'END'\n" + self.INPUTS + "END\n")
            script.chmod(0o755)
            sound = audio.Sound(lambda: None)
            with unittest.mock.patch.object(audio, "in_session", lambda *command: [str(script), *command[1:]]), \
                    unittest.mock.patch.object(audio, "run", system.run), unittest.mock.patch.dict(os.environ, {"LC_ALL": "de_DE.UTF-8"}):
                sound.look()
        self.assertTrue(sound.plays("shairport"))

    def test_the_dac_is_set_up_when_it_appears(self):
        events = ("Event 'change' on client #1", "Event 'new' on sink #50", "Event 'new' on sink-input #12")
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "pactl"
            script.write_text("#!/bin/sh\nsleep 0.5\n" + "".join(f'echo "{event}"\nsleep 0.4\n' for event in events))
            script.chmod(0o755)
            with unittest.mock.patch.object(audio, "in_session", lambda *command: [str(script)] if command[-1] == "subscribe" else list(command)), \
                    unittest.mock.patch("builtins.print"):
                audio.Sound().read_events()
        dac = ["list short sinks", "set-default-sink alsa_output.usb-Topping", "set-sink-volume alsa_output.usb-Topping 100%"]
        self.assertEqual(self.calls, [*dac, "list sink-inputs", *dac, "list sink-inputs"])

    def test_the_end_does_not_wait_for_a_program_below(self):
        with unittest.mock.patch.object(audio, "in_session", lambda *command: ["sh", "-c", "sleep 60 & wait"]), unittest.mock.patch("builtins.print"):
            sound = audio.Sound()
            sound.look = sound.set_up_dac = lambda: None
            thread = threading.Thread(target=sound.follow, daemon=True)
            thread.start()
            self.assertTrue(until(lambda: sound._reader))
            time.sleep(0.3)
            sound.close()
            thread.join(1)
            self.assertFalse(thread.is_alive())

    def test_a_box_without_the_dac(self):
        self.sinks = "50\talsa_output.hdmi\tPipeWire\n"
        audio.Sound().set_up_dac()
        self.assertEqual(self.calls, ["list short sinks"])


class ServiceTests(unittest.TestCase):
    def test_a_program_that_does_not_answer_ends_with_what_it_started(self):
        with tempfile.TemporaryDirectory() as folder:
            number = Path(folder) / "pid"
            with self.assertRaises(ApiError) as caught:
                system.run(["sh", "-c", f"sleep 60 & echo $! > {number}; wait"], timeout=0.5)
            self.assertEqual(caught.exception.status, 504)

            def gone():
                try:
                    os.kill(int(number.read_text()), 0)
                except ProcessLookupError:
                    return True
            self.assertTrue(until(gone))

    def test_whether_a_service_runs(self):
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(paths, "ROOT", Path(folder)):
            self.assertFalse(system.service_runs("spotify-dac-airplay"))
            events = Path(folder) / "sys/fs/cgroup/system.slice/spotify-dac-airplay.service/cgroup.events"
            events.parent.mkdir(parents=True)
            for text, runs in (("populated 1\nfrozen 0\n", True), ("populated 0\nfrozen 0\n", False)):
                events.write_text(text)
                self.assertEqual(system.service_runs("spotify-dac-airplay"), runs)

    def test_the_radio_service_and_its_remote_control_use_the_same_socket(self):
        unit = (ROOT / "files/systemd/spotify-dac-radio.service").read_text()
        self.assertIn(f"--input-ipc-server=/run/user/@UID@/{radio.SOCKET}", unit)
        # the sound system must not add the level that it remembers from Spotify
        self.assertIn('Environment="PIPEWIRE_PROPS={ state.restore-props = false }"', unit)
        self.assertIn(f'RADIO_STATE = "/{radio.STATE_FILE.relative_to(paths.ROOT)}"', (ROOT / "bin/nespi-power").read_text())


class PowerSwitchTests(unittest.TestCase):
    """bin/nespi-power, without its GPIO library."""

    def load(self):
        gpiod = types.ModuleType("gpiod")
        gpiod.line = types.ModuleType("gpiod.line")
        for name in ("Bias", "Direction", "Edge", "Value"):
            setattr(gpiod.line, name, None)
        program = types.ModuleType("nespi_power")
        with unittest.mock.patch.dict(sys.modules, {"gpiod": gpiod, "gpiod.line": gpiod.line}), \
                unittest.mock.patch.dict(os.environ, {"SOLOIST_WS_PORT": "9191"}):
            text = (ROOT / "bin/nespi-power").read_text()
            exec(compile(text, "nespi-power", "exec"), program.__dict__)
        return program

    def test_the_app_is_told_first_and_stopped_before_the_power_is_cut(self):
        program, calls = self.load(), []
        self.assertEqual(program.LEAVING_FILE, f"/{paths.LEAVING.relative_to(paths.ROOT)}")
        box = types.SimpleNamespace(led=unittest.mock.Mock(), outputs=unittest.mock.Mock(), update_on_poweroff=True,
                                    update_timeout=60, sync_seconds=3, enable_pin=4)
        program.log, program.sysrq = lambda text: None, lambda key: calls.append("sysrq " + key)
        program.stop_playback, program.wait_for_setup = lambda: calls.append("silence"), lambda seconds, lock, keep=False: calls.append(("keep " if keep else "wait ") + lock) or True
        program.time, program.Value = types.SimpleNamespace(sleep=lambda seconds: None, monotonic=lambda: 0), types.SimpleNamespace(INACTIVE=0)
        tell = "systemctl kill --signal=SIGUSR1 --kill-whom=main spotify-dac-web.service"
        waits = ["wait /run/spotify-dac-setup.lock", "wait /run/spotify-dac-update.lock"]
        rest = ["silence", *waits, "/usr/local/sbin/dac-update --trigger poweroff", "systemctl stop spotify-dac-web.service",
                "systemctl stop soloist.service", *(line.replace("wait", "keep") for line in waits), "sync", "sysrq s", "sysrq u", "sysrq b"]
        with tempfile.TemporaryDirectory() as folder:
            note, notes = Path(folder) / "leaving", {}
            program.LEAVING_FILE = str(note)

            def run_cmd(command, timeout=None):
                calls.append(" ".join(command))
                notes[calls[-1]] = note.read_text() if note.exists() else None
            program.run_cmd = run_cmd
            program.Controller.power_off(box)
            self.assertEqual(calls, [tell, *rest])
            self.assertEqual((notes[tell], notes["systemctl stop spotify-dac-web.service"]), ("switching-off\n", "off\n"))

            calls.clear()
            program.take_the_note_back()
            program.take_the_note_back()  # none is there now
            self.assertEqual((calls, notes[tell]), ([tell], None))

            calls.clear()
            program.LEAVING_FILE = folder  # it cannot be written: the box is switched off all the same
            program.Controller.power_off(box)
            self.assertEqual(calls, rest)

            calls.clear()  # updates at the start of the box: they may still run
            box.update_on_poweroff = False
            program.Controller.power_off(box)
            self.assertEqual(calls[:4], ["silence", *waits, "systemctl stop spotify-dac-web.service"])

    def test_the_pin_is_held_before_anything_else_happens(self):
        for safe in ("yes", "no"):
            program, calls = self.load(), []
            program.Bias = program.Direction = program.Edge = program.Value = unittest.mock.Mock()
            program.gpiod = unittest.mock.Mock()
            program.gpiod.request_lines = lambda chip, consumer, config: calls.append(consumer)
            program.Led, program.log = unittest.mock.Mock(), lambda text: None
            program.take_the_note_back = lambda: calls.append("note")
            program.Controller.run = lambda controller: None
            program.time = types.SimpleNamespace(sleep=unittest.mock.Mock(side_effect=KeyboardInterrupt))
            with unittest.mock.patch.dict(os.environ, {"SAFE_SHUTDOWN": safe}), contextlib.suppress(SystemExit):
                program.main()
            self.assertEqual(calls, ["nespi-buttons", "nespi-outputs", "note"] if safe == "yes" else ["nespi-hold", "note"])

    def test_the_station_is_forgotten_before_it_is_stopped(self):
        program = self.load()
        with tempfile.TemporaryDirectory() as folder:
            state, calls = Path(folder) / "radio.json", []
            state.write_text("{}")
            program.RADIO_STATE = str(state)
            program.run_cmd = lambda command, timeout=None: calls.append((" ".join(command), state.exists()))
            program.spotify_playing, program.airplay_active, program.log = lambda: True, lambda: False, lambda text: None
            program.stop_playback()
            program.spotify_playing = lambda: False
            program.stop_playback()  # nothing plays now
        self.assertEqual(calls, [("soloist ctl -w 127.0.0.1:9191 pause", True), ("systemctl stop spotify-dac-radio.service", False)])


class WorkTests(unittest.TestCase):
    def test_an_error_that_repeats_is_told_in_full_once(self):
        class Stop(BaseException):
            pass

        p, out, err = player.Player(), io.StringIO(), io.StringIO()
        steps = unittest.mock.Mock(side_effect=[RuntimeError("broken")] * 3 + [Stop])
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(Stop):
            p.work(steps, types.SimpleNamespace(wait=lambda s: None, clear=lambda: None))
        self.assertEqual((err.getvalue().count("Traceback"), out.getvalue().count("same error again")), (1, 2))


if __name__ == "__main__":
    unittest.main()
