"""A small WebSocket client (RFC 6455) for Soloist's local interface: text messages only, no encryption."""
import base64
import hashlib
import os
import select
import socket
import struct
import threading
import time

MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TEXT, CLOSE, PING, PONG = 0x1, 0x8, 0x9, 0xA
MAX_MESSAGE = 4 * 1024 * 1024


class WebSocket:
    """receive() is for one thread; send() is for any."""

    def __init__(self, host, port, timeout=5):
        self._buffer = b""
        self._parts = b""
        self._sending = threading.Lock()
        self._socket = socket.create_connection((host, port), timeout)
        try:
            self._handshake(f"{host}:{port}", timeout)
        except BaseException:
            self._socket.close()
            raise

    def _handshake(self, host, timeout):
        key = base64.b64encode(os.urandom(16)).decode()
        self._socket.sendall(f"GET / HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                             f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        end = time.monotonic() + timeout
        while b"\r\n\r\n" not in self._buffer:
            if len(self._buffer) > 65536 or not self._read(end):
                raise ConnectionError("no WebSocket answer")
        head, _, self._buffer = self._buffer.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        fields = {name.strip().lower(): value.strip() for name, _, value in (line.partition(":") for line in lines[1:])}
        right = base64.b64encode(hashlib.sha1((key + MAGIC).encode()).digest()).decode()
        if lines[0].split(" ")[1:2] != ["101"] or fields.get("sec-websocket-accept") != right:
            raise ConnectionError("not a WebSocket: " + lines[0][:80])

    def _read(self, end):
        """Reads what is there into the buffer. False when nothing came until "end"."""
        if not select.select([self._socket], [], [], max(0.0, end - time.monotonic()))[0]:
            return False
        data = self._socket.recv(65536)
        if not data:
            raise ConnectionError("the connection was closed")
        self._buffer += data
        return True

    def _frame(self):
        """(last part, kind, content) of the first complete frame in the buffer, or None."""
        data = self._buffer
        if len(data) < 2:
            return None
        size, start = data[1] & 0x7F, 2
        if size > 125:
            start = 4 if size == 126 else 10
            if len(data) < start:
                return None
            size = struct.unpack("!H" if size == 126 else "!Q", data[2:start])[0]
        if data[1] & 0x80 or size > MAX_MESSAGE:
            raise ConnectionError("a frame that is not allowed")
        if len(data) < start + size:
            return None
        self._buffer = data[start + size:]
        return bool(data[0] & 0x80), data[0] & 0x0F, data[start:start + size]

    def receive(self, timeout):
        """The next message, or None when none came in this time. ConnectionError or another OSError: it is over."""
        end = time.monotonic() + timeout
        while True:
            frame = self._frame()
            if frame is None:
                if not self._read(end):
                    return None
                continue
            last, kind, content = frame
            if kind == PING:
                self._send(PONG, content)
            elif kind == CLOSE:
                raise ConnectionError("Soloist closed the connection")
            elif kind != PONG:
                self._parts += content
                if len(self._parts) > MAX_MESSAGE:
                    raise ConnectionError("a message that is too long")
                if last:
                    message, self._parts = self._parts, b""
                    return message.decode("utf-8", "replace")

    def send(self, text):
        self._send(TEXT, text.encode("utf-8"))

    def _send(self, kind, content):
        mask, size = os.urandom(4), len(content)
        head = bytes([0x80 | kind]) + (bytes([0x80 | size]) if size < 126 else struct.pack("!BH", 0xFE, size) if size < 65536
                                       else struct.pack("!BQ", 0xFF, size))
        with self._sending:
            self._socket.sendall(head + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(content)))

    def close(self):
        """Also wakes the thread that waits in receive()."""
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._socket.close()
