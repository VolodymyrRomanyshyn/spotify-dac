"""Tests for Up next: the songs of the queue, and playing one of them, with a stand-in for `soloist ctl`."""
import json
import os
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SPOTIFY_DAC_CONFIG", "/nonexistent/config-for-tests")

from dac.api import airplay, radio, spotify  # noqa: E402
from dac.api.common import ApiError  # noqa: E402


def item(name):
    return {"uri": "spotify:track:" + name, "entity_type": "track", "decorations": {
        "identity": {"name": name},
        "visual_identity": {"cover": [{"size": "small", "url": "s"}, {"size": "large", "url": "l"}]},
        "creators": [{"entity": {"decorations": {"identity": {"name": who}}}} for who in ("Ann", "Bob")],
        "playback": {"duration_ms": 1000}}}


class Soloist:
    """`soloist ctl`: a skip shows in the queue only after `delay` more reads of it."""

    def __init__(self, songs, delay=0, status="playing"):
        self.now, self.songs, self.delay, self.status = "first", list(songs), delay, status
        self.waiting, self.calls, self.stuck, self.on_skip = [], [], False, None
        self.on_read, self.late, self.refuse_play = None, 0, False

    def run(self, args, timeout=10):
        command = args[len(spotify.SOLOIST_CTL):]
        self.calls.append(command[0])
        if command[0] == "next" and not self.stuck:
            self.waiting.append(self.delay)
        if command[0] == "play" and self.refuse_play:
            return 1, "", "no device"
        if command[0] == "play":
            self.status = "playing"
        if command[0] == "queue":
            if self.on_read:
                self.on_read(self)
            if self.waiting and self.waiting[0] == 0:
                self.waiting.pop(0)
                self.now = self.songs.pop(0)
                if self.on_skip:
                    self.on_skip(self)
            elif self.waiting:
                self.waiting[0] -= 1
            songs = self.songs[:int(command[1])]
            return 0, json.dumps({"upcoming": [{"uid": "u-" + s, "source": "context", "item": item(s)} for s in songs]}), ""
        if command[0] == "now":
            self.late -= 1
            return 0, json.dumps({"status": self.status, "item": item("before" if self.late >= 0 else self.now), "volume": 25.0,
                                  "position": {"position_ms": 5}}), ""
        return 0, "", ""


