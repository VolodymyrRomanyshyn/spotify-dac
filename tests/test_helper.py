"""The helper that runs as root (dac/helper), its socket, and what keeps others from using it. No Pi needed."""
import contextlib
import io
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")

from dac import files, helper, paths, settings, system, takeover  # noqa: E402
from dac.api import auth, common  # noqa: E402
from dac.helper import actions  # noqa: E402
from dac.helper import server  # noqa: E402
from dac.setup import record  # noqa: E402
from dac.system import ApiError  # noqa: E402


def request(method="POST", **headers):
    return common.Request(method, "/api/x", headers, b"{}")


class SocketTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/tmp")  # the path of a socket must be short
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "helper/socket"
        for target, name, value in ((paths, "HELPER_SOCKET", self.path), (helper, "CONNECT_SECONDS", 0.3)):
            patch = unittest.mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.out = io.StringIO()
        for redirect in (contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.out)):
            redirect.__enter__()
            self.addCleanup(redirect.__exit__, None, None, None)

    def serve(self, **more):
        patch = unittest.mock.patch.dict(actions.ACTIONS, more)
        patch.start()
        self.addCleanup(patch.stop)
        httpd = server.Server(str(self.path), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

    def refused(self, action, **values):
        with self.assertRaises(ApiError) as error:
            helper.call(action, **values)
        return error.exception.status, error.exception.message

    def test_question_and_answer(self):
        self.serve(echo=lambda text: {"text": text})
        self.assertEqual(helper.call("echo", text="Zażółć\n\"'"), {"text": "Zażółć\n\"'"})

    def test_an_error_arrives_as_it_was_raised(self):
        def refuse():
            raise ApiError(409, "Not now")

        def break_down():
            raise RuntimeError("a secret detail")
        self.serve(refuse=refuse, break_down=break_down)
        self.assertEqual(self.refused("refuse"), (409, "Not now"))
        self.assertEqual(self.refused("break_down"), (500, "internal error, see the journal"))
        self.assertIn("a secret detail", self.out.getvalue())

    def test_only_what_is_in_the_list(self):
        self.serve()
        for action in ("run", "do", "__class__", "", "save_settings\n"):
            self.assertEqual(self.refused(action)[0], 400, action)
        self.assertEqual(self.refused("throttled", command="reboot")[0], 400)
        self.assertEqual(self.refused("network_save", command="reboot")[0], 400)
        self.assertEqual(self.refused("network_save", name="Home")[0], 400)  # the password is missing

    def test_a_question_that_is_none(self):
        self.serve()
        for line in (b"\n", b"[]\n", b"{}\n", b'{"action": 5, "values": {}}\n', b'{"action": "throttled", "values": []}\n', b"\xff\xfe\n", b'"' * 100 + b"\n"):
            with socket.socket(socket.AF_UNIX) as link:
                link.connect(str(self.path))
                link.sendall(line)
                with link.makefile("rb") as reader:
                    answer = json.loads(reader.readline())
            self.assertEqual((answer["ok"], answer["status"]), (False, 400), line)

    def test_nobody_else_can_open_it(self):
        self.serve()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o660)

    def test_a_helper_that_is_restarted_is_waited_for(self):
        with unittest.mock.patch.object(helper, "CONNECT_SECONDS", 5):
            threading.Timer(0.3, self.serve, kwargs={"echo": lambda: 1}).start()
            self.assertEqual(helper.call("echo"), 1)

    def test_a_helper_that_is_gone(self):
        started = time.monotonic()
        self.assertEqual(self.refused("throttled"), (503, helper.GONE))
        self.assertLess(time.monotonic() - started, 2)
        with socket.socket(socket.AF_UNIX) as listener:  # it ends in the middle of an answer
            self.path.parent.mkdir(exist_ok=True)
            listener.bind(str(self.path))
            listener.listen()
            threading.Thread(target=lambda: listener.accept()[0].close(), daemon=True).start()
            self.assertEqual(self.refused("throttled"), (503, helper.GONE))


