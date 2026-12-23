"""Tests for Up next: the songs of the queue, and playing one of them, with a stand-in for `soloist ctl`."""
import json
import os
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
os.environ.setdefault("SPOTIFY_DAC_CONFIG", "/nonexistent/config-for-tests")

from api import spotify  # noqa: E402
from api.common import ApiError  # noqa: E402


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

    def run(self, args, timeout=10):
        command = args[len(spotify.SOLOIST_CTL):]
        self.calls.append(command[0])
        if command[0] == "next" and not self.stuck:
            self.waiting.append(self.delay)
        if command[0] == "play":
            self.status = "playing"
        if command[0] == "queue":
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
            return 0, json.dumps({"status": self.status, "item": item(self.now), "volume": 25.0,
                                  "position": {"position_ms": 5}}), ""
        return 0, "", ""


class QueueTests(unittest.TestCase):
    def use(self, soloist):
        for patch in (unittest.mock.patch.object(spotify, "run", soloist.run),
                      unittest.mock.patch.object(spotify, "SKIP_POLL", 0.001),
                      unittest.mock.patch.object(spotify, "SKIP_SECONDS", 0.2),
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

    def test_one_at_a_time(self):
        soloist = self.use(Soloist("abc"))
        with spotify._jump_lock:
            self.refused("u-b", 409)
        self.assertEqual(soloist.calls, [])


if __name__ == "__main__":
    unittest.main()
