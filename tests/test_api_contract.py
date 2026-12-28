"""Every route the app uses, asked over the network from the real server on a fake box. See contract.py."""
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import contract  # noqa: E402


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.box = Path(tempfile.mkdtemp(prefix="fakebox-", dir="/tmp"))
        self.log = tempfile.TemporaryFile("w+")
        self.addCleanup(self.log.close)
        self.server = subprocess.Popen([sys.executable, str(HERE / "fakebox/launch.py"), str(self.box)],
                                       stdout=subprocess.PIPE, stderr=self.log, text=True, start_new_session=True)
        self.address = None
        self.addCleanup(self.stop)
        port = self.server.stdout.readline().strip()
        if not port:
            self.log.seek(0)
            self.fail("the server did not start:\n" + self.log.read())
        self.address = "http://127.0.0.1:" + port

    def stop(self):
        try:
            if self.address:
                contract.ask(self.address, "POST", "/api/radio/stop", timeout=5)  # ends the fake mpv
        except OSError:
            pass
        finally:
            for number in (signal.SIGTERM, signal.SIGKILL):  # the server, and every program it has started
                try:
                    os.killpg(self.server.pid, number)
                    self.server.wait(timeout=5)
                except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
                    pass
            self.server.stdout.close()
            shutil.rmtree(self.box, ignore_errors=True)

    def ask(self, method, path, body=None, **kwargs):
        if isinstance(body, dict) and body.get("mark") == "now":
            body = {**body, "mark": contract.ask(self.address, "GET", "/api/setup")[1].get("data", {}).get("mark", "")}
        if isinstance(body, dict) and body.get("file") == "now":
            made = contract.ask(self.address, "POST", "/api/setup/file", {"password": "long enough"})[1].get("data", {})
            body = {**body, "file": made.get("file", "")}
        return contract.ask(self.address, method, path, body, **kwargs)

    def check(self, method, path, body, status, shape):
        got, answer, headers = self.ask(method, path, body)
        self.assertEqual((got, answer.get("ok")), (status, True), answer)
        self.assertEqual(contract.differences(answer["data"], shape), [])
        self.assertEqual(headers["Cache-Control"], "no-store")
        return answer["data"]

    def test_reading(self):
        for path, shape in {**contract.GET, **contract.GET_SLOW}.items():
            with self.subTest(path):
                self.check("GET", path, None, 200, shape)

    def test_the_fake_box_fills_the_answers(self):
        """Empty lists and nulls would pass every check above without showing anything."""
        now = self.check("GET", "/api/now", None, 200, contract.GET["/api/now"])
        self.assertEqual((now["spotify"]["name"], now["spotify"]["artists"], now["volume"]), ("Song 0", ["Artist", "Guest"], 40))
        status = self.ask("GET", "/api/status")[1]["data"]
        self.assertEqual(status["dac"], {"cards": [{"index": 0, "name": "IQaudIODAC", "driver": "IQaudIODAC", "title": "IQaudIODAC"}],
                                         "streams": [{"card": "IQaudIODAC", "state": "RUNNING", "rate": 44100, "channels": 2, "format": "S32_LE"}],
                                         "hat": {"product": "Pi-DAC PRO", "maker": "IQaudIO Limited www.iqaudio.com"}})
        self.assertTrue(status["power"]["flags"] and status["services"] and status["last_update"] and status["soloist"]["api"]["logged_in"])
        network = self.ask("GET", "/api/network")[1]["data"]
        self.assertEqual((network["mode"], network["current"], network["saved"]), ("wifi", "Home", ["Home", "Office"]))
        self.assertEqual(len(network["nearby"]), 3)
        code = self.ask("GET", "/api/code/update")[1]["data"]
        self.assertEqual((code["update_available"], code["commits"]), (True, ["a newer version"]))
        self.assertEqual((code["subject"], code["repository"]), ("current", "https://github.com/example/spotify-dac"))
        for path in ("/api/spotify/queue", "/api/radio/stations", "/api/radio/catalog?q=rock"):
            self.assertTrue(next(iter(self.ask("GET", path)[1]["data"].values())), path)

    def test_changing(self):
        for method, path, body, status, shape in contract.CHANGES:
            with self.subTest(path, body=body):
                self.check(method, path, body, status, shape)

    def test_as_many_stations_as_are_allowed(self):
        """The app sends the whole list with every change. Through the web server, and through the helper."""
        found = json.loads((HERE.parent / "radio/catalog-rmfon.json").read_text(encoding="utf-8"))
        found = [{"id": f"s{n}", "name": f"Ż{n} " + item["name"][:50], "url": item["url"], "genre": item.get("description", ""),
                  "logo": item.get("logo", ""), "fallback": item.get("fallback", [])} for n, item in enumerate((found * 200)[:200])]
        got, answer, _ = self.ask("PUT", "/api/radio/stations", found)
        self.assertEqual((got, len(answer.get("data", {}).get("stations", []))), (200, 200), answer.get("error"))

    def test_changes_are_kept(self):
        self.ask("POST", "/api/volume", {"percent": 33})
        self.ask("POST", "/api/config", {"DEVICE_NAME": "New name"})
        self.ask("POST", "/api/spotify/jump", {"uid": "u2"})
        self.ask("POST", "/api/radio/play", {"id": "rock"})
        now = self.ask("GET", "/api/now")[1]["data"]
        self.assertEqual((now["volume"], now["radio"]["playing"]), (33, "rock"))
        self.assertEqual((now["spotify"]["name"], now["spotify"]["status"]), ("Song 2", "paused"))
        self.assertEqual(self.ask("GET", "/api/device")[1]["data"]["name"], "New name")

    def test_refusals_say_why(self):
        for method, path, body, status in contract.REFUSALS:
            with self.subTest(path, body=body):
                got, answer, _ = self.ask(method, path, body)
                self.assertEqual((got, answer["ok"]), (status, False), answer)
                self.assertTrue(answer["error"])

    def test_another_website_is_refused(self):
        for headers in ({"Origin": "https://bad.example"}, {"Host": "bad.example"}):
            request = urllib.request.Request(self.address + "/api/volume", data=b'{"percent": 90}', method="POST", headers=headers)
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request, timeout=10)
            self.assertEqual(error.exception.code, 403)
            error.exception.close()
        self.assertEqual(self.ask("GET", "/api/now")[1]["data"]["volume"], 40)
        request = urllib.request.Request(self.address + "/api/volume", data=b'{"percent": 35}', method="POST", headers={"Origin": self.address})
        urllib.request.urlopen(request, timeout=10).close()
        self.assertEqual(self.ask("GET", "/api/now")[1]["data"]["volume"], 35)

    def test_the_key_and_the_passwords_are_never_sent(self):
        text = json.dumps([self.ask("GET", path)[1] for path in contract.GET])
        for secret in ("test-key-1", "hot-spot-pass", "home-pass", "office-pass"):
            self.assertNotIn(secret, text)

    def use_password(self, stored):
        (self.box / "etc/web.json").write_text(json.dumps({"use_password": True, "password": stored}), encoding="utf-8")

    def test_with_a_password_everything_else_needs_the_sign_in(self):
        self.use_password("not a hash")
        for path in [*contract.GET, contract.EVENTS]:
            self.assertEqual(self.ask("GET", path)[0], 401, path)
        for method, path, body, _, _ in contract.CHANGES[1:]:
            self.assertEqual(self.ask(method, path, body)[0], 401, path)
        self.assertEqual(self.ask("POST", "/api/login", {"password": "not a hash"})[0], 401)

    @unittest.skipUnless(hasattr(hashlib, "scrypt"), "this Python has no scrypt (the Pi's has)")
    def test_sign_in_and_out(self):
        salt = b"0123456789abcdef"
        digest = hashlib.scrypt(b"right-one", salt=salt, n=16384, r=8, p=1, dklen=32)
        self.use_password(f"scrypt${salt.hex()}${digest.hex()}")
        self.assertEqual(self.ask("POST", "/api/login", {"password": "wrong"})[0], 401)
        status, _, headers = self.ask("POST", "/api/login", {"password": "right-one"})
        cookie = headers["Set-Cookie"]
        self.assertEqual(status, 200)
        for part in ("HttpOnly", "Secure", "SameSite=Strict"):
            self.assertIn(part, cookie)
        session = cookie.split(";")[0]
        self.assertEqual(self.ask("GET", "/api/now", cookie=session)[0], 200)
        self.ask("POST", "/api/logout", cookie=session)
        self.assertEqual(self.ask("GET", "/api/now", cookie=session)[0], 401)


class CoverageTests(unittest.TestCase):
    def test_the_list_has_every_address_the_app_asks(self):
        scripts = "".join(path.read_text(encoding="utf-8") for path in (HERE.parent / "web/static").glob("*.js"))
        asked = set(re.findall(r'"(/api/[a-z/-]+)', scripts))
        listed = {path.split("?")[0] for path in [*contract.GET, *contract.GET_SLOW, *(change[1] for change in contract.CHANGES)]}
        self.assertEqual(asked, listed | {contract.EVENTS})
        routes = {("GET", path) for path in [*contract.GET, *contract.GET_SLOW]} | {change[:2] for change in contract.CHANGES}
        self.assertEqual(len(routes), 50)


if __name__ == "__main__":
    unittest.main()
