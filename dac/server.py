#!/usr/bin/env python3
"""Spotify DAC web UI: HTTPS server, JSON API and static pages (standard library only).

Usage:
    python3 server.py --cert /etc/spotify-dac/web/cert.pem --key /etc/spotify-dac/web/key.pem
    python3 server.py --http --port 8080        (development only, no TLS)

On a box it runs as the user "soloist", without rights to change the system; what needs root is asked of dac/helper.

Every API answer is JSON: {"ok": true, "data": ...} or {"ok": false, "error": "..."}.
Requests are logged to the journal without their bodies.
"""
import argparse
import json
import mimetypes
import os
import re
import signal
import socket
import ssl
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # so that this file can be started by its name

from dac.api import auth, captive, config, events, hardware, leaving, playing, setup, soloist, status, update, wifi  # noqa: E402
from dac.api.common import MAX_BODY, MAX_FILE_BODY, MAX_STATIONS_BODY, ApiError, Request, check_host, check_origin, feature_on, length_of  # noqa: E402
from dac.player import player  # noqa: E402

BIG_BODIES = {("PUT", "/api/radio/stations"): MAX_STATIONS_BODY, ("POST", "/api/setup/file/look"): MAX_FILE_BODY,
              ("POST", "/api/setup/file/restore"): MAX_FILE_BODY}
STATIC = HERE.parent / "web" / "static"
mimetypes.add_type("application/manifest+json", ".webmanifest")

ROUTES = {
    **wifi.ROUTES,
    **setup.ROUTES,
    ("POST", "/api/login"): auth.login,
    ("POST", "/api/logout"): auth.logout,
    ("GET", "/api/status"): status.get_status,
    ("GET", "/api/now"): playing.get_now,
    ("GET", "/api/spotify/queue"): playing.get_queue,
    ("POST", "/api/spotify/jump"): playing.post_jump,
    ("POST", "/api/spotify/control"): playing.post_control,
    ("GET", "/api/radio/stations"): playing.get_stations,
    ("PUT", "/api/radio/stations"): playing.put_stations,
    ("GET", "/api/radio/catalog"): playing.get_catalog,
    ("POST", "/api/radio/play"): playing.post_play,
    ("POST", "/api/radio/stop"): playing.post_stop,
    ("POST", "/api/volume"): playing.post_volume,
    ("GET", "/api/device"): config.get_device,
    ("GET", "/api/soloist"): soloist.get_soloist,
    ("POST", "/api/soloist/check"): soloist.post_check,
    ("POST", "/api/soloist/update"): soloist.post_update,
    ("GET", "/api/features"): config.get_features,
    ("POST", "/api/airplay"): playing.post_airplay,
    ("GET", "/api/hardware"): hardware.get_hardware,
    ("POST", "/api/hardware"): hardware.post_hardware,
    ("GET", "/api/code/update"): update.get_update,
    ("GET", "/api/code/status"): update.get_status,
    ("POST", "/api/code/update"): update.post_update,
    ("POST", "/api/code/rollback"): update.post_rollback,
    ("GET", "/api/config"): config.get_config,
    ("POST", "/api/config"): config.post_config,
}
EVENTS = ("GET", "/api/events")  # the only answer that does not end: see events.py
STARTS_SERVICES = {"/api/config", "/api/hardware"}
PUBLIC = {("POST", "/api/login")}
# the pages of the interface before it became one app: old bookmarks, and an update that started from the old
# Settings page. The browser keeps the part after "#"; app.js turns both into a screen.
OLD_PAGES = {"/radio.html": "radio", "/status.html": "status", "/settings.html": "settings", "/network.html": "network"}

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' https:; style-src 'self'; script-src 'self'",
}
HANDSHAKE_SECONDS = 15
BODY_SECONDS = 60  # for a big body, all of it
FILE_BODIES = threading.BoundedSemaphore(2)  # in the memory at the same time


