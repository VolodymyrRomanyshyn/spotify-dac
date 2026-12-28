"""Port 80: the Wi-Fi setup page for guests of the hotspot, and the short address of the app for everybody else.

Two servers that share only the port. The system gives each connection to the one with the more exact address.

CaptiveServer, at the address of the hotspot, serves the Wi-Fi page and its files, and the Wi-Fi API routes, without a login: the
hotspot password protects the link, and nobody else is answered. Any other address gets a redirect to the Wi-Fi page, so a phone that
joins the hotspot opens the page by itself. It listens all the time, at an address that the box has only while its hotspot is on. So
nothing has to start and stop it.

ShortAddressServer, at every other address, sends http://kitchen.local to https://kitchen.local:8443. It can do nothing else: the
setup page and the Wi-Fi routes have no login, so the home network must not get them here.
"""
import ipaddress
import json
import mimetypes
import socket
import socketserver
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import wifi
from .common import MAX_BODY, ApiError, Request, check_origin, host_of, is_own_name, length_of

STATIC = Path(__file__).resolve().parents[2] / "web" / "static"
HOTSPOT_ADDRESS = "10.42.0.1"
SETUP_PAGE = "/network.html"
SETUP_FILES = {"/network.html", "/network.js", "/style.css", "/common.js"}
HOTSPOT_NETWORK = ipaddress.ip_network("10.42.0.0/24")
API_ROUTES = wifi.ROUTES
IP_FREEBIND = 15  # Linux: listen at an address that the box does not have yet


def decide(method, path):
    """What to answer on port 80. Returns ("file", path), ("api", None) or ("redirect", url)."""
    if method == "GET" and path in SETUP_FILES:
        return ("file", path)
    if (method, path) in API_ROUTES:
        return ("api", None)
    return ("redirect", "http://" + HOTSPOT_ADDRESS + SETUP_PAGE)


class CaptiveHandler(BaseHTTPRequestHandler):
    server_version = "dac-captive"
    timeout = 60

    def log_message(self, fmt, *args):  # keep the journal quiet; errors are printed where they happen
        pass

    def _send(self, code, body, content_type, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, payload):
        self._send(code, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def _dispatch(self, method):
        if ipaddress.ip_address(self.client_address[0]) not in self.server.guests:
            return self._send(403, b"", "text/plain")  # somebody in another network of the box, who has not given a password
        path = urlsplit(self.path).path
        kind, target = decide(method, path)
        # Every name leads here. A page of another website that is still open on the phone would otherwise be "the setup page itself".
        if kind == "api" and host_of(self.headers.get("Host")) != self.connection.getsockname()[0]:
            return self._json(403, {"ok": False, "error": f"Open http://{HOTSPOT_ADDRESS}"})
        if kind == "redirect":
            return self._send(302, b"", "text/plain", {"Location": target})
        if kind == "file":
            data = (STATIC / target.lstrip("/")).read_bytes()
            return self._send(200, data, mimetypes.guess_type(target)[0] or "application/octet-stream")
        try:
            length = length_of(self.headers, MAX_BODY)
            body = self.rfile.read(length) if length else b""
            req = Request(method, path, self.headers, body)
            check_origin(req)
            # the box does not take the hotspot away from a page in use. Loading the page does not count: every name leads here,
            # so a phone that only looks for the internet gets it again and again, and the box would never look for its network.
            req.setup_page = True
            result = API_ROUTES[(method, path)](req)
            self._json(result[0], {"ok": True, "data": result[1]})
        except ApiError as err:
            self._json(err.status, {"ok": False, "error": err.message})
        except Exception:
            traceback.print_exc()
            self._json(500, {"ok": False, "error": "internal error, see the journal"})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")


def app_address(asked, number, port):
    """Where the short address leads. asked: the "Host" of the request, which anybody can invent: only the own name is taken from it.
    number: the address of the box that this connection has reached; it is right for everything else."""
    host = host_of(asked)
    if not is_own_name(host.removesuffix(".local")):
        host = number
    return f"https://{host}:{port}/"


class ShortAddressHandler(BaseHTTPRequestHandler):
    server_version = "dac"
    sys_version = ""
    timeout = 15

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self.send_response(302)  # not 301: a browser remembers that one, and the port or the name may change
        self.send_header("Location", app_address(self.headers.get("Host"), self.connection.getsockname()[0], self.server.app_port))
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    do_HEAD = do_GET


class Port80(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)  # both servers have this port
        try:
            self.socket.setsockopt(socket.IPPROTO_IP, IP_FREEBIND, 1)
        except OSError:
            pass  # no Linux
        socketserver.TCPServer.server_bind(self)  # that of HTTPServer asks the DNS for the name of the address, and may wait for long

    def server_activate(self):
        super().server_activate()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):  # the browser closed the connection; not worth a traceback in the journal
            super().handle_error(request, client_address)


class CaptiveServer(Port80):
    def __init__(self, port=80, host=HOTSPOT_ADDRESS, guests=HOTSPOT_NETWORK):
        self.guests = guests
        super().__init__((host, port), CaptiveHandler)


class ShortAddressServer(Port80):
    def __init__(self, app_port, port=80, host="0.0.0.0"):
        self.app_port = app_port
        super().__init__((host, port), ShortAddressHandler)


def start(app_port):
    """In a thread, until it works: the app itself does not wait for it. The hotspot comes first, because it is the more important one."""
    def both():
        _start(CaptiveServer, "the setup page of the hotspot")
        _start(lambda: ShortAddressServer(app_port), "the short address of the app")
    threading.Thread(target=both, daemon=True).start()


def _start(server, what, wait=30):
    told = False
    while True:
        try:
            return server()
        except OSError as err:
            if not told:
                print(f"{what} is not there yet: {err}", flush=True)
                told = True
            time.sleep(wait)
