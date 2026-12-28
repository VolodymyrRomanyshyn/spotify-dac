"""A Soloist and an mpv for the tests: the real protocols, as they were recorded on rpi-2 (Soloist 2.1.1.8, mpv 0.40)."""
import base64
import hashlib
import json
import os
import socket
import struct
import tempfile
import threading
import time
from pathlib import Path


def scrypt_for_a_mac():
    """Its Python may have none; the Pi's has. Good enough to see what the rest does with it."""
    if not hasattr(hashlib, "scrypt"):
        hashlib.scrypt = lambda password, *, salt, n, r, p, dklen=64, maxmem=0: hashlib.pbkdf2_hmac("sha256", password, salt, 1000, dklen)


def item(number):
    cover = [{"size": "small", "url": "s"}, {"size": "large", "url": f"https://i.scdn.co/image/{number}"}]
    artists = [{"entity": {"decorations": {"identity": {"name": name}}}} for name in ("Artist", "Guest")]
    return {"uri": f"spotify:track:song{number}", "entity_type": "track", "decorations": {
        "identity": {"name": f"Song {number}"}, "creators": artists, "visual_identity": {"cover": cover},
        "playback": {"duration_ms": 200000}}}


class Soloist:
    """Songs in a playlist without an end. The phone is change()."""

    def __init__(self, port=0, status="paused", active=False, volume=25):
        self.song, self.status, self.active, self.volume, self.position = 0, status, active, volume, 1000
        self.logged_in, self.commands, self.refuse, self.deaf = True, [], {}, False
        self.level_at_start = None   # Spotify sends it when playback comes to this device
        self.pause_seconds = 0.0     # until it says that it is paused
        self.skip_seconds = 0.0      # until the queue has moved after a skip
        self.links = []
        self._lock = threading.RLock()
        self._server = socket.create_server(("127.0.0.1", port))
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        """Soloist ends."""
        try:
            self._server.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._server.close()
        self.drop()

    def drop(self):
        for link in self.links:
            try:
                link.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.links.clear()

    def _accept(self):
        while True:
            try:
                link = self._server.accept()[0]
            except OSError:
                return
            threading.Thread(target=self._serve, args=(link,), daemon=True).start()

    def _serve(self, link):
        reader = link.makefile("rb")
        try:
            head = b""
            while not head.endswith(b"\r\n\r\n"):
                line = reader.readline()
                if not line:
                    return
                head += line
            key = next(line.split(b": ")[1] for line in head.split(b"\r\n") if line.lower().startswith(b"sec-websocket-key"))
            accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
            with self._lock:
                link.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
                self.links.append(link)
                self._send(self.auth(), link)
                if self.logged_in:
                    self._send(self.state(), link)
            while True:
                first, second = reader.read(2)
                size = second & 0x7F
                if size == 126:
                    size = struct.unpack("!H", reader.read(2))[0]
                mask, data = reader.read(4), reader.read(size)
                if first & 0x0F == 1:
                    self._command(json.loads(bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))), link)
        except (OSError, ValueError):
            pass
        finally:
            reader.close()
            link.close()

    @staticmethod
    def frame(data, kind=0x81):
        size = len(data)
        return bytes([kind]) + (bytes([size]) if size < 126 else struct.pack("!BH", 126, size) if size < 65536 else struct.pack("!BQ", 127, size)) + data

    def _send(self, event, link=None):
        with self._lock:
            for target in [link] if link else list(self.links):
                try:
                    target.sendall(self.frame(json.dumps(event).encode()))
                except OSError:
                    pass

    def auth(self):
        return {"type": "auth_state", "logged_in": self.logged_in, "is_active": self.active, "device_name": "Test box"}

    def place(self):
        return {"position_ms": self.position, "timestamp_ms": int(time.time() * 1000), "speed": 1 if self.status == "playing" else 0}

    def state(self):
        return {"type": "playback_state", "status": self.status, "item": item(self.song), "position": self.place(),
                "volume": self.volume, "is_active": self.active}

    def queue(self, limit=10):
        return {"type": "queue_changed", "previous": [], "upcoming": [
            {"uid": f"u{n}", "source": "context", "item": item(n)} for n in range(self.song + 1, self.song + 1 + limit)]}

    def change(self, status=None, volume=None, active=None, position=None):
        """What the phone does, or a command."""
        with self._lock:
            if active is not None and active != self.active:
                self.active = active
                self._send({"type": "device_changed", "is_active": active, "device_name": "Test box"})
                if active and self.level_at_start is not None:
                    self.change(volume=self.level_at_start)
            if volume is not None and volume != self.volume:
                self.volume = volume
                self._send({"type": "volume_changed", "volume": volume})
            if position is not None:
                self.position = position
            if status is not None and status != self.status:
                self.status = status
                self._send({"type": "playback_changed", "status": status})
                self._send(self.state())
            if status is not None or position is not None:
                self._send({"type": "position_sync", "position": self.place()})

    def _move(self, by):
        with self._lock:
            self.song, self.position = max(0, self.song + by), 0
            self._send({"type": "track_changed", "item": item(self.song)})
            self._send(self.queue())
            self._send(self.state())

    def _command(self, message, link):
        name = message.pop("command")
        self.commands.append((name, *message.values()) if len(message) > 1 else name)
        message.pop("type")
        if self.deaf:
            return None
        if name in self.refuse:
            return self._send({"type": "error", "message": self.refuse[name]}, link)
        if name == "get_auth_state":
            return self._send(self.auth(), link)
        if name == "get_state":
            return self._send(self.state(), link)
        if name == "get_queue":
            return self._send(self.queue(message.get("limit", 10)), link)
        self._send({"type": "command_result", "command": name}, link)
        if name == "play":
            self.change(status="buffering")
            self.change(status="playing", active=True)
        elif name == "pause":
            threading.Timer(self.pause_seconds, self.change, kwargs={"status": "paused"}).start() if self.pause_seconds else self.change(status="paused")
        elif name in ("skip_next", "skip_prev"):
            threading.Timer(self.skip_seconds, self._move, [1 if name == "skip_next" else -1]).start()
        elif name == "seek":
            self.change(position=message["position_ms"])
        elif name == "set_volume":
            self.change(volume=message["volume"])
        return None


