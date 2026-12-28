"""What a connected screen shows above the login line. No Pi needed: python3 -m unittest discover -s tests -p test_console.py"""
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")
PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from dac import console, server  # noqa: E402
from dac.api import captive  # noqa: E402

SETTINGS = {"WEB_PORT": "9443", "DEVICE_NAME": "Living room"}


class Screen(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        run = Path(folder.name)
        self.issue, state = run / "issue.d/spotify-dac.issue", run / "state"
        self.numbers, self.name, self.reloads, self.app = ["192.168.1.20"], "kitchen", 0, ""
        for place, name, value in ((console, "ISSUE", self.issue), (console, "STATE", state), (console, "SETUP", state / "setup"),
                                   (console, "app_problem", lambda: self.app), (console, "numbers", lambda: self.numbers), (console, "_reload", self.reload),
                                   (console.settings, "current", lambda: SETTINGS), (console.socket, "gethostname", lambda: self.name),
                                   (console, "hotspot_name", lambda: "Kitchen of before")):
            patch = unittest.mock.patch.object(place, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def reload(self):
        self.reloads += 1

    def shown(self):
        return self.issue.read_text()

    def test_the_way_of_a_new_box(self):
        console.setting_up()
        self.assertIn(": being set up\n", self.shown())
        self.assertIn("https://kitchen.local:9443\n", self.shown())
        console.setting_up("There is no internet.")
        console.setting_up()  # the next try
        self.assertIn("There is no internet.", self.shown())
        console.look_again()  # the installer has started the app, and goes on with its checks
        self.assertIn(": not set up yet\n", self.shown())
        console.set_up()
        self.assertIn(": ready\n", self.shown())
        self.assertIn("    https://kitchen.local:9443\n    https://192.168.1.20:9443 ", self.shown())
        self.assertNotIn("internet", self.shown())

    def test_after_a_restart_of_the_box(self):
        self.app = None
        console.look_again()  # the network is there before the app
        self.assertIn(": starting\n", self.shown())
        self.app = ""
        console.look_again()
        self.assertIn(": ready\n", self.shown())

    def test_a_new_name_and_a_new_network(self):
        console.look_again()
        self.name, self.numbers = "bedroom.home", ["10.0.0.7", "172.17.0.1"]
        console.look_again()
        self.assertIn("https://bedroom.local:9443\n", self.shown())
        self.assertIn("https://10.0.0.7:9443 ", self.shown())
        self.assertNotRegex(self.shown(), "kitchen|192.168|172.17")

    def test_without_a_network(self):
        console.look_again()
        self.numbers = []
        console.look_again()
        self.assertIn("no network", self.shown())
        self.assertNotIn("https://", self.shown())
        self.numbers = [captive.HOTSPOT_ADDRESS]
        console.look_again()
        self.assertIn('"Kitchen of before"', self.shown())  # the one on the air, not the one in the settings
        self.assertIn("http://10.42.0.1", self.shown())
        self.assertEqual(console.HOTSPOT_ADDRESS, captive.HOTSPOT_ADDRESS)

    def test_nothing_new_is_not_written(self):
        console.look_again()
        before = self.issue.stat().st_ino, self.reloads
        for _ in range(3):
            console.look_again()
        self.assertEqual((self.issue.stat().st_ino, self.reloads), before)

    def test_the_app_has_stopped(self):
        self.app = "It has stopped."
        console.look_again()
        self.assertIn("the app does not run\nIt has stopped.\n", self.shown())
        self.assertNotIn(": ready", self.shown())

    def test_a_problem_cannot_give_commands_to_the_screen(self):
        console.setting_up("a\\n b \x1b[2J c\x07 " + "word " * 40)
        self.assertIn("a\\\\n b  [2J c ", self.shown())
        self.assertNotRegex(self.shown(), "[\x1b\x07]")
        self.assertLessEqual(max(map(len, self.shown().splitlines())), 80)

    def test_an_error_stops_nothing(self):
        with unittest.mock.patch.object(console.files, "write", side_effect=OSError(28, "No space left")), unittest.mock.patch("builtins.print") as told:
            console.look_again()
        told.assert_called_once()
        with unittest.mock.patch.object(console.files, "remove", side_effect=OSError(39, "Directory not empty")), unittest.mock.patch("builtins.print"):
            console.remove()

    def test_every_line_fits(self):
        self.name, SETTINGS["WEB_PORT"] = "a" * 40, "65535"
        self.addCleanup(SETTINGS.update, WEB_PORT="9443")
        for numbers in ([], ["192.168.100.200"], [captive.HOTSPOT_ADDRESS]):
            self.numbers = numbers
            console.look_again()
            self.assertLessEqual(max(map(len, self.shown().splitlines())), 80)


class Triggers(unittest.TestCase):
    def test_the_app_says_when_it_answers(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as folder, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as systemd:
            systemd.bind(folder + "/notify")
            systemd.settimeout(20)
            with socket.socket() as free:
                free.bind(("127.0.0.1", 0))
                port = free.getsockname()[1]
            app = subprocess.Popen([sys.executable, "-B", str(PROJECT / "dac/server.py"), "--http", "--host", "127.0.0.1", "--port", str(port)],
                                   env={**os.environ, "NOTIFY_SOCKET": folder + "/notify"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                self.assertEqual(systemd.recv(100), b"READY=1")
                socket.create_connection(("127.0.0.1", port), timeout=5).close()
            finally:
                app.terminate()
                app.wait(20)

    def test_without_systemd_nothing_is_said(self):
        with unittest.mock.patch.dict(os.environ), unittest.mock.patch("builtins.print") as told:
            os.environ.pop("NOTIFY_SOCKET", None)
            server.say_ready()
            told.assert_not_called()
            os.environ["NOTIFY_SOCKET"] = "/nonexistent/notify"
            server.say_ready()  # the app runs all the same
            told.assert_called_once()

    def test_how_the_app_is(self):
        """What systemd says. After a crash it waits some seconds, and is "activating" meanwhile."""
        for state, result, ended, problem in (("active", "success", 5, ""), ("activating", "success", 0, None), ("inactive", "success", 0, None),
                                              ("inactive", "success", 5, "by hand"), ("activating", "exit-code", 5, "(exit-code)"),
                                              ("failed", "timeout", 5, "(timeout)")):
            done = subprocess.CompletedProcess([], 0, f"Result={result}\nActiveState={state}\nInactiveEnterTimestampMonotonic={ended}\n", "")
            with unittest.mock.patch.object(console.subprocess, "run", return_value=done):
                found = console.app_problem()
            (self.assertIn if problem else self.assertEqual)(problem, found)

    def test_the_service_starts_with_the_app_and_waits_for_it(self):
        app, screen = ((PROJECT / f"files/systemd/spotify-dac-{name}.service").read_text() for name in ("web", "console"))
        self.assertRegex(app, r"(?m)^Wants=.*\bspotify-dac-console\.service$")
        self.assertIn("\nType=notify\n", app)  # else "after the app" would mean: before it answers
        self.assertIn("\nAfter=spotify-dac-web.service\n", screen)
        self.assertNotIn("RemainAfterExit", screen)  # it would run once only
        self.assertTrue((PROJECT / re.search(r"^ExecStart=/opt/spotify-dac/current/(.*)$", screen, re.M).group(1)).is_file())

    def test_the_network_starts_it_for_some_changes_only(self):
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "dac-console"
            script = (PROJECT / "files/networkmanager/dispatcher").read_text().replace("/opt/spotify-dac/current/bin/dac-console", str(program))
            self.assertIn(str(program), script)

            def called(action):
                done = subprocess.run(["sh", "-c", script, "90-spotify-dac", "wlan0", action], capture_output=True, text=True, check=False)
                self.assertEqual((done.returncode, done.stderr), (0, ""), action)
                return done.stdout == "called\n"

            self.assertFalse(called("up"))  # another version, without it
            program.write_text("#!/bin/sh\necho called\n")
            program.chmod(0o755)
            self.assertEqual([action for action in ("up", "down", "dhcp4-change", "hostname", "pre-up", "connectivity-change", "dns-change") if called(action)],
                             ["up", "down", "dhcp4-change", "hostname"])


if __name__ == "__main__":
    unittest.main()
