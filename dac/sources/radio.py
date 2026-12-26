"""Internet radio: the mpv of spotify-dac-radio.service plays the station. This is its remote control.

mpv is a service of its own and waits without a station, so a station starts quickly, and the music goes on while the web
interface restarts. mpv tells by itself when a station plays, stops or does not answer.

STATE_FILE has the station that should play. It says so to a web interface that was restarted, and to nespi-power, which
removes the file before it stops the music: without the file, silence is no reason to try again.
"""
import itertools
import json
import select
import socket
import threading
import time

from .. import files, paths
from ..system import ApiError, session_folder

STATE_FILE = paths.APP_RUN / "radio.json"
SOCKET = "spotify-dac-mpv.sock"  # in the session of the user "soloist"; also in spotify-dac-radio.service
START_SECONDS = 8       # for one address of a station
RECONNECT_TRIES = 6     # after the stream drops, before the radio gives up
RECONNECT_WAIT = 15     # seconds between two of them
RECONNECT_STEADY = 120  # a station that played this long has recovered: the next drop gets all tries again
RESTORE_SECONDS = 5     # for mpv to say whether it still plays, after a restart of the web interface

STARTING, PLAYING, WAITING, FAILED = "starting", "playing", "waiting", "failed"


class Choice:
    """The station that the user chose."""

    def __init__(self, station, addresses):
        self.station, self.addresses = station, addresses
        self.phase = STARTING
        self.url = addresses[0]
        self.entry = None       # mpv's number for this address; None until mpv has it
        self.played = False     # it has played: from then on a silence is a drop, and it is tried again
        self.tries = 0          # starts since it last was steady; for the first start: addresses that did not answer
        self.due = 0.0          # when to give up (starting) or to try again (waiting)
        self.since = 0.0        # when it began to play


