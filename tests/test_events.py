"""GET /api/events: what an open page is told, and that nothing happens without one."""
import copy
import http.client
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")

import contract  # noqa: E402
from dac import server  # noqa: E402
from dac.api import auth, events, leaving  # noqa: E402
from fakes import until  # noqa: E402

SONG = {"name": "A", "uri": "a", "duration_ms": 200000, "status": "playing", "position_ms": 1000, "volume": 25}


def threads():
    return [thread for thread in threading.enumerate() if getattr(thread, "_target", None) and "Feed." in thread._target.__qualname__]


class Box:
    """The state of a box, and how often it was read."""

    def __init__(self):
        self.now, self.device, self.soloist, self.card = {"volume": 25, "spotify": dict(SONG)}, {"name": "Box"}, {"reachable": True}, {"rate": 0}
        self.reads, self.card_reads, self.checks, self.status, self.slow = 0, 0, 0, {"overall": "ok"}, 0
        self.feed = events.Feed({"now": self.read, "device": lambda: dict(self.device), "soloist": lambda: dict(self.soloist),
                                 "card": self.read_card}, self.check)

    def read_card(self):
        self.card_reads += 1
        return dict(self.card)

    def read(self):
        self.reads += 1
        return copy.deepcopy(self.now)

    def check(self):
        self.checks += 1
        time.sleep(self.slow)
        if self.status is None:
            raise ValueError("systemctl did not answer")
        return dict(self.status)

    def change(self, **values):
        self.now.update(values)
        self.feed.ring()


class Page:
    """An open page. messages: [(name, state)]"""

    def __init__(self, address, context=None, cookie=None, path="/api/events"):
        kind = http.client.HTTPSConnection if context else http.client.HTTPConnection
        self.connection = kind(*address, timeout=5, **({"context": context} if context else {}))
        self.connection.request("GET", path, headers={"Cookie": cookie} if cookie else {})
        self.socket = self.connection.sock
        self.answer = self.connection.getresponse()
        self.status, self.messages, self.ended = self.answer.status, [], False
        if self.status == 200:
            self.thread = threading.Thread(target=self._read, daemon=True)
            self.thread.start()
        else:
            self.error = json.loads(self.answer.read())
            self.connection.close()

    def _read(self):
        name = None
        try:
            for line in self.answer:
                key, _, value = line.decode("utf-8").rstrip("\n").partition(": ")
                if key == "event":
                    name = value
                elif key == "data":
                    self.messages.append((name, json.loads(value)))
        except (OSError, ValueError):
            pass
        self.ended = True

    def of(self, name):
        return [value for kind, value in self.messages if kind == name]

    def leave(self):
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        if self.status == 200:
            self.thread.join(5)
        self.answer.close()
        self.connection.close()


class SameTests(unittest.TestCase):
    """Whether the page knows it by itself."""

    def check(self, right, seconds, old=None, **new):
        before, after = {"volume": 1, "spotify": {**SONG, **(old or {})}}, {"volume": 1, "spotify": {**SONG, **(old or {}), **new}}
        self.assertIs(events.same(before, after, seconds), right)

    def test_the_song_moves_on(self):
        self.check(True, 10, position_ms=11000)
        self.check(True, 10, position_ms=11900)

    def test_a_jump_in_the_song(self):
        self.check(False, 10, position_ms=90000)
        self.check(False, 10, position_ms=1000)  # it hangs

    def test_a_paused_song_stands_still(self):
        self.check(True, 100, {"status": "paused"})
        self.check(False, 100, {"status": "paused"}, position_ms=101000)

    def test_the_end_of_the_song(self):
        self.check(True, 1000, position_ms=200000)

    def test_a_song_without_a_length(self):
        self.check(True, 10, {"duration_ms": None}, position_ms=11000)

    def test_everything_else_is_a_change(self):
        self.check(False, 0, status="paused")
        self.check(False, 0, name="B")
        self.assertFalse(events.same({"volume": 1, "spotify": SONG}, {"volume": 2, "spotify": SONG}, 0))
        self.assertFalse(events.same({"spotify": None}, {"spotify": SONG}, 0))
        self.assertFalse(events.same({"spotify": SONG}, {"spotify": None}, 0))
        self.assertTrue(events.same({"spotify": None}, {"spotify": None}, 0))