class Mpv:
    """The address says what happens: "...ok..." plays, "...slow..." never answers, everything else fails."""

    def __init__(self, folder=None):
        self._folder = None if folder else tempfile.TemporaryDirectory(dir="/tmp")  # the path of a socket must be short
        self.path = Path(folder or self._folder.name) / "spotify-dac-mpv.sock"
        self.volume, self.playing, self.loaded, self.levels, self.title = 100, None, [], [], None
        self.plays = lambda url: "ok" in url
        self._entry, self._links, self._lock, self._server = 0, [], threading.RLock(), None
        self.start()

    def start(self):
        self.path.unlink(missing_ok=True)
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(self.path))
        self._server.listen()
        threading.Thread(target=self._accept, args=(self._server,), daemon=True).start()

    def close(self):
        """mpv ends."""
        self.path.unlink(missing_ok=True)
        try:
            self._server.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._server.close()
        self.playing = None
        self.drop()
        if self._folder:
            self._folder.cleanup()
            self._folder = None

    def drop(self):
        with self._lock:
            for link in self._links:
                try:
                    link.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            self._links.clear()

    def _accept(self, server):
        while True:
            try:
                link = server.accept()[0]
            except OSError:
                return
            with self._lock:
                self._links.append(link)
            threading.Thread(target=self._serve, args=(link,), daemon=True).start()

    def tell(self, **event):
        with self._lock:
            for link in self._links:
                try:
                    link.sendall(json.dumps(event).encode() + b"\n")
                except OSError:
                    pass

    def _serve(self, link):
        with link, link.makefile("rb") as reader:
            for line in iter(reader.readline, b""):
                message = json.loads(line)
                command, data = message["command"], None
                with self._lock:
                    if command[0] == "loadfile":
                        self._entry += 1
                        data = {"playlist_entry_id": self._entry}
                    elif command[:2] == ["get_property", "idle-active"]:
                        data = self.playing is None
                    elif command[:2] == ["set_property", "volume"]:
                        self.volume = command[2]
                        self.levels.append(command[2])
                    try:
                        link.sendall(json.dumps({"request_id": message["request_id"], "error": "success", "data": data}).encode() + b"\n")
                    except OSError:
                        return
                    if command[0] == "loadfile":
                        self._load(command[1], self._entry)
                    elif command[0] == "stop":
                        self.end("stop")

    def _load(self, url, entry):
        self.end("stop")
        self.loaded.append(url)
        self.playing = url
        self.tell(event="start-file", playlist_entry_id=entry)
        self.tell(event="property-change", id=1, name="media-title", data=self.title)
        if self.plays(url):
            self.tell(event="file-loaded")
            self.tell(event="playback-restart")
        elif "slow" not in url:
            self.end("error")

    def end(self, reason="eof"):
        """The stream ends: "eof" and "error" by themselves."""
        with self._lock:
            if self.playing is not None:
                self.playing = None
                self.tell(event="end-file", reason=reason, playlist_entry_id=self._entry)
                self.tell(event="idle")


def until(question, seconds=5):
    """Waits until it is true. Returns the last answer."""
    end = time.monotonic() + seconds
    while True:
        answer = question()
        if answer or time.monotonic() > end:
            return answer
        time.sleep(0.005)


if __name__ == "__main__":
    raise SystemExit(f"{os.path.basename(__file__)} is a part of the tests")


def ask_directly(action, **values):
    """In the place of helper.call(): the action itself, with the values and the answer as they come out of the socket."""
    from dac.helper import actions
    return json.loads(json.dumps(actions.do(action, json.loads(json.dumps(values)))))