class Handler(BaseHTTPRequestHandler):
    timeout = 60  # a connection that says nothing for this long is closed; it does not limit how long an answer takes
    protocol_version = "HTTP/1.1"  # a connection stays open for the next request: a new TLS handshake is work for a Pi
    wbufsize = 65536  # head and body in one packet
    disable_nagle_algorithm = True
    server_version = "spotify-dac-web"
    sys_version = ""

    def log_message(self, fmt, *args):
        sys.stderr.write(f"web {self.client_address[0]} {fmt % args}\n")

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def _dispatch(self, method):
        self._unread = bool(self.headers.get("Content-Length", "0") != "0" or self.headers.get("Transfer-Encoding"))
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            if method != "GET":
                return self._json(405, {"ok": False, "error": "method not allowed"})
            return self._static(path)
        handler = ROUTES.get((method, path))
        if handler is None and (method, path) != EVENTS:
            return self._json(404, {"ok": False, "error": "no such endpoint"})
        length, one_of_two = 0, False
        try:
            length = length_of(self.headers, BIG_BODIES.get((method, path), MAX_BODY))
            req = Request(method, path, self.headers, self._body(length) if length <= MAX_BODY else b"")
            req.query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            check_host(req)
            if events.feed.closed:  # a page that hears that the box goes must not get one more answer, as if it was back
                raise ApiError(503, "the app is stopping")
            if method != "GET":
                check_origin(req)
            if (method, path) not in PUBLIC and not auth.is_authorized(req):
                raise ApiError(401, "sign in first")
            if self._unread:  # a big one, and only now it is known that somebody may send it
                if length > MAX_STATIONS_BODY:
                    one_of_two = FILE_BODIES.acquire(blocking=False)
                    if not one_of_two:
                        raise ApiError(503, "The box is looking at another backup. Try again in a minute.")
                req.body = self._body(length)
            for prefix, feature, label in (("/api/spotify/", "spotify", "Spotify"), ("/api/radio/", "radio", "Radio")):
                if path.startswith(prefix) and not feature_on(feature):
                    raise ApiError(404, f"{label} is turned off on this device")
            if (method, path) == EVENTS:
                return self._events(req)
            try:
                result = handler(req)
            finally:
                if method != "GET":  # also after an error: a part of it may be done
                    events.feed.ring_all(status=path in STARTS_SERVICES)
            status_code, data = result[0], result[1]
            extra = result[2] if len(result) > 2 else {}
            self._json(status_code, {"ok": True, "data": data}, extra)
        except ApiError as err:
            if self._unread and length and err.status != 408:  # length: 0 for one that is too long
                self._skip(length)
            self._json(err.status, {"ok": False, "error": err.message})
        except Exception:  # keep the server up; details go to the journal only
            traceback.print_exc()
            self._json(500, {"ok": False, "error": "internal error, see the journal"})
        finally:
            if one_of_two:
                FILE_BODIES.release()

    def _events(self, req):
        """Tells an open page the changes, until it leaves."""
        with events.feed.listener() as listener:
            self.send_response(200)
            self._common_headers()
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")  # the answer has no length: it ends with the connection
            self.end_headers()
            try:
                self.wfile.flush()
                listener.serve(self.connection, self.connection.sendall, lambda: auth.is_authorized(req))
            except OSError:
                pass  # the page is gone
            except Exception:  # the answer has begun, so there is no other one
                traceback.print_exc()

    def _parts(self, length):
        """The body in pieces, all of it in BODY_SECONDS: one that sends a byte now and then must not keep a place for hours."""
        end, wait = time.monotonic() + BODY_SECONDS, self.connection.gettimeout()
        try:
            while length:
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                self.connection.settimeout(left)
                part = self.rfile.read1(min(length, 65536))
                if not part:
                    raise ApiError(400, "the body ended too early")
                length -= len(part)
                yield part
        except (TimeoutError, socket.timeout):  # two different errors before Python 3.10
            raise ApiError(408, "This took too long. Try again.")
        finally:
            self.connection.settimeout(wait)
        self._unread = False

    def _body(self, length):
        return b"".join(self._parts(length))

    def _skip(self, length):
        """A body that is refused, without keeping it: a browser that is still sending does not read the answer."""
        try:
            for _ in self._parts(length):
                pass
        except ApiError:
            pass  # the connection is closed after the answer

    def _json(self, code, payload, extra_headers=None):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self._common_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def _static(self, url_path):
        if url_path in OLD_PAGES:
            self.send_response(302)
            self._common_headers()
            self.send_header("Location", "/?page=" + OLD_PAGES[url_path])
            self.send_header("Content-Length", "0")
            return self.end_headers()
        rel = url_path.lstrip("/") or "index.html"
        target = (STATIC / rel).resolve()
        if STATIC.resolve() not in target.parents and target != STATIC.resolve():
            return self._json(404, {"ok": False, "error": "not found"})
        if not target.is_file():
            return self._json(404, {"ok": False, "error": "not found"})
        data = target.read_bytes()
        self.send_response(200)
        self._common_headers()
        self.send_header("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        # after an update the browser must not mix old and new files; station logos do not change
        self.send_header("Cache-Control", "max-age=86400" if rel.startswith("logos/") else "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _common_headers(self):
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        if self._unread:  # what is left of this request would be read as the next one
            self.send_header("Connection", "close")


class WebServer(ThreadingHTTPServer):
    """HTTPS with the TLS handshake in the thread of each connection, not in the loop that accepts them.

    A browser opens many connections at once, and some that say nothing for a long time. In the loop, one silent
    connection stops the whole server; with the default queue of 5, a page can come without its stylesheet.
    """
    request_queue_size = 128
    daemon_threads = True

    def __init__(self, address, handler, tls=None):
        super().__init__(address, handler)
        self.tls = tls

    def process_request_thread(self, request, client_address):
        if self.tls:
            try:
                request.settimeout(HANDSHAKE_SECONDS)
                request = self.tls.wrap_socket(request, server_side=True)
            except OSError:  # it said nothing, left, or did not accept the certificate
                return self.shutdown_request(request)
        super().process_request_thread(request, client_address)

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], OSError):
            return  # the browser closed the connection; not worth a traceback in the journal
        super().handle_error(request, client_address)