class Radio:
    def __init__(self, allowed=lambda: True, clock=time.monotonic, changed=lambda: None):
        """allowed(): False when a station that dropped must not start again, because another source plays or the radio is off.
        changed(): now() may give another answer. It is called under the lock, so it must not wait."""
        self._allowed, self._clock, self._changed = allowed, clock, changed
        self._shown = None      # the last answer that changed() was called for
        self._news = threading.Condition(threading.RLock())
        self._closed = False
        self._socket = None
        self._numbers = itertools.count(1)
        self._requests = {}     # number: what to do with the answer of mpv
        self._current = 0       # the entry that mpv plays or loads
        self._level = 25
        self.title = None
        self.choice = None

    # ---------- what is known ----------

    @property
    def active(self):
        """True while a station plays, starts, or waits to be tried again."""
        return self.choice is not None

    def now(self):
        with self._news:
            choice = self.choice
            if choice is None or not choice.played:
                return {"playing": None, "title": None, "reconnecting": False}
            playing = choice.phase == PLAYING
            # a station that dropped is shown too, so that it can be stopped
            return {"playing": choice.station, "title": self.title if playing else None, "reconnecting": not playing}

    # ---------- what the user does ----------

    def play(self, station, addresses, level):
        """Starts a station in the place of what plays. See wait()."""
        with self._news:
            STATE_FILE.unlink(missing_ok=True)
            self._level = level
            self.choice = choice = Choice(station, addresses)
            self._start(choice, addresses[0])
            self._news.notify_all()
            return choice

    def wait(self, choice):
        """Until the station plays, none of its addresses answers, or the user has chosen something else.
        Returns "playing", "failed" or "replaced"."""
        end = time.monotonic() + (START_SECONDS + 1) * len(choice.addresses)
        with self._news:
            while self.choice is choice and choice.phase == STARTING and time.monotonic() < end:
                self._news.wait(1)
            return choice.phase if choice.phase in (PLAYING, FAILED) else "replaced" if self.choice is not choice else FAILED

    def stop(self):
        """True when there was something to stop."""
        with self._news:
            was, self.choice = self.choice is not None, None
            STATE_FILE.unlink(missing_ok=True)
            self._send("stop")
            self._news.notify_all()
            return was

    def set_volume(self, percent):
        with self._news:
            self._level = percent
            self._send("set_property", "volume", percent)

    # ---------- the way of a station ----------

    def _start(self, choice, url):
        choice.phase, choice.url, choice.entry = STARTING, url, None
        choice.due = self._clock() + START_SECONDS
        self._load(choice)

    def _load(self, choice):
        def loaded(answer):
            if self.choice is choice and choice.phase == STARTING:
                choice.entry = (answer.get("data") or {}).get("playlist_entry_id")
                if choice.entry is None:
                    self._no_answer(choice)

        self.title = None
        self._send("set_property", "volume", self._level)  # before the station, so that it never plays at another level
        self._send("loadfile", choice.url, "replace", then=loaded)

    def _plays(self, choice):
        if choice.played and not STATE_FILE.exists():
            return self._forget("it was stopped meanwhile")  # by nespi-power, in these seconds
        if choice.played:
            print(f"radio back on {choice.station} at {choice.url}", flush=True)
        else:  # the drops are counted from here, and the address that works is the first one to try then
            choice.tries = 0
            choice.addresses = [choice.url] + [url for url in choice.addresses if url != choice.url]
        choice.phase, choice.played, choice.since = PLAYING, True, self._clock()
        try:
            files.write(STATE_FILE, json.dumps({"station": choice.station, "url": choice.url, "addresses": choice.addresses}))
        except OSError as err:  # it plays; only a restart of the app or a drop would forget it
            print(f"radio: cannot write {STATE_FILE}: {err}", flush=True)
        self._news.notify_all()

    def _no_answer(self, choice):
        """An address did not answer."""
        print(f"radio: {choice.url} did not answer", flush=True)
        if choice.played:
            choice.phase, choice.due = WAITING, self._clock() + RECONNECT_WAIT
            return self._send("stop")  # it must not begin to play later, when nobody expects it
        choice.tries += 1
        if choice.tries < len(choice.addresses):
            return self._start(choice, choice.addresses[choice.tries])
        choice.phase = FAILED
        self._forget("no address answers")

    def _dropped(self, choice):
        """A station that played is silent, and the user did not stop it."""
        if not STATE_FILE.exists():
            return self._forget("it was stopped from outside")
        now = self._clock()
        if now - choice.since >= RECONNECT_STEADY:
            choice.tries = 0
        # the tries count on until the stream is steady: one that drops again at once must not go on for ever
        choice.phase, choice.due = WAITING, choice.since + RECONNECT_WAIT if choice.tries else now

    def _try_again(self, choice):
        if not STATE_FILE.exists():
            self._forget("it was stopped from outside")
        elif choice.tries >= RECONNECT_TRIES:
            self._forget(f"{RECONNECT_TRIES} tries did not help")
        elif not self._allowed():
            self._forget("the radio is off or another source plays")
        else:
            url = choice.addresses[choice.tries % len(choice.addresses)]
            choice.tries += 1
            print(f"radio dropped: {choice.station} reconnecting to {url} (try {choice.tries})", flush=True)
            self._start(choice, url)

    def _forget(self, reason):
        print(f"radio: {self.choice.station} is over: {reason}", flush=True)
        self.choice = None
        STATE_FILE.unlink(missing_ok=True)
        self._send("stop")
        self._news.notify_all()

    def _tick(self):
        """Does what is due. Returns the seconds until the next thing, 30 at most."""
        choice = self.choice
        if choice and choice.phase in (STARTING, WAITING) and self._clock() >= choice.due:
            self._no_answer(choice) if choice.phase == STARTING else self._try_again(choice)
            choice = self.choice
        return min(30.0, max(0.0, choice.due - self._clock())) if choice and choice.phase in (STARTING, WAITING) else 30.0

    # ---------- the connection to mpv ----------

    def restore(self, level):
        """After a restart of the web interface: the station that should be playing. mpv says later whether it does."""
        self._level = level
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            station, addresses = state["station"], state["addresses"]
        except (OSError, ValueError, KeyError, TypeError):
            return
        if isinstance(station, str) and isinstance(addresses, list) and addresses:
            choice = Choice(station, addresses)
            choice.url, choice.played = state.get("url") or addresses[0], True
            choice.phase, choice.due = WAITING, self._clock() + RESTORE_SECONDS
            self.choice = choice

    def _send(self, *command, then=None):
        """Nothing happens without a connection: _connected() tells mpv everything again."""
        if self._socket is None:
            return
        number = next(self._numbers)
        if then:
            self._requests[number] = then
        try:
            self._socket.sendall(json.dumps({"command": command, "request_id": number}).encode("utf-8") + b"\n")
        except OSError:
            self._lost()

    def _lost(self):
        if self._socket is None:
            return
        try:
            self._socket.shutdown(socket.SHUT_RDWR)  # wakes follow(), which closes it
        except OSError:
            pass
        self._socket = None
        self._requests.clear()
        choice = self.choice
        if choice and choice.phase == PLAYING:
            self._dropped(choice)

    def _connected(self):
        self._send("observe_property", 1, "media-title")
        self._send("set_property", "volume", self._level)
        choice = self.choice
        if choice and choice.phase == STARTING:
            return self._load(choice)

        def idle(answer):
            silent = answer.get("data") is not False
            if self.choice is None:
                if not silent:
                    self._send("stop")  # it was stopped while nobody could tell mpv
            elif self.choice.phase == WAITING and not silent:
                self._current = self.choice.entry = 0
                self.choice.phase, self.choice.since = PLAYING, self._clock()
            elif self.choice.phase == WAITING and not self.choice.tries:
                self.choice.due = self._clock()

        self._send("get_property", "idle-active", then=idle)

    def _event(self, event):
        choice, kind = self.choice, event.get("event")
        if "request_id" in event and kind is None:
            then = self._requests.pop(event["request_id"], None)
            if then:
                then(event)
        elif kind == "property-change" and event.get("name") == "media-title":
            self.title = event.get("data") if isinstance(event.get("data"), str) else None
        elif kind == "start-file":
            self._current = event.get("playlist_entry_id", 0)
        elif choice is None or choice.entry is None or self._current < choice.entry:
            return  # of what played before
        elif kind == "playback-restart" and choice.phase == STARTING:
            self._plays(choice)
        elif kind == "end-file" and event.get("reason") != "redirect":
            entry = choice.entry

            def idle(answer):  # a playlist may have a second address, which mpv takes by itself
                if self.choice is choice and choice.entry == entry and answer.get("data") is not False:
                    if choice.phase == STARTING:
                        self._no_answer(choice)
                    elif choice.phase == PLAYING:
                        self._dropped(choice)

            self._send("get_property", "idle-active", then=idle)

    def _connect(self):
        folder = session_folder()
        if folder is None:
            return None
        link = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        link.settimeout(2)
        try:
            link.connect(str(folder / SOCKET))
            return link
        except OSError:
            link.close()
            return None

    def close(self):
        """Ends follow(). The music goes on."""
        with self._news:
            self._closed = True
            self._lost()
            self._news.notify_all()

    def follow(self):
        """Until close()."""
        buffer, link = b"", None
        while True:
            with self._news:
                if link is not None and link is not self._socket:
                    link.close()
                if self._closed:
                    return
                if self._socket is None:
                    self._socket, buffer = self._connect(), b""
                    if self._socket:
                        self._connected()
                pause, link = self._tick(), self._socket
                shown = self.now()  # every change of mpv and every try leads through here
                if shown != self._shown:
                    self._shown = shown
                    self._changed()
                if link is None:
                    # a station that starts waits for mpv, which systemd has started again
                    self._news.wait(min(pause, 0.3 if self.choice else 3) or 0.01)
                    continue
            try:
                ready = select.select([link], [], [], pause)[0]
                data = link.recv(65536) if ready else None
            except (OSError, ValueError):
                data = b""
            with self._news:
                if self._socket is not link:
                    continue
                if data == b"":
                    self._lost()
                elif data:
                    *lines, buffer = (buffer + data).split(b"\n")
                    for line in lines:
                        try:
                            event = json.loads(line.decode("utf-8", "replace"))  # some stations send titles in an old encoding
                        except ValueError:
                            continue
                        if isinstance(event, dict):
                            self._event(event)


def addresses_of(station):
    """The addresses of a station, the best one first."""
    found = [station.get("url", "")] + list(station.get("fallback") or [])
    found = [url for url in found if isinstance(url, str) and url.lower().startswith(("http://", "https://"))]
    if not found:
        raise ApiError(400, "station has no http:// or https:// address")
    return found
