"""GET /api/events: the box tells an open page every change, so that the page need not ask (Server-Sent Events).

The first message has the whole state. After it come only the parts that have really changed:

    now       the answer of /api/now       status   the answer of /api/status, every 5 minutes
    device    the answer of /api/device    card     its part about the sound card
    soloist   its part about Soloist's connection
    leaving   the box is about to be gone, and why: see leaving.py. The last message, except when the case switches it off
    ping      nothing new for 15 seconds: the page knows by it that the box is still there

The id of a message is the time of the box in milliseconds when this was read: a page sees by it that a message comes late.

Without an open page nothing of this happens: no state is read, nothing is sent, and the two threads that do it do not exist. The
first page starts them, and the last one that leaves ends them.
"""
import contextlib
import json
import select
import socket
import ssl
import threading
import time
import traceback

from ..player import player
from . import config, status
from .common import ApiError

MOST_LISTENERS = 8      # each one has a thread
JOIN_SECONDS = 0.2      # fast changes (a finger on a slider) come together
SETTLE_SECONDS = 3      # after a change, one more look: the sound card follows its source a moment later
LOOK_SECONDS = 60       # what nobody tells: a service that was stopped by hand, settings that were changed in a terminal
STATUS_SECONDS = 300    # the status runs several programs, which costs more than all the rest
NEW_STATUS_SECONDS = 60 # for a page that opens
BAD_STATUS_SECONDS = 60 # while something is wrong, or the status could not be read
PING_SECONDS = 15
WRITE_SECONDS = 20      # for a page that does not read what it gets
GOODBYE_SECONDS = 1     # for the last message; a page that does not take it is left
LOST_SECONDS = 30       # until a phone that is gone without a word counts as gone
JUMP_MS = 1500          # the page moves the position of the song by itself; it is told only when that is wrong

ORDER = ("leaving", "now", "device", "status", "soloist", "card")
QUICK = ("now", "device", "soloist")  # read whenever something may have changed. The sound card takes as long as these, and follows them


def same(old, new, seconds):
    """Whether a page that got "old" so many seconds ago shows "new" by itself."""
    before, after = (value.get("spotify") if isinstance(value, dict) else None for value in (old, new))
    if not before or not after:
        return old == new
    if {**new, "spotify": {**after, "position_ms": 0}} != {**old, "spotify": {**before, "position_ms": 0}}:
        return False
    expected = (before["position_ms"] or 0) + (seconds * 1000 if before["status"] == "playing" else 0)
    return abs(min(expected, before["duration_ms"] or expected) - (after["position_ms"] or 0)) < JUMP_MS


class Listener:
    """One open page."""

    def __init__(self, feed):
        self._feed, self._seen = feed, {}
        self._bell, self._ringer = socket.socketpair()
        self._bell.setblocking(False)
        self._ringer.setblocking(False)

    def ring(self):
        with contextlib.suppress(OSError):  # full: it will look anyway
            self._ringer.send(b".")

    def close(self):
        self._bell.close()
        self._ringer.close()

    def serve(self, connection, send, allowed):
        """Until the page leaves, may not listen any more, or the server ends. OSError: the connection is broken."""
        connection.settimeout(WRITE_SECONDS)
        if hasattr(socket, "TCP_USER_TIMEOUT"):
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, LOST_SECONDS * 1000)
        ping = 0.0
        while not self._feed.closed and allowed():
            news = self._feed.news(self._seen)
            if not news and time.monotonic() >= ping:
                news = [("ping", None, time.monotonic())]
            if news:
                send(as_text(news))
                ping = time.monotonic() + PING_SECONDS
            ready = select.select([connection, self._bell], [], [], max(0, ping - time.monotonic()))[0]
            if connection in ready and has_left(connection):
                return
            if self._bell in ready:
                self._bell.recv(4096)
        goodbye = [part for part in self._feed.news(self._seen) if part[0] == "leaving"]
        if goodbye and allowed():
            send(as_text(goodbye))


def as_text(news):
    return "".join(f"id: {int(at * 1000)}\nevent: {name}\ndata: {json.dumps(value)}\n\n" for name, value, at in news).encode("utf-8")


def has_left(connection):
    """A page has nothing to say here after its request: what can be read is its end, or a message of TLS."""
    connection.settimeout(0)
    try:
        connection.recv(1)
        return True
    except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
        return False
    except OSError:
        return True
    finally:
        connection.settimeout(WRITE_SECONDS)


