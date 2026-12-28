"""Tests for what the app asks from the web server: /api/device, the addresses of the old pages, and its connections."""
import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
sys.path.insert(0, str(WEB.parent))
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")

from dac import server  # noqa: E402
from dac.api import config  # noqa: E402


class DeviceTests(unittest.TestCase):
    def test_password_and_version(self):
        for use_password in (True, False):
            with unittest.mock.patch.object(config.auth, "settings", lambda: {"use_password": use_password}):
                data = config.get_device(None)[1]
            self.assertIs(data["password"], use_password)
            self.assertEqual(data["version"], config.FILES_VERSION)

    def test_the_version_follows_the_files(self):
        self.assertEqual(config._files_version(), config.FILES_VERSION)
        with unittest.mock.patch.object(config, "STATIC", WEB.parent / "dac" / "api"):
            self.assertNotEqual(config._files_version(), config.FILES_VERSION)


class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Quiet(server.Handler):
            def log_message(self, *args):
                pass
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _get(self, path):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", path)
        response = connection.getresponse()
        return response, response.read()

    def test_old_pages_open_the_app(self):
        for page in ("radio", "status", "settings", "network"):
            response, _ = self._get(f"/{page}.html")
            self.assertEqual(response.status, 302)
            self.assertEqual(response.getheader("Location"), f"/?page={page}")

    def test_the_app_and_every_file_it_names(self):
        response, body = self._get("/")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Cache-Control"), "no-cache")
        text = body.decode("utf-8")
        files = [part.split('"')[0] for mark in ('src="', 'href="') for part in text.split(mark)[1:]]
        self.assertTrue(files)
        for name in files:
            self.assertEqual(self._get("/" + name.lstrip("/"))[0].status, 200, name)

    def test_logos_are_kept_by_the_browser(self):
        logo = next((WEB / "static" / "logos").iterdir())
        response, _ = self._get(f"/logos/{logo.name}")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Cache-Control"), "max-age=86400")

    def test_the_player_needs_the_password(self):
        with unittest.mock.patch.object(server.auth, "settings", lambda: {"use_password": True, "password": "x"}):
            response, body = self._get("/api/now")
        self.assertEqual(response.status, 401)
        self.assertFalse(json.loads(body)["ok"])


    def test_a_big_body_only_after_the_sign_in(self):
        """It is not kept, but read to its end: else the browser does not get the answer."""
        kept, body, path = [], b"x" * 900_000, "/api/setup/file/look"
        real = server.Handler._body
        with unittest.mock.patch.object(server.auth, "settings", lambda: {"use_password": True, "password": "x"}), \
                unittest.mock.patch.object(server.Handler, "_body", lambda handler, length: kept.append(length) or real(handler, length)):
            self.assertEqual(self._post(path, body), 401)
        self.assertEqual(kept, [])
        self.assertEqual(self._post(path, body), 400)  # no password of the app: it is read, and is no JSON
        with server.FILE_BODIES, server.FILE_BODIES:
            self.assertEqual(self._post(path, body), 503)
        self.assertEqual(self._post(path, body), 400)

    def test_a_slow_body_does_not_keep_its_place(self):
        with unittest.mock.patch.object(server, "BODY_SECONDS", 0.5), \
                socket.create_connection(self.httpd.server_address, timeout=5) as link:
            link.sendall(b"POST /api/setup/file/look HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 900000\r\n\r\n")
            start = time.monotonic()
            try:
                while time.monotonic() - start < 4:
                    link.sendall(b"x")
                    time.sleep(0.002)
            except OSError:
                pass
            self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(self._post("/api/setup/file/look", b"x" * 900_000), 400)  # both places are free

    def test_a_body_that_does_not_come_gets_an_answer(self):
        with unittest.mock.patch.object(server, "BODY_SECONDS", 0.5), \
                socket.create_connection(self.httpd.server_address, timeout=5) as link:
            link.sendall(b"POST /api/setup/file/look HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 900000\r\n\r\nxx")
            self.assertIn(b" 408 ", link.recv(65536).split(b"\r\n")[0])

    def _post(self, path, body):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        self.addCleanup(connection.close)
        connection.request("POST", path, body)
        return connection.getresponse().status

    def test_one_connection_for_many_requests(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        self.addCleanup(connection.close)
        connection.connect()
        first = connection.sock
        for method, path, body, status in (("GET", "/", None, 200), ("GET", "/api/device", None, 200), ("GET", "/none", None, 404),
                                           ("GET", "/radio.html", None, 302), ("POST", "/api/login", b"{}", 200), ("GET", "/style.css", None, 200)):
            connection.request(method, path, body)
            response = connection.getresponse()
            response.read()
            self.assertEqual((response.status, connection.sock is first), (status, True), path)

    def test_a_body_that_was_not_read_is_not_the_next_request(self):
        inner = b"GET /style.css HTTP/1.1\r\nHost: x\r\n\r\n"
        length = b"Content-Length: %d\r\n" % len(inner)
        for start, status in ((b"POST /api/none HTTP/1.1\r\n" + length, b"404"), (b"POST / HTTP/1.1\r\n" + length, b"405"),
                              (b"GET /none HTTP/1.1\r\n" + length, b"404"),
                              (b"POST /api/login HTTP/1.1\r\nTransfer-Encoding: chunked\r\n", b"400"),
                              (b"POST /api/login HTTP/1.1\r\nContent-Length: 99999\r\n", b"413"),
                              (b"POST /api/login HTTP/1.1\r\nContent-Length: -5\r\n", b"400"),
                              (b"POST /api/login HTTP/1.1\r\nContent-Length: 1_0\r\n", b"400")):
            with self.subTest(start), socket.create_connection(self.httpd.server_address, timeout=5) as link:
                link.sendall(start + b"Host: x\r\n\r\n" + inner)
                answer = b""
                try:
                    for part in iter(lambda: link.recv(65536), b""):
                        answer += part
                except ConnectionResetError:  # it closed with our bytes unread
                    pass
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)
                self.assertEqual(answer.split()[1], status)