class ProgramTests(unittest.TestCase):
    """bin/dac-helper itself, on a box in a temporary folder."""

    def test_it_answers_watches_and_ends(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            root = Path(folder)
            (root / "etc/spotify-dac").mkdir(parents=True)
            (root / "etc/spotify-dac/config").write_text('DEVICE_NAME="Box"\nHOTSPOT_ENABLED="yes"\n')
            for name in ("web.json", "web/key.pem"):  # as a version from before the helper writes them
                path = root / "etc/spotify-dac" / name
                path.parent.mkdir(exist_ok=True)
                path.touch(0o600)
            env = {**os.environ, "SPOTIFY_DAC_ROOT": folder, "PATH": f"{ROOT / 'tests/fakebox/bin'}{os.pathsep}{os.environ['PATH']}"}
            process = subprocess.Popen([sys.executable, "-B", str(ROOT / "bin/dac-helper")], env=env)
            try:
                with unittest.mock.patch.object(paths, "HELPER_SOCKET", root / "run/spotify-dac-helper/socket"):
                    network = helper.call("network")
                    self.assertEqual((network["mode"], network["current"], network["hotspot"]["allowed"]), ("wifi", "Home", True))
                    self.assertEqual(len(network["nearby"]), 3)
                    self.assertEqual([stat.S_IMODE((root / "etc/spotify-dac" / name).stat().st_mode) for name in ("web.json", "web/key.pem")], [0o640] * 2)
                process.terminate()
                self.assertEqual(process.wait(5), 0)
            finally:
                process.kill()
                process.wait()


class ActionTests(unittest.TestCase):
    """The web interface may be in the hands of somebody else: what can it ask for?"""

    def refused(self, action, **values):
        with unittest.mock.patch.object(settings, "write", side_effect=AssertionError("it was saved")), \
                unittest.mock.patch.object(actions, "systemctl", side_effect=AssertionError("it was done")), self.assertRaises(ApiError) as error:
            actions.do(action, values)
        return error.exception.status

    def test_only_settings_of_the_app(self):
        shown = {"save_settings": "config", "save_hardware": "hardware"}
        for action, screen in shown.items():
            for key, setting in settings.SETTINGS.items():
                if setting.screen != screen:
                    self.assertEqual(self.refused(action, changes={key: setting.default or "x"}), 400, key)
        # root installs what is in this folder, and the wrong pin switches the box off
        for key in ("SOURCE_DIR", "POWER_EN_PIN", "GPIO_CHIP", "UPDATE_TRIGGER", "PATH", "LD_PRELOAD"):
            self.assertEqual(self.refused("save_settings", changes={key: "/tmp"}), 400, key)

    def test_values_of_another_kind(self):
        for changes in (None, [], "DEVICE_NAME", {"DEVICE_NAME": None}, {"DEVICE_NAME": ["a"]}, {"DEFAULT_VOLUME": 30}, {"DEVICE_NAME": "a\nSOURCE_DIR=\"/tmp\""}):
            self.assertEqual(self.refused("save_settings", changes=changes), 400, changes)
        self.assertEqual(self.refused("save_settings", changes={}, api_key=5), 400)
        self.assertEqual(self.refused("save_settings", changes={}, api_key='x"\nLD_PRELOAD="/tmp/x'), 400)
        self.assertEqual(self.refused("save_stations", items={"id": "x"}), 400)
        self.assertEqual(self.refused("airplay", on="yes"), 400)
        self.assertEqual(self.refused("hotspot", on=1), 400)
        for name in (None, 5, ["Home"], {"a": 1}, "", "x" * 33, "a\0b"):
            for action, more in (("network_save", {"password": "long-enough"}), ("network_forget", {}), ("network_switch", {}), ("network_move", {"direction": "up"})):
                with unittest.mock.patch.object(actions.wifi, "backend", unittest.mock.Mock(saved={"Home": "x"})):
                    self.assertIn(self.refused(action, name=name, **more), (400, 404), (action, name))

    def test_airplay_only_when_it_is_allowed(self):
        with unittest.mock.patch.object(settings, "is_on", return_value=False):
            self.assertEqual(self.refused("airplay", on=True), 409)

    def test_airplay_that_does_not_start(self):
        with unittest.mock.patch.object(settings, "is_on", return_value=True), \
                unittest.mock.patch.object(actions, "systemctl", return_value=(False, "no such unit")), self.assertRaises(ApiError) as error:
            actions.do("airplay", {"on": True})
        self.assertEqual(error.exception.message, "AirPlay did not start: no such unit")


class WebsiteTests(unittest.TestCase):
    """What another website can make the browser of the user do."""

    def allowed(self, check, req):
        try:
            check(req)
            return True
        except ApiError as err:
            self.assertEqual(err.status, 403)
            return False

    def test_a_change_from_another_website(self):
        for origin, right in (("https://box.local:8443", True), ("https://BOX.local:8443", True), (None, True), ("https://bad.example", False),
                              ("https://box.local", False), ("https://box.local:8443.bad.example", False), ("null", False), ("", False), ("https://[", False), ("https://", False)):
            headers = {"Host": "box.local:8443", **({} if origin is None else {"Origin": origin})}
            self.assertEqual(self.allowed(common.check_origin, request(**headers)), right, origin)

    def test_a_website_that_takes_the_address_of_the_box(self):
        with unittest.mock.patch.object(common.socket, "gethostname", return_value="My-Box"):
            for host, right in (("my-box:8443", True), ("my-box.local:8443", True), ("MY-BOX.fritz.box", True), ("my-box-2.local", True),
                                ("192.168.1.20:8443", True), ("[fe80::1]:8443", True), ("localhost:8443", True), ("127.0.0.1", True), ("localhost.bad.example", False),
                                ("bad.example:8443", False), ("not-my-box.local", False), ("my-box2.local", False), ("192.168.1.20.bad.example", False), ("[", False),
                                ("", False)):
                self.assertEqual(self.allowed(common.check_host, request(Host=host)), right, host)


class PasswordFileTests(unittest.TestCase):
    def test_a_file_that_cannot_be_read_does_not_open_the_box(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            path = Path(folder) / "web.json"
            with unittest.mock.patch.object(auth, "AUTH_FILE", path):
                self.assertTrue(auth.is_authorized(request()))  # no file: no password was ever set
                for text in ("", "{", "[]", "5"):
                    path.write_text(text)
                    self.assertFalse(auth.is_authorized(request()), text)
                    with self.assertRaises(ApiError) as error:
                        auth.login(request())
                    self.assertEqual(error.exception.status, 503)
                with unittest.mock.patch.object(Path, "read_text", side_effect=PermissionError("no")):
                    self.assertFalse(auth.is_authorized(request()))


class RootTests(unittest.TestCase):
    """The web interface is not root, and nothing that is root trusts what it writes."""

    UNITS = {path.stem: path.read_text() for path in (ROOT / "files/systemd").glob("*.service")}

    def test_the_web_interface_is_not_root(self):
        unit = self.UNITS["spotify-dac-web"]
        self.assertRegex(unit, r"(?m)^User=soloist$")
        self.assertRegex(unit, r"(?m)^NoNewPrivileges=yes$")
        self.assertNotRegex(unit, r"(?m)^Exec\w+=[+!-]*[+!]")
        self.assertRegex(unit, r"(?m)^RuntimeDirectoryPreserve=yes$")  # a restart must not forget what plays
        self.assertEqual(paths.APP_RUN, paths.RUN / re.search(r"^RuntimeDirectory=(.*)$", unit, re.M).group(1))
        self.assertEqual(paths.APP_STATE, paths.real("/var/lib") / re.search(r"^StateDirectory=(.*)$", unit, re.M).group(1))

    def test_no_service_takes_its_environment_from_the_web_interface(self):
        """The lines with "+" run as root: LD_PRELOAD in such a file would be a way to become root."""
        for name, text in self.UNITS.items():
            for path in re.findall(r"^EnvironmentFile=-?(.*)$", text, re.M):
                self.assertTrue(path.startswith("/etc/spotify-dac/"), f"{name}: {path}")

    def test_an_update_of_soloist_takes_no_orders_from_its_user(self):
        """systemd starts it as root, with the home folder of the user "soloist"."""
        text = (ROOT / "bin/dac-update").read_text()
        self.assertLess(text.index("export HOME=/root"), text.index("CONFIG="))
        self.assertEqual(re.findall(r"\bcurl (\S+)", re.sub(r"(?m)^\s*#.*", "", text)), ["--disable"])  # it must be the first option

    def test_nobody_else_can_hold_a_lock(self):
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(paths, "LOCK", Path(folder) / "lock"), \
                unittest.mock.patch.object(paths, "CONF", Path(folder)), unittest.mock.patch.object(paths, "CONFIG", Path(folder) / "config"):
            for path, lock in ((paths.LOCK, record.take), (Path(folder) / "config.lock", files.settings_lock)):
                path.touch(0o644)
                with lock():
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_the_key_is_not_in_a_command_line(self):
        for name, text in self.UNITS.items():
            self.assertNotIn("--api-key", text, name)

    def test_only_the_helper_changes_services(self):
        """Something that calls these in the web interface would only find out on a box that it may not."""
        root_only = {"dac/apply.py", "dac/network.py", "dac/updates.py", "dac/soloist.py", "dac/system.py", "dac/cli.py"}
        for path in (ROOT / "dac").rglob("*.py"):
            name = str(path.relative_to(ROOT))
            if name in root_only or name.startswith(("dac/helper/", "dac/setup/")):
                continue
            self.assertNotRegex(path.read_text(), r"systemd-run|\bsystemctl\(|\"nmcli\"|runuser|apply\.save|settings\.(save|write)", name)

    def test_a_program_in_the_sound_session(self):
        with unittest.mock.patch.object(system, "session_folder", return_value=Path("/run/user/999")):
            for uid, start in ((0, ["runuser", "-u", "soloist", "--", "env"]), (999, ["env"])):
                with unittest.mock.patch.object(system.os, "geteuid", return_value=uid):
                    self.assertEqual(system.in_session("pactl"), [*start, "XDG_RUNTIME_DIR=/run/user/999", "pactl"])


class TakeoverTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.old, self.new = {}, {}
        for name in ("volume", "radio", "mark"):
            self.old[name], self.new[name] = self.dir / f"old-{name}", self.dir / f"new/{name}"
        for name, value in (("MOVED", tuple((self.old[n], self.new[n]) for n in self.old)), ("OLD_MARK", self.old["mark"]), ("MARK", self.new["mark"]),
                            ("OLD_LEVEL", self.dir / "old-level")):
            patch = unittest.mock.patch.object(takeover, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.old["volume"].write_text('{"percent": 40}')
        self.old["radio"].write_text('{"station": "rock"}')

    def taken(self):
        return {name for name, path in self.new.items() if path.exists()}

    def test_after_an_update_the_level_and_the_station_stay(self):
        self.old["mark"].touch()
        takeover.take()
        self.assertEqual(self.taken(), {"volume", "radio", "mark"})
        self.new["radio"].unlink()  # the user stops it, and the web interface starts again
        takeover.take()
        self.assertNotIn("radio", self.taken())

    def test_the_version_before_ran_again(self):
        """It came back without give_back(), for example from a backup."""
        self.old["mark"].touch()
        takeover.take()
        self.old["volume"].write_text('{"percent": 55}')
        self.old["radio"].unlink()
        later = time.time() + 5
        os.utime(self.old["volume"], (later, later))
        takeover.take()
        self.assertEqual((self.new["volume"].read_text(), self.taken()), ('{"percent": 55}', {"volume", "mark"}))

    def test_what_the_web_interface_wrote_can_be_anything(self):
        self.new["radio"].parent.mkdir()
        for radio in ("[" * 60000, '{"station": "x"}', '{"station": "x", "url": "u", "addresses": [1]}', "5"):
            self.new["radio"].write_text(radio)
            takeover.give_back()
            self.assertFalse(self.old["radio"].exists(), radio[:50])
        self.new["radio"].write_text('{"station": "x", "url": "u", "addresses": ["u"], "more": 1}')
        takeover.give_back()
        self.assertEqual(json.loads(self.old["radio"].read_text()), {"station": "x", "url": "u", "addresses": ["u"]})

    def test_files_of_another_time_are_left_alone(self):
        takeover.take()  # the version before has not run since the start of the box
        self.assertEqual(self.taken(), set())


if __name__ == "__main__":
    unittest.main()