class StreamCase(unittest.TestCase):
    """The real server with the state of a small box."""
    tls = None

    def setUp(self):
        self.box = Box()
        self.pages = []
        for target, name, value in ((events, "feed", self.box.feed), (events, "JOIN_SECONDS", 0.1), (events, "SETTLE_SECONDS", 0.2)):
            patch = unittest.mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

        class Quiet(server.Handler):
            def log_message(self, *args):
                pass
        self.httpd = server.WebServer(("127.0.0.1", 0), Quiet, self.tls)
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.addCleanup(self.all_leave)

    def all_leave(self):
        self.box.feed.close()
        for page in self.pages:
            page.leave()

    def patch(self, target, name, value):
        patch = unittest.mock.patch.object(target, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def page(self, **options):
        page = Page(self.httpd.server_address, **options)
        self.pages.append(page)
        return page

    def soon(self, question, seconds=3):
        self.assertTrue(until(question, seconds))

    def listeners(self):
        return len(self.box.feed._listeners)


class NobodyListensTests(StreamCase):
    def test_nothing_is_read_and_nothing_waits(self):
        for level in range(50):
            self.box.change(volume=level)
        self.box.feed.ring_all()
        time.sleep(0.3)
        self.assertEqual((self.box.reads, self.box.checks, threads()), (0, 0, []))
        self.assertFalse(self.box.feed._bell.is_set())

    def test_nor_after_the_last_page_has_left(self):
        pages = [self.page(), self.page()]
        self.soon(lambda: all(page.of("status") for page in pages))
        pages[0].leave()
        self.soon(lambda: self.listeners() == 1)
        self.box.change(volume=30)  # the other one is still told
        self.soon(lambda: pages[1].of("now")[-1]["volume"] == 30)
        pages[1].leave()
        self.soon(lambda: self.listeners() == 0 and not threads())
        reads = self.box.reads
        for level in range(50):
            self.box.change(volume=level)
        time.sleep(0.3)
        self.assertEqual((self.box.reads, threads()), (reads, []))

    def test_the_next_page_gets_the_state_of_now(self):
        first = self.page()
        self.soon(lambda: first.of("now"))
        first.leave()
        self.soon(lambda: not threads())
        self.box.change(volume=77)
        second = self.page()
        self.soon(lambda: second.of("now"))
        self.assertEqual(second.of("now")[0]["volume"], 77)
        self.box.change(volume=78)
        self.soon(lambda: second.of("now")[-1]["volume"] == 78)


class ListeningTests(StreamCase):
    def test_everything_first_and_then_only_what_changes(self):
        page = self.page()
        self.assertEqual((page.answer.getheader("Content-Type"), page.answer.getheader("Cache-Control")),
                         ("text/event-stream; charset=utf-8", "no-store"))
        self.soon(lambda: page.of("status"))
        self.soon(lambda: page.of("card"))
        time.sleep(0.3)
        self.assertEqual((page.messages[0][0], page.of("device")), ("now", [{"name": "Box"}]))
        page.messages.clear()
        for _ in range(5):  # Soloist says something, and nothing is new
            self.box.feed.ring()
            time.sleep(0.05)
        time.sleep(0.4)
        self.assertEqual(page.messages, [])
        self.box.device["name"] = "Other"
        self.box.feed.ring()
        self.soon(lambda: page.messages)
        time.sleep(0.3)
        self.assertEqual(page.messages, [("device", {"name": "Other"})])

    def test_a_change_comes_at_once(self):
        page = self.page()
        self.soon(lambda: page.of("now"))
        time.sleep(0.3)
        start = time.monotonic()
        self.box.change(volume=60)
        self.soon(lambda: page.of("now")[-1]["volume"] == 60)
        self.assertLess(time.monotonic() - start, 0.3)

    def test_a_finger_on_a_slider_makes_few_messages_and_the_last_level_counts(self):
        page = self.page()
        self.soon(lambda: page.of("status"))
        time.sleep(0.3)
        page.messages.clear()
        for level in range(100):
            self.box.change(volume=level)
            time.sleep(0.005)
        self.soon(lambda: page.of("now") and page.of("now")[-1]["volume"] == 99)
        self.assertLessEqual(len(page.of("now")), 12)

    def test_the_state_is_read_once_for_all_pages(self):
        pages = [self.page() for _ in range(5)]
        self.soon(lambda: all(page.of("status") for page in pages))
        time.sleep(0.4)
        reads = self.box.reads
        self.box.change(volume=61)
        self.soon(lambda: all(page.of("now")[-1]["volume"] == 61 for page in pages))
        time.sleep(0.5)
        self.assertEqual((self.box.reads - reads, self.box.checks), (2, 1))  # at once, and when the sound card has settled

    def test_the_sound_card_is_read_only_after_a_change(self):
        page = self.page()
        self.soon(lambda: page.of("status"))
        time.sleep(0.5)
        reads = self.box.card_reads
        for _ in range(3):  # Soloist answers its regular question
            self.box.feed.ring()
            time.sleep(0.15)
        time.sleep(0.3)
        self.assertEqual(self.box.card_reads, reads)
        self.box.card["rate"] = 48000
        self.box.change(volume=67)
        self.soon(lambda: page.of("card")[-1] == {"rate": 48000}, 1)
        self.assertEqual(self.box.card_reads, reads + 1)

    def test_a_sound_card_that_follows_late(self):
        """Whoever has seen the change: the regular look, or the one for a page that opens."""
        self.patch(events, "SETTLE_SECONDS", 0.5)
        first = self.page()
        self.soon(lambda: first.of("card"))  # the music has started just before this page came
        self.box.card["rate"] = 44100
        self.soon(lambda: first.of("card")[-1] == {"rate": 44100}, 1.5)
        time.sleep(0.6)
        self.box.now["volume"] = 70  # nothing rings: the next page sees it first
        second = self.page()
        self.soon(lambda: second.of("card"))
        self.box.card["rate"] = 48000
        self.soon(lambda: first.of("card")[-1] == second.of("card")[-1] == {"rate": 48000}, 1.5)
        time.sleep(0.6)
        self.box.now["volume"] = 71
        self.box.feed._full = 0.0  # the regular look sees it
        self.box.feed._bell.set()
        self.soon(lambda: first.of("now")[-1]["volume"] == 71)
        self.box.card["rate"] = 96000
        self.soon(lambda: first.of("card")[-1] == {"rate": 96000}, 1.5)

    def test_soloist_comes_back_and_nobody_is_signed_in(self):
        self.box.now["spotify"], self.box.soloist = None, {"reachable": False}
        page = self.page()
        self.soon(lambda: page.of("soloist"))
        time.sleep(0.4)
        self.box.soloist = {"reachable": True}
        self.box.feed.ring()
        self.soon(lambda: page.of("soloist")[-1] == {"reachable": True}, 0.5)

    def test_a_status_is_never_followed_by_an_older_part(self):
        self.box.status = {"overall": "error"}
        self.patch(events, "BAD_STATUS_SECONDS", 0.2)
        page = self.page()
        self.soon(lambda: page.of("status"))
        self.box.card["rate"], self.box.soloist = 48000, {"reachable": False}  # nothing rings, but the status sees it
        page.messages.clear()
        self.soon(lambda: page.of("status") and page.of("card"))
        at = [name for name, _ in page.messages].index("status")
        self.assertEqual(page.messages[at + 1:at + 3], [("soloist", {"reachable": False}), ("card", {"rate": 48000})])

    def test_the_regular_look_comes_also_when_it_rings_all_the_time(self):
        self.patch(events, "LOOK_SECONDS", 0.3)
        page = self.page()
        self.soon(lambda: page.of("card"))
        self.box.card["rate"] = 48000
        for _ in range(50):
            self.box.feed.ring()
            time.sleep(0.02)
        self.assertEqual(page.of("card")[-1], {"rate": 48000})

    def test_what_nobody_tells_is_seen_too(self):
        self.patch(events, "LOOK_SECONDS", 0.2)
        page = self.page()
        self.soon(lambda: page.of("now"))
        self.box.now["volume"] = 62
        self.soon(lambda: page.of("now")[-1]["volume"] == 62)

    def test_the_status_comes_again_after_a_while(self):
        self.patch(events, "LOOK_SECONDS", 0.05)
        self.patch(events, "STATUS_SECONDS", 0.3)
        page = self.page()
        self.soon(lambda: len(page.of("status")) >= 3)
        self.assertLess(self.box.checks, 10)

    def test_a_status_that_is_not_good_is_read_again_soon(self):
        self.patch(events, "BAD_STATUS_SECONDS", 0.2)
        for bad in (None, {"overall": "error"}):
            with self.subTest(bad), unittest.mock.patch("builtins.print"):
                self.box.status, checks = bad, self.box.checks
                self.box.feed.ring_all(status=True)
                self.box.feed._status_due = 0.0
                page = self.page()
                self.soon(lambda: self.box.checks > checks)
                self.box.status = {"overall": "ok"}
                self.soon(lambda: page.of("status") and page.of("status")[-1] == {"overall": "ok"}, 1)
                time.sleep(0.2)
                checks = self.box.checks
                time.sleep(0.5)
                self.assertEqual(self.box.checks, checks)
                page.leave()

    def test_a_slow_status_is_read_once_and_nothing_spins(self):
        self.box.slow = 1.5
        first, second = self.page(), self.page()
        self.soon(lambda: self.box.checks == 1)
        time.sleep(0.6)
        third, reads = self.page(), self.box.reads
        time.sleep(0.6)
        self.assertLessEqual(self.box.reads - reads, 3)
        self.soon(lambda: all(page.of("status") for page in (first, second, third)))
        time.sleep(0.3)
        self.assertEqual(self.box.checks, 1)

    def test_an_error_beside_the_status_does_not_end_it(self):
        self.patch(events, "BAD_STATUS_SECONDS", 0.2)
        self.box.status = {"overall": "error"}
        page = self.page()
        self.soon(lambda: page.of("status"))
        feed, look, failed = self.box.feed, self.box.feed._look, []

        def look_that_fails_once(*names):
            if not failed and threading.current_thread() is not feed._thread:
                failed.append(True)
                raise KeyError("x")
            look(*names)
        with unittest.mock.patch.object(feed, "_look", look_that_fails_once), unittest.mock.patch.object(threading, "excepthook"):
            checks = self.box.checks
            self.soon(lambda: failed and self.box.checks > checks + 2)
        self.assertEqual(page.of("status")[-1], {"overall": "error"})

    def test_a_saved_setting_brings_a_new_status(self):
        page = self.page()
        self.soon(lambda: page.of("status"))
        self.box.status = {"overall": "error"}
        connection = http.client.HTTPConnection(*self.httpd.server_address, timeout=5)
        self.addCleanup(connection.close)
        connection.request("POST", "/api/config", b"{}")  # refused, but it might have done a part
        self.assertEqual(connection.getresponse().status, 400)
        self.soon(lambda: page.of("status")[-1] == {"overall": "error"}, 1)

    def test_a_page_that_comes_back_soon_does_not_run_the_status_again(self):
        for _ in range(3):
            page = self.page()
            self.soon(lambda: page.of("status"))
            page.leave()
            self.soon(lambda: not threads())
        self.assertEqual(self.box.checks, 1)

    def test_a_part_that_cannot_be_read_does_not_end_it(self):
        def broken():
            raise ValueError("broken")
        self.box.feed._parts["card"] = broken
        with unittest.mock.patch("builtins.print") as printed:
            page = self.page()
            self.soon(lambda: page.of("now"))
            self.box.change(volume=63)
            self.soon(lambda: page.of("now")[-1]["volume"] == 63)
            time.sleep(0.4)
        self.assertEqual(sum("cannot read card" in str(call) for call in printed.call_args_list), 1)

    def test_a_change_in_the_app_is_told_to_the_others(self):
        page = self.page()
        self.soon(lambda: page.of("now"))
        self.box.now["volume"] = 64  # nothing rings but the request itself
        connection = http.client.HTTPConnection(*self.httpd.server_address, timeout=5)
        self.addCleanup(connection.close)
        connection.request("POST", "/api/login", b"{}")
        self.assertEqual(connection.getresponse().status, 200)
        self.soon(lambda: page.of("now")[-1]["volume"] == 64, 1)


class LeavingTests(StreamCase):
    def test_a_page_that_closes_is_gone_at_once(self):
        page = self.page()
        self.soon(lambda: page.of("now"))
        page.leave()
        self.soon(lambda: self.listeners() == 0, 0.5)

    def test_without_a_free_thread_no_place_is_lost(self):
        def refuse(thread):
            raise RuntimeError("can't start new thread")
        with unittest.mock.patch.object(events.threading.Thread, "start", refuse), self.assertRaises(RuntimeError):
            with self.box.feed.listener():
                pass
        self.assertEqual((self.listeners(), self.box.feed._thread), (0, None))
        page = self.page()
        self.soon(lambda: page.of("now"))
        self.box.change(volume=68)
        self.soon(lambda: page.of("now")[-1]["volume"] == 68)

    def test_an_unexpected_error_does_not_end_the_changes(self):
        page = self.page()
        self.soon(lambda: page.of("status"))
        time.sleep(0.4)
        with unittest.mock.patch.object(events, "same", side_effect=KeyError("x")), unittest.mock.patch.object(events.traceback, "print_exc") as told:
            self.box.change(volume=69)
            self.soon(lambda: told.called)
        self.box.feed.ring()
        self.soon(lambda: page.of("now")[-1]["volume"] == 69, 4)

    def test_a_page_that_reads_nothing_is_dropped(self):
        served = threading.active_count()
        self.patch(events, "WRITE_SECONDS", 0.3)
        self.box.now["text"] = "x" * 1000000
        with socket.create_connection(self.httpd.server_address, timeout=5) as link:
            link.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            link.sendall(b"GET /api/events HTTP/1.1\r\nHost: localhost\r\n\r\n")
            self.soon(lambda: self.listeners() == 1)
            for number in range(10):
                self.box.change(text=str(number) * 1000000)
                time.sleep(0.11)
            self.soon(lambda: self.listeners() == 0)
            self.soon(lambda: threading.active_count() <= served, 2)  # its thread is free too

    def test_there_is_room_for_a_few_only_and_a_place_is_free_again(self):
        self.patch(events, "MOST_LISTENERS", 2)
        pages = [self.page(), self.page()]
        self.soon(lambda: self.listeners() == 2)
        third = self.page()
        self.assertEqual((third.status, third.error["ok"]), (503, False))
        pages[0].leave()
        self.soon(lambda: self.listeners() == 1)
        self.assertEqual(self.page().status, 200)

    def test_the_box_says_that_it_is_there(self):
        self.patch(events, "PING_SECONDS", 0.1)
        page = self.page()
        self.soon(lambda: len(page.of("ping")) >= 3)

    def test_the_end_of_the_server(self):
        page = self.page()
        self.soon(lambda: page.of("now"))
        start = time.monotonic()
        self.box.feed.close()
        self.soon(lambda: page.ended and self.listeners() == 0 and not threads())
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual(self.page().status, 503)

    def test_the_last_message_says_why(self):
        page = self.page()
        self.soon(lambda: page.of("now"))
        self.box.feed.close(lambda: "restart")
        self.assertEqual(self.listeners(), 0)
        self.soon(lambda: page.ended)  # the page here reads in a thread of its own
        self.assertEqual(page.of("leaving"), ["restart"])
        self.assertEqual(self.page().status, 503)
        link = http.client.HTTPConnection(*self.httpd.server_address, timeout=5)
        self.addCleanup(link.close)
        link.request("GET", "/api/now")  # it must not look as if the box was back
        self.assertEqual(link.getresponse().status, 503)

    def test_nobody_asks_why_without_a_page(self):
        self.box.feed.close(lambda: self.fail("asked"))

    def test_the_end_does_not_wait_for_a_page_that_reads_nothing(self):
        self.box.now["text"] = "x" * 5000000
        with socket.create_connection(self.httpd.server_address, timeout=5) as link:
            link.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            link.sendall(b"GET /api/events HTTP/1.1\r\nHost: localhost\r\n\r\n")
            self.soon(lambda: self.listeners() == 1)
            time.sleep(0.3)
            start = time.monotonic()
            self.box.feed.close(lambda: "off")
            self.assertLess(time.monotonic() - start, 1.5)

    def test_the_box_goes_but_is_still_there(self):
        page = self.page()
        self.soon(lambda: page.of("now"))
        for _ in range(2):
            self.box.feed.tell("leaving", "off")
        self.box.change(volume=12)
        self.soon(lambda: page.of("now")[-1]["volume"] == 12)
        late = self.page()
        self.soon(lambda: late.of("now"))
        self.assertEqual((page.of("leaving"), late.of("leaving"), late.messages[0][0]), (["off"], ["off"], "leaving"))
        self.box.feed.tell("leaving", None)
        self.soon(lambda: page.of("leaving") == ["off", None])

    def test_no_word_about_it_on_a_normal_day(self):
        self.box.feed.tell("leaving", None)
        page = self.page()
        self.soon(lambda: page.of("now"))
        self.assertEqual(page.of("leaving"), [])

    def test_no_file_stays_open(self):
        folder = "/proc/self/fd" if os.path.exists("/proc/self/fd") else "/dev/fd"

        def visit():
            page = self.page()
            self.soon(lambda: page.of("now"))
            page.leave()
            self.soon(lambda: self.listeners() == 0)
        visit()
        time.sleep(0.2)
        before = len(os.listdir(folder))
        for _ in range(5):
            visit()
        self.soon(lambda: len(os.listdir(folder)) <= before + 1)


class PasswordTests(StreamCase):
    def setUp(self):
        super().setUp()
        self.use_password, self.password = True, "x"
        self.patch(auth, "settings", lambda: {"use_password": self.use_password, "password": self.password})
        self.token = auth._new_session(self.password)
        self.cookie = f"{auth.COOKIE}={self.token}"

    def test_only_after_the_sign_in(self):
        self.assertEqual(self.page().status, 401)
        self.assertEqual((self.box.reads, threads()), (0, []))
        page = self.page(cookie=self.cookie)
        self.soon(lambda: page.of("now"))

    def test_it_ends_with_the_sign_out(self):
        page = self.page(cookie=self.cookie)
        self.soon(lambda: page.of("now"))
        connection = http.client.HTTPConnection(*self.httpd.server_address, timeout=5)
        self.addCleanup(connection.close)
        connection.request("POST", "/api/logout", b"{}", {"Cookie": self.cookie})
        self.assertEqual(connection.getresponse().status, 200)
        self.soon(lambda: page.ended, 1)
        count = len(page.messages)
        self.box.change(volume=65)
        time.sleep(0.2)
        self.assertEqual(len(page.messages), count)

    def test_it_ends_when_the_time_is_over(self):
        self.patch(events, "PING_SECONDS", 0.1)
        page = self.page(cookie=self.cookie)
        self.soon(lambda: page.of("ping"))
        auth._sessions[self.token] = time.monotonic() - 1, "x"
        self.soon(lambda: page.ended, 1)

    def test_a_new_password_ends_every_session_of_the_old_one(self):
        self.patch(events, "PING_SECONDS", 0.1)
        page = self.page(cookie=self.cookie)
        self.soon(lambda: page.of("ping"))
        self.password = "y"
        self.soon(lambda: page.ended, 1)
        self.assertEqual(self.page(cookie=self.cookie).status, 401)

    def test_it_ends_when_a_password_is_set(self):
        self.patch(events, "PING_SECONDS", 0.1)
        self.use_password = False
        page = self.page()
        self.soon(lambda: page.of("ping"))
        self.use_password = True
        self.soon(lambda: page.ended, 1)


@unittest.skipUnless(shutil.which("openssl"), "needs openssl for a test certificate")
class SecureTests(StreamCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cert, key = folder.name + "/cert.pem", folder.name + "/key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=test",
                        "-keyout", key, "-out", cert], check=True, capture_output=True)
        cls.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.tls.load_cert_chain(cert, key)
        cls.client = ssl.create_default_context(cafile=cert)
        cls.client.check_hostname = False

    def test_over_https_too(self):
        page = self.page(context=self.client)
        self.soon(lambda: page.of("status"))
        self.box.change(volume=66)
        self.soon(lambda: page.of("now")[-1]["volume"] == 66)
        page.leave()
        self.soon(lambda: self.listeners() == 0, 0.5)