class QueueTests(unittest.TestCase):
    def use(self, soloist):
        for patch in (unittest.mock.patch.object(spotify, "run", soloist.run),
                      unittest.mock.patch.object(spotify, "SKIP_POLL", 0.001),
                      unittest.mock.patch.object(spotify, "SKIP_SECONDS", 0.2),
                      unittest.mock.patch.object(spotify, "ARRIVE_SECONDS", 0.1),
                      unittest.mock.patch("builtins.print")):
            patch.start()
            self.addCleanup(patch.stop)
        return soloist

    def jump(self, uid):
        return spotify.post_jump(unittest.mock.Mock(json=lambda: {"uid": uid}))

    def refused(self, uid, status):
        with self.assertRaises(ApiError) as caught:
            self.jump(uid)
        self.assertEqual(caught.exception.status, status)

    def test_songs_have_a_name_artists_and_uid(self):
        self.use(Soloist("ab"))
        songs = spotify.get_queue(None)[1]["songs"]
        self.assertEqual([(s["uid"], s["name"], s["artists"], s["cover"]) for s in songs],
                         [("u-a", "a", ["Ann", "Bob"], "l"), ("u-b", "b", ["Ann", "Bob"], "l")])

    def test_now_has_the_artists(self):
        self.use(Soloist("ab"))
        data = spotify.get_now(None)[1]
        self.assertEqual((data["name"], data["artists"], data["volume"], data["position_ms"], data["duration_ms"]),
                         ("first", ["Ann", "Bob"], 25, 5, 1000))

    def test_skips_exactly_to_the_song(self):
        for delay in (0, 3):  # a slow skip must not be sent twice
            soloist = self.use(Soloist("abcdefghijkl", delay))
            self.jump("u-d")
            self.assertEqual((soloist.now, soloist.calls.count("next")), ("d", 4))
            self.assertNotIn("play", soloist.calls)

    def test_the_last_song_of_the_queue(self):
        soloist = self.use(Soloist("ab"))
        self.jump("u-b")
        self.assertEqual((soloist.now, soloist.songs), ("b", []))

    def test_a_paused_player_starts(self):
        soloist = self.use(Soloist("ab", status="paused"))
        self.jump("u-a")
        self.assertEqual((soloist.now, soloist.status), ("a", "playing"))

    def test_a_short_playlist_on_repeat(self):
        soloist = self.use(Soloist("abc"))
        soloist.on_skip = lambda s: s.songs.append(s.now)  # the song that starts comes again at the end
        self.jump("u-b")
        self.assertEqual((soloist.now, soloist.calls.count("next")), ("b", 2))

    def test_a_player_that_is_still_loading_starts_too(self):
        soloist = self.use(Soloist("ab", status="buffering"))
        self.jump("u-a")
        self.assertEqual(soloist.status, "playing")

    def test_a_refused_start_is_reported(self):
        soloist = self.use(Soloist("ab", status="paused"))
        soloist.refuse_play = True
        self.refused("u-a", 502)

    def test_songs_added_at_the_end_are_not_taken_for_a_skip(self):
        soloist = self.use(Soloist("abcde", delay=3))
        soloist.on_read = lambda s: s.songs.append(f"auto{len(s.calls)}")
        self.jump("u-c")
        self.assertEqual((soloist.now, soloist.calls.count("next")), ("c", 3))

    def test_the_new_song_is_reported_a_moment_later(self):
        soloist = self.use(Soloist("abc"))
        soloist.late = 3
        self.jump("u-b")
        self.assertEqual(soloist.now, "b")

    def test_a_song_that_is_gone_skips_nothing(self):
        soloist = self.use(Soloist("ab"))
        self.refused("u-z", 409)
        self.refused("", 400)
        self.refused(None, 400)
        self.assertNotIn("next", soloist.calls)

    def test_a_queue_that_changes_on_the_way_stops_the_skipping(self):
        soloist = self.use(Soloist("abcd"))
        soloist.on_skip = lambda s: s.songs.clear() or s.songs.extend("xyz")
        self.refused("u-d", 409)
        self.assertEqual(soloist.calls.count("next"), 1)

    def test_a_player_that_does_not_move_ends_with_an_error_and_can_be_tried_again(self):
        soloist = self.use(Soloist("abc"))
        soloist.stuck = True
        self.refused("u-b", 502)
        self.assertEqual(soloist.calls.count("next"), 1)
        soloist.stuck = False
        self.jump("u-b")
        self.assertEqual(soloist.now, "b")

    def test_a_choice_made_meanwhile_wins(self):
        soloist = self.use(Soloist("abcdef"))
        def station(player):  # a station starts: the jump is told, and Spotify is paused
            if player.now == "b":
                spotify.end_jump()
                player.status = "paused"
        soloist.on_skip = station
        self.jump("u-e")
        self.assertEqual((soloist.now, soloist.status), ("b", "paused"))
        soloist.on_skip, soloist.status = None, "playing"
        self.jump("u-e")  # the next tap is not affected
        self.assertEqual(soloist.now, "e")

    def test_the_pause_button_ends_a_jump(self):
        self.use(Soloist("abc"))
        for action, ends in (("pause", True), ("next", True), ("prev", True), ("play", False)):
            spotify._jump_ended.clear()
            spotify.post_control(unittest.mock.Mock(json=lambda: {"action": action}))
            self.assertEqual(spotify._jump_ended.is_set(), ends, action)

    def test_a_station_and_airplay_end_a_jump_before_they_pause_spotify(self):
        ended = []
        def pause(args, timeout=10):
            ended.append(spotify._jump_ended.is_set())
            raise ApiError(500, "far enough")
        for module, handler, body in ((radio, radio.post_play, {"id": "x"}), (airplay, airplay.post_airplay, {"on": True})):
            spotify._jump_ended.clear()
            with unittest.mock.patch.object(radio, "_station", return_value={"url": "http://a"}), \
                    unittest.mock.patch.object(radio.shutil, "which", return_value="/usr/bin/mpv"), \
                    unittest.mock.patch.object(radio, "_soloist_user"), \
                    unittest.mock.patch.object(radio, "_stop_current"), \
                    unittest.mock.patch.object(radio, "stop_playback"), \
                    unittest.mock.patch.object(airplay, "read_config", return_value={"AIRPLAY_ENABLED": "yes"}), \
                    unittest.mock.patch.object(module, "run", pause), self.assertRaises(ApiError):
                handler(unittest.mock.Mock(json=lambda body=body: body))
        self.assertEqual(ended, [True, True])

    def test_a_pause_from_the_phone_is_kept(self):
        soloist = self.use(Soloist("abcd"))
        soloist.on_skip = lambda s: setattr(s, "status", "paused")
        self.jump("u-c")
        self.assertEqual((soloist.now, soloist.status), ("c", "paused"))

    def test_one_at_a_time(self):
        soloist = self.use(Soloist("abc"))
        with spotify._jump_lock:
            self.refused("u-b", 409)
        self.assertEqual(soloist.calls, [])


if __name__ == "__main__":
    unittest.main()