class Feed:
    """Reads the state once for all listeners."""

    def __init__(self, parts, read_status):
        """parts: {name: a function that returns its state}. read_status(): takes much longer than these."""
        self._parts, self._read_status = parts, read_status
        self._lock = threading.Lock()      # around the fields, never around reading
        self._looking = threading.Lock()   # one look at a time
        self._bell = threading.Event()
        self._listeners = set()
        self._thread = None
        self._values, self._told = {}, {}  # the state now, and what was told last; both with their time
        self._numbers, self._count = {}, 0 # each change of a part gets the next number
        self._full = 0.0                   # when everything is read again
        self._status_at, self._status_due, self._checking = None, 0.0, False
        self._errors = {}
        self.closed = False

    # ---------- what happens on the box ----------

    def ring(self):
        """Something has changed, or may have. It only leaves a mark, and without a listener not even that."""
        if self._listeners:
            self._bell.set()

    def ring_all(self, status=False):
        """The app has changed something: also whether a page may still listen (it signed out). status: services were started or stopped."""
        if status:
            with self._lock:
                self._status_due = min(self._status_due, time.monotonic() + SETTLE_SECONDS)
        self.ring()
        self._ring_listeners()

    def _ring_listeners(self):
        with self._lock:
            for listener in self._listeners:
                listener.ring()

    def tell(self, name, value):
        """Something that is not read, but known. A page that opens later gets it too."""
        with self._lock:
            if name in self._values and self._values[name][0] == value:
                return
            self._values[name] = (value, time.monotonic())
            self._number(name)
        self._ring_listeners()

    def close(self, why=None):
        """The end of the web interface: every page is let go. why(): what they are told; asked only when there is a page."""
        if why and self._listeners:
            self.tell("leaving", why())
        self.closed = True
        self._bell.set()
        self._ring_listeners()
        end = time.monotonic() + GOODBYE_SECONDS
        while why and self._listeners and time.monotonic() < end:  # their threads end with the process
            time.sleep(0.02)

    # ---------- the pages ----------

    @contextlib.contextmanager
    def listener(self):
        listener = Listener(self)
        try:
            with self._lock:
                if self.closed or len(self._listeners) >= MOST_LISTENERS:
                    raise ApiError(503, "too many open pages listen already")
                self._listeners.add(listener)
                if self._thread is None:
                    self._bell.clear()
                    self._full = time.monotonic() + LOOK_SECONDS
                    thread = threading.Thread(target=self._follow, daemon=True)
                    thread.start()
                    self._thread = thread
            self._look()
            with self._lock:
                self._full = min(self._full, time.monotonic() + SETTLE_SECONDS)  # the music may have started just before
                if not self._checking and (self._status_at is None or time.monotonic() - self._status_at >= NEW_STATUS_SECONDS):
                    self._status_due = 0.0
            self._bell.set()
            yield listener
        finally:
            with self._lock:
                self._listeners.discard(listener)
                listener.close()
                if not self._listeners:
                    self._bell.set()  # ends _follow()

    def news(self, seen):
        """[(name, state, when it was read)] of the parts that this listener has not seen. seen: {name: number}, brought up to date."""
        with self._lock:
            if self._status_at is None or time.monotonic() - self._status_at > 2 * STATUS_SECONDS:
                self._numbers.pop("status", None)  # from an earlier visit; a new one is on its way
            fresh = [name for name in ORDER if name in self._numbers and seen.get(name) != self._numbers[name]]
            if "status" in fresh:  # it has these two as well, but may be older
                fresh = [name for name in ORDER if name in self._numbers and (name in fresh or name in ("soloist", "card"))]
            seen.update((name, self._numbers[name]) for name in fresh)
            return [(name, *self._values[name]) for name in fresh]

    # ---------- reading ----------

    def _follow(self):
        """While somebody listens."""
        while True:
            due = self._full if self._checking else min(self._full, self._status_due)  # the end of a check rings
            self._bell.wait(max(0, due - time.monotonic()))
            self._bell.clear()
            with self._lock:
                if self.closed or not self._listeners:
                    self._thread = None
                    return
                full = time.monotonic() >= self._full
                if full:
                    self._full = time.monotonic() + LOOK_SECONDS
            try:
                self._look(ORDER if full else QUICK)
                self._check_status()
            except Exception:  # it must go on: the pages wait for it
                traceback.print_exc()
                time.sleep(2)
            time.sleep(JOIN_SECONDS)

    def _look(self, names=ORDER):
        """Reads these parts, and tells what has changed."""
        with self._looking:
            changed = set()
            for name, read in self._parts.items():
                found = self._try(name, read) if name in names else None
                if found is None:
                    continue
                with self._lock:
                    at, told = time.monotonic(), self._told.get(name)
                    self._values[name] = (found, at)
                    if told is None or not same(told[0], found, at - told[1]):
                        self._told[name] = (found, at)
                        self._number(name)
                        changed.add(name)
            if "now" in changed:
                with self._lock:
                    self._full = min(self._full, time.monotonic() + SETTLE_SECONDS)
        if changed:
            self._ring_listeners()

    def _number(self, name):
        self._count += 1
        self._numbers[name] = self._count

    def _try(self, name, read):
        """The state, or None. An error must not end the stream; the same one is printed once."""
        try:
            found, error = read(), None
        except Exception as err:
            found, error = None, f"{type(err).__name__}: {err}"
        if error and error != self._errors.get(name):
            print(f"events: cannot read {name}: {error}", flush=True)
        self._errors[name] = error
        return found

    def _check_status(self):
        """Reads the status when it is time, in a thread of its own: a program that does not answer must not hold up the rest."""
        with self._lock:
            if self._checking or time.monotonic() < self._status_due:
                return
            threading.Thread(target=self._new_status, daemon=True).start()
            self._checking, self._status_due = True, time.monotonic() + STATUS_SECONDS

    def _new_status(self):
        found = None
        try:
            found = self._try("status", self._read_status)
            self._look()  # what is sent together with it is not older than it
        finally:
            with self._lock:
                now, self._checking = time.monotonic(), False
                if found is not None:
                    self._status_at, self._values["status"] = now, (found, now)
                    self._number("status")
                if found is None or found.get("overall") != "ok":  # soon again: a problem that is solved must not stay on the page
                    self._status_due = min(self._status_due, now + BAD_STATUS_SECONDS)
            self._bell.set()
        self._ring_listeners()


feed = Feed({"now": player.now, "device": lambda: config.get_device(None)[1], "soloist": status.soloist_api, "card": status.card},
            lambda: status.get_status(None)[1])
player.changed = feed.ring