class WhyTests(unittest.TestCase):
    def why(self, jobs, note=None, error=None):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "leaving"
            if note is not None:
                path.write_text(note)
            run = unittest.mock.Mock(side_effect=error, return_value=types.SimpleNamespace(stdout=jobs))
            with unittest.mock.patch.object(leaving.subprocess, "run", run), unittest.mock.patch.object(leaving.paths, "LEAVING", path):
                return leaving.why()

    def test_what_systemd_is_doing(self):
        self.assertEqual(self.why("812 reboot.target start waiting\n790 spotify-dac-web.service stop running\n"), "restart")
        self.assertEqual(self.why("790 spotify-dac-web.service stop running\n812 poweroff.target start waiting\n"), "off")
        self.assertEqual(self.why("790 spotify-dac-web.service restart running\n"), "app")
        self.assertEqual(self.why("", error=subprocess.TimeoutExpired("systemctl", 3)), "app")

    def test_the_switch_of_the_case(self):
        self.assertEqual(self.why("790 spotify-dac-web.service stop running\n", "off\n"), "off")
        self.assertEqual(self.why("790 spotify-dac-web.service restart running\n", "switching-off\n"), "switching-off")
        self.assertEqual(self.why("812 reboot.target start waiting\n", "off\n"), "restart")
        self.assertEqual(self.why("", "?"), "app")