@unittest.skipUnless(shutil.which("openssl"), "needs openssl for a test certificate")
class ConnectionTests(unittest.TestCase):
    """A browser opens many connections at once, and some that say nothing. No request may wait for those."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cert, key = folder.name + "/cert.pem", folder.name + "/key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=test",
                        "-keyout", key, "-out", cert], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)

        class Quiet(server.Handler):
            def log_message(self, *args):
                pass
        cls.httpd = server.WebServer(("127.0.0.1", 0), Quiet, context)
        cls.address = cls.httpd.server_address
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.httpd.server_close)
        cls.addClassCleanup(cls.httpd.shutdown)
        cls.client = ssl.create_default_context(cafile=cert)
        cls.client.check_hostname = False

    def _get(self, path):
        connection = http.client.HTTPSConnection(*self.address, timeout=5, context=self.client)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            response.read()
            return response.status
        finally:
            connection.close()

    def test_silent_connections_do_not_stop_the_server(self):
        silent = [socket.create_connection(self.address) for _ in range(8)]
        try:
            self.assertEqual(self._get("/style.css"), 200)
        finally:
            for connection in silent:
                connection.close()

    def test_all_files_of_the_page_at_once(self):
        paths = ["/" + path.name for path in (WEB / "static").glob("*.*") if path.suffix != ".html"] * 3
        with ThreadPoolExecutor(len(paths)) as pool:
            self.assertEqual(set(pool.map(self._get, paths)), {200})

    def test_a_client_that_speaks_no_tls_is_only_closed(self):
        with socket.create_connection(self.address, timeout=5) as plain:
            plain.sendall(b"GET / HTTP/1.1\r\n\r\n")
            try:
                while plain.recv(1024):
                    pass
            except ConnectionResetError:
                pass
        self.assertEqual(self._get("/"), 200)


if __name__ == "__main__":
    unittest.main()
