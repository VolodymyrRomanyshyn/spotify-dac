"""Tests for what the app asks from the web server: /api/now, /api/device, and the addresses of the old pages."""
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
import unittest
import unittest.mock
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
sys.path.insert(0, str(WEB.parent))
os.environ.setdefault("SPOTIFY_DAC_CONFIG", "/nonexistent/config-for-tests")

from dac import server  # noqa: E402
from dac.api import config, now  # noqa: E402
from dac.api.common import ApiError  # noqa: E402


def _answer(data):
    return lambda req: (200, data)


def _no_answer(req):
    raise ApiError(502, "Soloist is not reachable")


class NowTests(unittest.TestCase):
    """One answer for the player: a source that is off, or does not answer, must not break the others."""

    def _now(self, features, spotify):
        patches = (
            unittest.mock.patch.object(now, "feature_on", lambda name: name in features),
            unittest.mock.patch.object(now.spotify, "get_now", spotify),
            unittest.mock.patch.object(now.radio, "get_now", _answer({"playing": "rmf"})),
            unittest.mock.patch.object(now.airplay, "get_airplay", _answer({"active": False})),
            unittest.mock.patch.object(now.volume, "effective_level", lambda: 40),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        status, data = now.get_now(None)
        self.assertEqual(status, 200)
        return data

    def test_all_sources_and_the_volume(self):
        data = self._now({"spotify", "radio", "airplay"}, _answer({"status": "playing"}))
        self.assertEqual(data["spotify"], {"status": "playing"})
        self.assertEqual(data["radio"], {"playing": "rmf"})
        self.assertEqual(data["airplay"], {"active": False})
        self.assertEqual(data["volume"], 40)

    def test_a_source_that_does_not_answer_is_null(self):
        data = self._now({"spotify", "radio"}, _no_answer)
        self.assertIsNone(data["spotify"])
        self.assertTrue(data["features"]["spotify"])
        self.assertEqual(data["radio"], {"playing": "rmf"})

    def test_a_source_that_is_off_is_not_asked(self):
        asked = []
        data = self._now({"radio"}, lambda req: asked.append(1))
        self.assertEqual(asked, [])
        self.assertIsNone(data["spotify"])
        self.assertEqual(data["features"], {"spotify": False, "radio": True, "airplay": False})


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