class WholeBoxTests(unittest.TestCase):
    """The real player behind it, on the fake box."""

    def setUp(self):
        self.addCleanup(self.stop)
        self.start()

    def start(self, note=None):
        self.folder = Path(tempfile.mkdtemp(prefix="fakebox-", dir="/tmp"))
        if note:
            (self.folder / "run").mkdir()
            (self.folder / "run/spotify-dac-leaving").write_text(note)
        self.server = subprocess.Popen([sys.executable, str(HERE / "fakebox/launch.py"), str(self.folder)],
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        self.port = int(self.server.stdout.readline())
        self.page = Page(("127.0.0.1", self.port))
        self.addCleanup(self.page.leave)

    def stop(self):
        for number in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self.server.pid, number)
                self.server.wait(timeout=5)
            except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
                pass
        self.server.stdout.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def soon(self, question, seconds=5):
        self.assertTrue(until(question, seconds), self.page.messages[-3:])

    def post(self, path, body):
        status, answer, _ = contract.ask(f"http://127.0.0.1:{self.port}", "POST", path, body)
        self.assertEqual(status, 200, answer)

    def test_a_page_gets_what_the_routes_answer_and_every_change(self):
        self.soon(lambda: self.page.of("status") and self.page.of("card") and self.page.of("soloist"))
        for name, path in (("now", "/api/now"), ("device", "/api/device"), ("status", "/api/status")):
            self.assertEqual(contract.differences(self.page.of(name)[0], contract.GET[path]), [])
        self.assertEqual(contract.differences(self.page.of("card")[0], contract.CARD), [])
        self.assertEqual(contract.differences(self.page.of("soloist")[0], contract.SOLOIST_API), [])
        self.post("/api/volume", {"percent": 33})
        self.soon(lambda: self.page.of("now")[-1]["volume"] == 33, 1)
        self.post("/api/radio/play", {"id": "rock"})
        self.soon(lambda: self.page.of("now")[-1]["radio"]["playing"] == "rock", 1)
        self.soon(lambda: self.page.of("now")[-1]["spotify"]["status"] == "paused", 1)
        self.post("/api/config", {"DEVICE_NAME": "New name"})
        self.soon(lambda: self.page.of("device")[-1]["name"] == "New name", 1)

    def test_the_server_does_not_wait_for_open_pages(self):
        self.soon(lambda: self.page.of("now"))
        start = time.monotonic()
        self.server.send_signal(signal.SIGTERM)
        self.server.wait(timeout=5)
        self.assertLess(time.monotonic() - start, 3)
        self.soon(lambda: self.page.ended, 1)
        self.assertEqual(self.page.of("leaving"), ["app"])

    def test_the_whole_box_restarts(self):
        self.soon(lambda: self.page.of("now"))
        (self.folder / "jobs").write_text("812 reboot.target start waiting\n")
        self.server.send_signal(signal.SIGTERM)
        self.soon(lambda: self.page.ended)
        self.assertEqual(self.page.of("leaving"), ["restart"])

    def test_the_switch_of_the_case(self):
        self.soon(lambda: self.page.of("now"))
        self.server.send_signal(signal.SIGUSR1)  # without its note it means nothing
        time.sleep(0.3)
        self.assertEqual(self.page.of("leaving"), [])
        note = self.folder / "run/spotify-dac-leaving"
        note.write_text("switching-off\n")
        self.server.send_signal(signal.SIGUSR1)
        self.soon(lambda: self.page.of("leaving") == ["switching-off"], 1)
        self.post("/api/volume", {"percent": 31})  # it still works
        note.unlink()
        self.server.send_signal(signal.SIGUSR1)
        self.soon(lambda: self.page.of("leaving") == ["switching-off", None], 1)
        note.write_text("off\n")
        self.server.send_signal(signal.SIGTERM)
        self.soon(lambda: self.page.ended)
        self.assertEqual(self.page.of("leaving"), ["switching-off", None, "off"])

    def test_a_server_that_starts_while_the_box_is_switched_off(self):
        self.stop()
        self.start(note="switching-off\n")
        self.soon(lambda: self.page.of("leaving") == ["switching-off"])


if __name__ == "__main__":
    unittest.main()
