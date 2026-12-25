"""The player: Spotify, the radio, AirPlay and the level together, with a Soloist and an mpv that speak the real protocols."""
import contextlib
import io
import json
import os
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

from dac import audio, paths, player, settings, stations, system, volume  # noqa: E402
from dac import sources  # noqa: E402
from dac.sources import airplay, radio, spotify, websocket  # noqa: E402
from dac.system import ApiError  # noqa: E402

ROCK = {"id": "rock", "url": "http://ok/rock", "fallback": ["http://ok/rock2"]}


class Sound:
    """PipeWire: the names of the streams that play."""
    def __init__(self, changed):
        self.names, self.changed, self.levels = set(), changed, []

    def plays(self, name=""):
        return any(name in other for other in self.names)

    def set_volume(self, name, percent):
        self.levels.append((name, percent))

    def follow(self):
        pass

    close = follow

    def stream(self, name, plays=True):
        (self.names.add if plays else self.names.discard)(name)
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
                (volume, "VOLUME_FILE", self.folder / "volume.json"), (volume, "START_FILE", self.folder / "level.env"),
                (volume, "BOOT_MARK", self.folder / "started"), (radio, "STATE_FILE", self.folder / "radio.json"),
                (radio, "session_folder", lambda: self.folder), (radio, "RECONNECT_WAIT", 0.05), (radio, "START_SECONDS", 1),
                (player, "PAUSE_SECONDS", 0.3), (player, "APPLY_SECONDS", 0.02), (player, "Sound", Sound),
                (volume, "START_SECONDS", 0.4), (spotify, "SKIP_POLL", 0.002), (spotify, "ANSWER_SECONDS", 1),
                (airplay, "systemctl", self.systemctl), (airplay, "service_runs", lambda name: self.airplay_on),
                (settings, "current", lambda: dict(settings.defaults("pi"), DEFAULT_VOLUME=str(self.default),
                                                   SOLOIST_WS_PORT=str(self.phone.port), **self.values)),
                *((module, "feature_on", lambda name: name in self.features) for module in (player, spotify))):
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

    def systemctl(self, action, unit, timeout=60):
        self.calls.append(f"{action} {unit}")
        self.airplay_on = action == "start"
        return True, ""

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
        self.assertEqual((self.airplay_on, self.phone.commands[-1]), (True, "pause"))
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
        self.airplay_on = True
        self.assertTrue(self.p.set_volume(40))
        self.is_soon(lambda: self.level() == 40 and self.mpv.volume == 40)
        self.assertEqual(self.p.sound.levels, [("shairport", 40)])
        self.stays(lambda: self.level() == 40, 0.1)

    def test_a_station_starts_at_the_level(self):
        self.p.set_volume(33)
        self.p.play_station(ROCK)
        self.assertEqual(set(self.mpv.levels), {33})  # never at another one, not even for a moment

    def test_the_phone_changes_the_radio_too(self):
        self.p.play_station(ROCK)
        self.phone.change(volume=61)
        self.is_soon(lambda: self.p.level.percent == 61 and self.mpv.volume == 61)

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
        self.assertEqual(volume.START_FILE.read_text(), "DEFAULT_VOLUME=63\n")

    def test_a_finger_does_not_wear_the_card_out(self):
        with unittest.mock.patch.object(volume.files, "write", wraps=volume.files.write) as write:
            for level in range(100):
                self.p.level.set(level)
            self.assertLessEqual(write.call_count, 2)  # one for each of the two files
            self.is_soon(lambda: self.p.level.save_soon() == 3600)
            self.assertEqual(volume.stored(), 99, self.out.getvalue())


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
        self.assertEqual((self.mpv.loaded, self.p.level.percent), ([], 45))
        self.mpv.end()
        self.is_soon(lambda: self.mpv.loaded == ["http://ok/rock"])


class AfterARestartWithoutMpvTests(PlayerCase):
    """Also the update from the version before: there the music ends with the web interface."""
    station = AfterARestartTests.station

    def test_the_station_starts_again(self):
        self.is_soon(lambda: self.mpv.playing == "http://ok/rock")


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
            with unittest.mock.patch.object(self.p, "_one_source", lambda: 1):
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

    def test_a_box_without_the_dac(self):
        self.sinks = "50\talsa_output.hdmi\tPipeWire\n"
        audio.Sound().set_up_dac()
        self.assertEqual(self.calls, ["list short sinks"])


class ServiceTests(unittest.TestCase):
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
        self.assertIn(f'EnvironmentFile=-/{volume.START_FILE.relative_to(paths.ROOT)}', (ROOT / "files/systemd/soloist.service").read_text())


class PowerSwitchTests(unittest.TestCase):
    """bin/nespi-power, without its GPIO library."""

    def test_the_station_is_forgotten_before_it_is_stopped(self):
        gpiod = types.ModuleType("gpiod")
        gpiod.line = types.ModuleType("gpiod.line")
        for name in ("Bias", "Direction", "Edge", "Value"):
            setattr(gpiod.line, name, None)
        program = types.ModuleType("nespi_power")
        with unittest.mock.patch.dict(sys.modules, {"gpiod": gpiod, "gpiod.line": gpiod.line}), \
                unittest.mock.patch.dict(os.environ, {"SOLOIST_WS_PORT": "9191"}):
            text = (ROOT / "bin/nespi-power").read_text()
            exec(compile(text, "nespi-power", "exec"), program.__dict__)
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
        with unittest.mock.patch.object(p, "step", steps), unittest.mock.patch.object(p, "_work", types.SimpleNamespace(wait=lambda s: None, clear=lambda: None)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(Stop):
            p.work()
        self.assertEqual((err.getvalue().count("Traceback"), out.getvalue().count("same error again")), (1, 2))


if __name__ == "__main__":
    unittest.main()
