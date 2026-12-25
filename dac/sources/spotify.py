"""Spotify: one long connection to Soloist's local WebSocket. Soloist tells every change by itself.

https://developer.spotify.com/documentation/soloist/reference/websocket-api
"""
import json
import re
import threading
import time

from .. import settings
from . import feature_on
from .websocket import WebSocket
from ..system import ApiError

ANSWER_SECONDS = 5
CHECK_SECONDS = 30        # after so much silence Soloist is asked, in case that an event was lost
QUEUE_LENGTH = 10         # songs in Up next
URI = re.compile(r"spotify:(track|album|playlist|episode):[A-Za-z0-9]{1,64}")

# Soloist cannot jump to a song of the queue, and playing the song itself would leave the playlist. So the songs
# before it are skipped one by one. The queue is read again after every skip: a skip that is still on its way
# is not sent twice, and a queue that changes meanwhile (the phone) does not lead to another song.
JUMP_SECONDS = 15         # for the whole way
SKIP_SECONDS = 4          # until the queue has moved after one skip
ARRIVE_SECONDS = 2        # until Soloist also reports the new song as the current one
SKIP_POLL = 0.1


def _name(entity):
    return ((entity.get("decorations") or {}).get("identity") or {}).get("name")


def song(item):
    """What the app shows of a song, from Soloist's description of it."""
    item = item or {}
    decorations = item.get("decorations") or {}
    creators = [_name(c.get("entity") or {}) for c in decorations.get("creators") or []]
    covers = (decorations.get("visual_identity") or {}).get("cover") or []
    by_size = {c.get("size"): c.get("url") for c in covers}
    return {
        "name": _name(item),
        "artists": [name for name in creators if name],
        "uri": item.get("uri"),
        "cover": by_size.get("xlarge") or by_size.get("large") or by_size.get("default") or by_size.get("small"),
        "duration_ms": (decorations.get("playback") or {}).get("duration_ms"),
    }