def say_ready():
    """To systemd (Type=notify): from now on the app answers. Until then its service is "activating"."""
    address = os.environ.pop("NOTIFY_SOCKET", "")
    if not address:
        return  # not started by systemd
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
            notify.connect("\0" + address[1:] if address.startswith("@") else address)
            notify.send(b"READY=1")
    except OSError as err:
        print(f"systemd was not told that the app is ready: {err}", flush=True)


def serve(httpd):
    """Until systemd stops the service."""
    signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(0))  # so that "finally" runs
    # in a thread: a signal may come in the middle of anything, also of what holds the lock of the feed
    signal.signal(signal.SIGUSR1, lambda number, frame: threading.Thread(target=leaving.tell, daemon=True).start())
    leaving.tell()
    player.start()
    try:
        say_ready()  # the socket is open already: who comes now is answered in a moment
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        events.feed.close(leaving.why)
        player.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--cert", default="/etc/spotify-dac/web/cert.pem")
    parser.add_argument("--key", default="/etc/spotify-dac/web/key.pem")
    parser.add_argument("--http", action="store_true", help="development only: serve plain HTTP")
    parser.add_argument("--check", action="store_true", help="only see whether this version can start (the installer asks)")
    args = parser.parse_args()
    if args.check:  # every module is loaded by now
        sys.exit(None if (STATIC / "index.html").is_file() else "the pages are missing")

    context = None
    if not args.http:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            context.load_cert_chain(args.cert, args.key)
        except OSError as err:
            sys.exit(f"cannot load the certificate ({err}); run the installer or use --http for development")
    httpd = WebServer((args.host, args.port), Handler, context)
    if not args.http:
        captive.start(args.port)
    scheme = "http" if args.http else "https"
    print(f"spotify-dac web on {scheme}://{args.host}:{args.port}", flush=True)
    serve(httpd)


if __name__ == "__main__":
    main()
