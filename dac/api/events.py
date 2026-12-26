"""GET /api/events: the box tells an open page every change, so that the page need not ask (Server-Sent Events).

The first message has the whole state. After it come only the parts that have really changed:

    now      the answer of /api/now       box      the sound card and Soloist's connection, as in /api/status
    device   the answer of /api/device    status   the answer of /api/status, every 5 minutes
    ping     nothing new for 15 seconds: the page knows by it that the box is still there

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

from ..player import player
from . import config, status
from .common import ApiError

MOST_LISTENERS = 8      # each one has a thread
JOIN_SECONDS = 0.2      # fast changes (a finger on a slider) come together
SETTLE_SECONDS = 3      # after a change, one more look: the sound card follows its source a moment later
LOOK_SECONDS = 60       # what nobody tells: a service that was stopped by hand, settings that were changed in a terminal
STATUS_SECONDS = 300    # the status runs several programs, which costs more than all the rest
NEW_STATUS_SECONDS = 60 # for a page that opens
PING_SECONDS = 15
WRITE_SECONDS = 20      # for a page that does not read what it gets
LOST_SECONDS = 30       # until a phone that is gone without a word counts as gone
JUMP_MS = 1500          # the page moves the position of the song by itself; it is told only when that is wrong

ORDER = ("now", "device", "status", "box")  # "box" after "status", which may be older
QUICK = ("now", "device")  # read whenever something may have changed. The sound card takes as long as both, and only follows them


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
                news = [("ping", None)]
            if news:
                send("".join(f"event: {name}\ndata: {json.dumps(value)}\n\n" for name, value in news).encode("utf-8"))
                ping = time.monotonic() + PING_SECONDS
            ready = select.select([connection, self._bell], [], [], max(0, ping - time.monotonic()))[0]
            if connection in ready and has_left(connection):
                return
            if self._bell in ready:
                self._bell.recv(4096)


def has_left(connection):
    """A page has nothing to say here after its request: what can be read is its end, or a message of TLS."""
    connection.settimeout(0)
    try:
        connection.recv(1)
        return True
    except (BlockingIOError, ssl.SSLWantReadError):
        return False
    except OSError:
        return True
    finally:
        connection.settimeout(WRITE_SECONDS)


class Feed:
    """Reads the state once for all listeners."""

    def __init__(self, parts, read_status, clock=time.monotonic):
        """parts: {name: a function that returns its state}. read_status(): takes much longer than these."""
        self._parts, self._read_status, self._clock = parts, read_status, clock
        self._lock = threading.Lock()      # around the fields, never around reading
        self._looking = threading.Lock()   # one look at a time
        self._bell = threading.Event()
        self._listeners = set()
        self._thread = None
        self._values, self._told = {}, {}  # the state now; and what was told last, with its time
        self._numbers, self._count = {}, 0 # each change of a part gets the next number
        self._status_at, self._checking = None, False
        self._errors = {}
        self.closed = False

    # ---------- what happens on the box ----------

    def ring(self):
        """Something has changed, or may have. It only leaves a mark, and without a listener not even that."""
        if self._listeners:
            self._bell.set()

    def ring_all(self):
        """The app has changed something: also whether a page may still listen (it signed out)."""
        self.ring()
        self._ring_listeners()

    def _ring_listeners(self):
        with self._lock:
            for listener in self._listeners:
                listener.ring()

    def close(self):
        """The end of the web interface: every page is let go."""
        self.closed = True
        self._bell.set()
        self._ring_listeners()

    # ---------- the pages ----------

    @contextlib.contextmanager
    def listener(self):
        with self._lock:
            if self.closed or len(self._listeners) >= MOST_LISTENERS:
                raise ApiError(503, "too many open pages listen already")
            listener = Listener(self)
            self._listeners.add(listener)
            if self._thread is None:
                self._bell.clear()
                self._thread = threading.Thread(target=self._follow, daemon=True)
                self._thread.start()
        try:
            self._look()
            self._check_status(NEW_STATUS_SECONDS)
            yield listener
        finally:
            with self._lock:
                self._listeners.discard(listener)
                listener.close()
                if not self._listeners:
                    self._bell.set()  # ends _follow()

    def news(self, seen):
        """[(name, state)] of the parts that this listener has not seen. seen: {name: number}, brought up to date."""
        with self._lock:
            if self._status_at is None or self._clock() - self._status_at > 2 * STATUS_SECONDS:
                self._numbers.pop("status", None)  # from an earlier visit; a new one is on its way
            fresh = [name for name in ORDER if name in self._numbers and seen.get(name) != self._numbers[name]]
            if "status" in fresh and "box" in self._numbers and "box" not in fresh:
                fresh.append("box")
            seen.update((name, self._numbers[name]) for name in fresh)
            return [(name, self._values[name]) for name in fresh]

    # ---------- reading ----------

    def _follow(self):
        """While somebody listens."""
        full = time.monotonic() + LOOK_SECONDS  # when everything is read again
        while True:
            self._bell.wait(max(0, full - time.monotonic()))
            self._bell.clear()
            with self._lock:
                if self.closed or not self._listeners:
                    self._thread = None
                    return
            if time.monotonic() >= full:
                self._look()
                full = time.monotonic() + LOOK_SECONDS
            elif self._look(QUICK):
                full = min(full, time.monotonic() + SETTLE_SECONDS)
            self._check_status(STATUS_SECONDS)
            time.sleep(JOIN_SECONDS)

    def _look(self, names=ORDER):
        """Reads these parts, and tells what has changed. Returns whether something has."""
        with self._looking:
            changed = False
            for name, read in self._parts.items():
                if name not in names:
                    continue
                found = self._try(name, read)
                if found is None:
                    continue
                with self._lock:
                    at, told = self._clock(), self._told.get(name)
                    self._values[name] = found
                    if told is None or not same(told[0], found, at - told[1]):
                        self._told[name] = (found, at)
                        self._number(name)
                        changed = True
        if changed:
            self._ring_listeners()
        return changed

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

    def _check_status(self, seconds):
        """Reads the status in a thread of its own, when the last one is older than this."""
        with self._lock:
            if self._checking or self._status_at is not None and self._clock() - self._status_at < seconds:
                return
            self._checking = True

        def check():
            found = self._try("status", self._read_status)
            with self._lock:
                self._checking, self._status_at = False, self._clock()
                if found is not None:
                    self._values["status"] = found
                    self._number("status")
            self._ring_listeners()

        threading.Thread(target=check, daemon=True).start()


feed = Feed({"now": player.now, "device": lambda: config.get_device(None)[1], "box": status.box}, lambda: status.get_status(None)[1])
player.changed = feed.ring