def whole(value):
    return int(round(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def place(entries, uid):
    return next((i for i, entry in enumerate(entries) if entry.get("uid") == uid), None)


class Spotify:
    def __init__(self, heard=lambda event: None, gone=lambda: None):
        """heard(event): after each event. gone(): when the connection ends. Both are called by the thread that reads: they must not wait."""
        self._heard, self._gone = heard, gone
        self._news = threading.Condition()
        self._commands = threading.Lock()   # Soloist's answers do not say to which command they belong: one at a time
        self._jumping = threading.Lock()
        self._jump_ended = threading.Event()
        self._closed = threading.Event()
        self._link = None
        self._answers = []                  # what came since the last command was sent
        self._forget()

    def _forget(self):
        self.logged_in = self.active = None
        self._state = None                  # the last playback state, kept up to date by the smaller events
        self._position = (0, 0.0, 0.0)      # (milliseconds, at this time of the clock, speed)

    # ---------- what is known ----------

    @property
    def reachable(self):
        return self._link is not None

    @property
    def playing(self):
        """Whether Spotify plays on this device. A song on another device does not count."""
        with self._news:
            return bool(self._state and self._state.get("status") == "playing" and self.active)

    @property
    def volume(self):
        with self._news:
            return whole(self._state.get("volume")) if self._state else None

    def now(self):
        with self._news:
            if self._state is None:
                raise ApiError(502, "Soloist is not reachable: " + ("nobody is signed in" if self._link else "no response"))
            shown = song(self._state.get("item"))
            milliseconds, since, speed = self._position
            at = milliseconds + (time.monotonic() - since) * 1000 * speed
            if shown["duration_ms"]:
                at = min(at, shown["duration_ms"])
            return dict(shown, status=self._state.get("status"), position_ms=int(max(0, at)), volume=whole(self._state.get("volume")))

    # ---------- the connection ----------

    def follow(self):
        """Until close(). Each error is printed once."""
        last_error = None
        while not self._closed.is_set():
            try:
                if feature_on("spotify"):
                    self.connect_and_read()
            except (OSError, ValueError) as err:
                if self._closed.is_set():
                    return
                if not isinstance(err, ConnectionRefusedError) and str(err) != last_error:  # refused: Soloist is just not running
                    last_error = str(err)
                    print(f"spotify: the connection to Soloist ended: {err}", flush=True)
            self._closed.wait(1)

    def close(self):
        self._closed.set()
        if self._link:
            self._link.close()

    def connect_and_read(self):
        """Until the connection ends."""
        link = WebSocket("127.0.0.1", int(settings.current()["SOLOIST_WS_PORT"]))
        try:
            with self._news:
                self._link = link
            asked = False
            while True:
                text = link.receive(ANSWER_SECONDS if asked else CHECK_SECONDS)
                if text is not None:
                    asked = False
                    self._event(text)
                elif asked:
                    raise ConnectionError("it does not answer")
                else:
                    asked = True
                    self.tell("get_auth_state")
                    if self.logged_in:
                        self.tell("get_state")
        finally:
            link.close()
            with self._news:
                self._link = None
                self._forget()
                self._news.notify_all()
            self._gone()

    def _event(self, text):
        try:
            event = json.loads(text)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        with self._news:
            if kind in ("auth_state", "playback_state", "device_changed") and isinstance(event.get("is_active"), bool):
                self.active = event["is_active"]
            if kind == "auth_state":
                self.logged_in = event.get("logged_in") is True
                if not self.logged_in:
                    self._state = None
            elif kind == "playback_state":
                self._state = event
                self._anchor(event.get("position"))
            elif self._state is not None:
                part = {"track_changed": "item", "playback_changed": "status", "volume_changed": "volume"}.get(kind)
                if part and part in event:
                    self._state[part] = event[part]
                if kind == "position_sync":
                    self._anchor(event.get("position"))
            self._answers.append(event)
            del self._answers[:-50]
            self._news.notify_all()
        self._heard(event)

    def _anchor(self, position):
        """Soloist gives the time of the position by the clock of the box, which may be set meanwhile (a Pi has none that runs without
        power). So only a short difference counts."""
        position = position if isinstance(position, dict) else {}
        milliseconds, stamp, speed = (position.get(key) if isinstance(position.get(key), (int, float)) else 0
                                      for key in ("position_ms", "timestamp_ms", "speed"))
        late = time.time() * 1000 - stamp
        self._position = (milliseconds + (late * speed if 0 <= late <= 2000 else 0), time.monotonic(), speed)

    # ---------- commands ----------

    def tell(self, command, **fields):
        """Sends a command without waiting for the answer. For the thread that reads."""
        link = self._link
        if link:
            try:
                link.send(json.dumps({"type": "command", "command": command, **fields}))
            except OSError:
                link.close()  # half a message may be out: nothing after it would be understood

    def ask(self, command, answer="command_result", **fields):
        """Sends a command, and returns the event that answers it. ApiError when Soloist refuses or does not answer."""
        with self._commands, self._news:
            link = self._link
            if link is None:
                raise ApiError(502, "Soloist is not reachable: no response")
            self._answers.clear()
            self.tell(command, **fields)
            end = time.monotonic() + ANSWER_SECONDS
            while True:
                for event in self._answers:
                    if event.get("type") == "error":
                        raise ApiError(502, f"Soloist did not accept '{command}': {event.get('message')}")
                    if event.get("type") == answer and event.get("command", command) == command:
                        return event
                self._answers.clear()
                left = end - time.monotonic()
                if self._link is not link:
                    raise ApiError(502, "Soloist is not reachable: it was restarted")
                if left <= 0:
                    raise ApiError(504, f"Soloist did not answer '{command}' in {ANSWER_SECONDS} s")
                self._news.wait(left)

    def upcoming(self):
        return self.ask("get_queue", "queue_changed", limit=QUEUE_LENGTH).get("upcoming") or []

    def queue(self):
        return [dict(song(entry.get("item")), uid=entry.get("uid")) for entry in self.upcoming()]

    def control(self, action, position_ms=None, uri=None):
        if action in ("pause", "next", "prev"):
            self.end_jump()
        fields = {"position_ms": position_ms} if action == "seek" else {"uri": uri} if action == "play" and uri else {}
        self.ask({"next": "skip_next", "prev": "skip_prev"}.get(action, action), **fields)

    def pause(self):
        """For another source. It may be paused already, or not run at all: then there is nothing to do."""
        self.end_jump()
        try:
            self.ask("pause")
        except ApiError:
            pass

    # ---------- a song further down in the queue ----------

    def end_jump(self):
        """The user chose something else (pause, another song, a station, AirPlay): a jump on its way stops where it is.
        Called before that choice is carried out."""
        self._jump_ended.set()

    def _skip(self, entries):
        """Skip to the next song. Returns the queue after it."""
        first = entries[0].get("uid")
        self.ask("skip_next")
        end = time.monotonic() + SKIP_SECONDS
        while time.monotonic() < end:
            after = self.upcoming()
            # only the first song tells: songs are also added at the end meanwhile (autoplay)
            if not after or after[0].get("uid") != first:
                return after
            time.sleep(SKIP_POLL)
        raise ApiError(502, "Spotify did not go to the next song")

    def _arrived(self, uri):
        """The status, as soon as the song with this address is the current one."""
        end = time.monotonic() + ARRIVE_SECONDS
        while True:
            now = self.now()
            if now["uri"] == uri:
                return now["status"]
            if time.monotonic() > end:
                raise ApiError(409, "The queue has changed. Choose the song again.")
            time.sleep(SKIP_POLL)

    def jump(self, uid):
        """Plays a song of the queue. The songs before it are skipped. False when the user chose something else meanwhile."""
        if not self._jumping.acquire(blocking=False):
            raise ApiError(409, "Another song is being started")
        try:
            self._jump_ended.clear()
            started = time.monotonic()
            played = self.now()["status"] == "playing"
            entries = self.upcoming()
            at = place(entries, uid)
            if at is None:
                raise ApiError(409, "This song is no longer in the queue")
            uri, skips = (entries[at].get("item") or {}).get("uri"), 0
            while True:
                if time.monotonic() - started > JUMP_SECONDS:
                    raise ApiError(504, "Spotify takes too long to reach this song")
                if self._jump_ended.is_set():
                    return False
                entries = self._skip(entries)
                skips += 1
                before, at = at, place(entries, uid)
                if at is None or at >= before:  # it plays; a playlist on repeat shows it again further down
                    break
            status = None
            try:
                status = self._arrived(uri)
            except ApiError:
                if not self._jump_ended.is_set():
                    raise
            # a song that played before and is paused now was paused meanwhile, in the Spotify app: it stays paused
            if not self._jump_ended.is_set() and status != "playing" and not (played and status == "paused"):
                self.ask("play")
            print(f"queue: {skips} skips in {time.monotonic() - started:.1f} s", flush=True)
            return True
        finally:
            self._jumping.release()
