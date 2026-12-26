"""Updates of Soloist and of the system packages: the real updater, with a small server in the place of Spotify's and a fake systemd;
and what the web page is told.

No Pi needed: python3 -m unittest discover -s tests
"""
import fcntl
import http.server
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")

from dac import soloist  # noqa: E402
from dac.system import ApiError  # noqa: E402

VERSION = "soloist {} build {} (20261218) (g9ed23c064a) (linux/aarch64)"
DAY = 86400
# the program, with the address of the server, and without the time between two tries
START = """
import sys
sys.path.insert(0, {root!r})
from dac import updater
updater.CDN, updater.BUILDS = "http://127.0.0.1:{port}/{{}}", {{updater.platform.machine(): "soloist"}}
updater.RETRY_SECONDS = updater.START_SECONDS = 0
updater.LOCK_SECONDS = 1
updater.main()
"""


def program(version, exit_code=0, days_old=0):
    return "#!/bin/sh\necho '{}'\nexit {}\n".format(VERSION.format(version, int(time.time() - days_old * DAY)), exit_code)


class Server(http.server.BaseHTTPRequestHandler):
    """The archive of the newest build. "asked" are the requests; "cut" times the connection ends too early."""

    def answer(self, send):
        box = self.server
        box.asked.append(self.command)
        if box.archive is None:
            return self.send_error(503)
        self.send_response(200)
        self.send_header("ETag", box.mark)
        self.send_header("Content-Length", str(len(box.archive)))
        self.end_headers()
        if send:
            self.wfile.write(box.archive[:-1] if box.cut else box.archive)
            box.cut = max(0, box.cut - 1)

    def do_HEAD(self):
        self.answer(False)

    def do_GET(self):
        self.answer(True)

    def log_message(self, *args):
        pass


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dac-update-"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.state = self.dir / "var/lib/spotify-dac"
        self.bin = self.dir / "usr/local/bin/soloist"
        self.kept = self.bin.with_name("soloist.prev")
        self.tools = self.dir / "tools"
        for folder in (self.state, self.bin.parent, self.tools, self.dir / "run", self.dir / "etc/spotify-dac", self.dir / "var/log"):
            folder.mkdir(parents=True)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.server.asked, self.server.archive, self.server.mark, self.server.cut = [], None, "", 0
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        # Soloist runs, until it is restarted with a build whose version is in the file "broken". "off": it is not in use
        self.tool("systemctl", 'cd "{0}"; case "$*" in restart*) cp "{1}/soloist.update" during-restart; touch restarted ;; '
                               'is-active*) [ ! -f off ] && {{ [ ! -f restarted ] || [ ! -f broken ] || ! grep -qf broken "{2}"; }} ;; '
                               'show*) cat ran ;; esac'.format(self.dir, self.state, self.bin))
        self.ran(DAY)
        for name in ("dpkg", "apt-get"):
            self.tool(name, 'echo "{0} $*" >> "{1}/calls"; [ ! -f "{1}/no-{0}" ]'.format(name, self.dir))
        for name, value in (("STATE_DIR", self.state), ("CHECK_FILE", self.state / "soloist.check"),
                            ("RESULT_FILE", self.state / "soloist.update")):
            patch = unittest.mock.patch.object(soloist, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def tool(self, name, body):
        path = self.tools / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)

    def ran(self, seconds):
        """What systemd knows about the last run of Soloist."""
        (self.dir / "ran").write_text("ExecMainStartTimestampMonotonic=1000000\nExecMainExitTimestampMonotonic={}\n".format(int((seconds + 1) * 1e6)))

    def install(self, version, days_old=0):
        self.bin.write_text(program(version, days_old=days_old), encoding="utf-8")
        self.bin.chmod(0o755)

    def publish(self, version, exit_code=0, days_old=0):
        source = self.dir / "published"
        source.write_text(program(version, exit_code, days_old), encoding="utf-8")
        with tarfile.open(self.dir / "remote.tar.gz", "w:gz") as archive:
            archive.add(source, arcname="release/soloist")
        self.server.archive, self.server.mark = (self.dir / "remote.tar.gz").read_bytes(), '"{}"'.format(version)

    def start(self, *args, **env):
        self.server.asked.clear()
        script = START.format(root=str(ROOT), port=self.server.server_address[1])
        env = dict(os.environ, SPOTIFY_DAC_ROOT=str(self.dir), PATH="{}:{}".format(self.tools, os.environ["PATH"]), **env)
        return subprocess.run([sys.executable, "-B", "-c", script] + list(args), env=env, capture_output=True, text=True, timeout=60, check=False)

    def update(self, *args):
        return self.start("--trigger", "manual", "--only", "soloist", *args)

    def ended(self, status="1", result="exit-code"):
        """systemd, after an end of Soloist."""
        done = self.start("--expired-hook", EXIT_STATUS=status, SERVICE_RESULT=result)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stderr

    def number(self):
        return self.bin.read_text().split()[3]

    def page(self, unit_active=False):
        with unittest.mock.patch.object(soloist, "update_running", return_value=unit_active), \
                unittest.mock.patch.object(soloist, "available", return_value=True), \
                unittest.mock.patch.object(soloist, "installed_version", return_value=self.bin.read_text().split("'")[1]):
            return soloist.state()


class UpdaterTests(Sandbox):
    def test_check_reports_the_version_on_offer_and_installs_nothing(self):
        self.install("2.0.0.40")
        self.publish("2.0.0.41")
        self.assertEqual(self.update("--check").returncode, 0)
        info = self.page()
        self.assertEqual((info["check"], info["latest"], info["version"]), ("newer", "2.0.0.41", "2.0.0.40"))
        self.assertIsNone(info["last_update"])

    def test_after_an_update_nothing_is_offered_and_the_result_is_told(self):
        self.install("2.0.0.40")
        self.publish("2.0.0.41")
        self.update("--check")
        done = self.update("--force")
        self.assertEqual(done.returncode, 0, done.stderr)
        info = self.page()
        self.assertEqual((info["check"], info["latest"], info["version"]), ("up-to-date", None, "2.0.0.41"))
        last = info["last_update"]
        self.assertEqual((last["state"], last["from"], last["to"]), ("installed", "2.0.0.40", "2.0.0.41"))
        self.assertGreaterEqual(last["at"], info["checked_at"])
        self.assertIn("stage=restart", (self.dir / "during-restart").read_text())

    def test_updating_again_finds_nothing_new(self):
        self.install("2.0.0.40")
        self.publish("2.0.0.41")
        self.update("--force")
        self.assertEqual(self.update("--force").returncode, 0)
        info = self.page()
        self.assertEqual((info["check"], info["last_update"]["state"]), ("up-to-date", "unchanged"))

    def test_failed_download_keeps_the_offer(self):
        self.install("2.0.0.40")
        self.publish("2.0.0.41")
        self.update("--check")
        self.server.archive = None
        self.assertEqual(self.update("--force").returncode, 1)
        info = self.page()
        self.assertEqual((info["check"], info["version"], info["last_update"]["state"]), ("newer", "2.0.0.40", "failed"))
        self.assertIn("download failed", info["last_update"]["reason"])

    def test_failed_check_is_not_remembered_as_a_check(self):
        self.install("2.0.0.40")
        self.assertEqual(self.update("--check").returncode, 1)
        self.assertIsNone(self.page()["checked_at"])
        self.publish("2.0.0.41")
        self.update("--check")
        os.utime(soloist.CHECK_FILE, (1000, 1000))
        self.server.archive = None
        self.assertEqual(self.update("--check").returncode, 1)
        info = self.page()
        self.assertEqual((info["check"], info["checked_at"]), ("newer", 1000))

    def test_damaged_download_is_a_failure(self):
        self.install("2.0.0.40")
        self.server.archive, self.server.mark = b"not an archive", "x"
        self.assertEqual(self.update("--force").returncode, 1)
        self.assertIn("damaged", self.page()["last_update"]["reason"])

    def test_build_that_does_not_run_is_not_installed(self):
        self.install("2.0.0.40")
        self.publish("2.0.0.41", exit_code=1)
        self.assertEqual(self.update("--force").returncode, 1)
        info = self.page()
        self.assertEqual((info["version"], info["last_update"]["state"]), ("2.0.0.40", "failed"))

    def test_a_check_downloads_only_a_build_that_it_does_not_know(self):
        self.install("2.0.0.40")
        self.publish("2.0.0.40")
        self.update("--check")  # nothing is known about the installed one yet
        self.assertEqual(self.server.asked, ["HEAD", "GET"])
        self.assertEqual(self.page()["check"], "newer")
        self.update("--force")
        for args in (("--check",), ("--force",)):
            self.assertEqual(self.update(*args).returncode, 0)
            self.assertEqual(self.server.asked, ["HEAD"])
            self.assertEqual(self.page()["check"], "up-to-date")
        self.publish("2.0.0.41")
        self.update("--check")
        self.assertEqual(self.server.asked, ["HEAD", "GET"])
        self.update("--check")
        self.assertEqual((self.server.asked, self.page()["latest"]), (["HEAD"], "2.0.0.41"))

    def test_a_box_that_knows_only_the_sum_of_the_archive(self):
        """The updater before this one did not save the mark."""
        self.install("2.0.0.40")
        self.publish("2.0.0.40")
        self.update("--force")
        (self.state / "soloist.mark").unlink()
        for asked in (["HEAD", "GET"], ["HEAD"]):
            self.update("--check")
            self.assertEqual((self.server.asked, self.page()["check"]), (asked, "up-to-date"))
        # that updater came back for a while, and has installed another build
        (self.state / "soloist.sha256").write_text("another")
        self.update("--check")
        self.assertEqual(self.page()["check"], "newer")

    def test_a_connection_that_is_cut_off_is_tried_again(self):
        self.install("2.0.0.40")
        self.publish("2.0.0.41")
        self.server.cut = 2
        self.assertEqual(self.update("--force").returncode, 0)
        self.assertEqual(self.server.asked, ["HEAD", "GET", "GET", "GET"])
        self.assertEqual(self.number(), "2.0.0.41")

    def test_only_a_build_that_is_old_enough_is_updated_by_itself(self):
        self.publish("2.0.0.41")
        self.install("2.0.0.40", days_old=44)
        self.assertIn("44d old (update after 45d) -> skip", self.start("--trigger", "poweroff", "--only", "soloist").stderr)
        self.assertEqual(self.server.asked, [])
        self.install("2.0.0.40", days_old=46)
        self.start("--trigger", "poweroff", "--only", "soloist")
        self.assertEqual(self.number(), "2.0.0.41")
        self.assertFalse((self.dir / "restarted").exists())  # the box is about to be switched off

    def test_soloist_that_is_missing_is_downloaded(self):
        self.publish("2.0.0.41")
        self.assertEqual(self.start("--if-missing").returncode, 0)
        self.assertEqual(self.number(), "2.0.0.41")
        self.assertFalse((self.state / "soloist.trial").exists())  # there is none to go back to
        self.start("--if-missing")
        self.assertEqual(self.server.asked, [])

    def test_only_one_at_a_time(self):
        self.install("2.0.0.40")
        self.publish("2.0.0.41")
        with open(self.dir / "run/spotify-dac-update.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            done = self.update("--force")
        self.assertEqual((done.returncode, self.number()), (1, "2.0.0.40"))
        self.assertIn("Another update is running", done.stderr)


class BuildThatDoesNotStart(Sandbox):
    def setUp(self):
        super().setUp()
        self.publish("2.0.0.40", days_old=50)
        self.install("2.0.0.39", days_old=60)
        self.update("--force")
        self.trial = self.state / "soloist.trial"
        self.assertTrue(self.trial.exists())
        self.ended()  # it has run for a day
        self.assertFalse(self.trial.exists())
        self.about = {path: path.read_text() for path in self.state.glob("soloist.*") if path.suffix in (".sha256", ".mark", ".installed")}
        self.publish("2.0.0.41")
        (self.dir / "restarted").unlink()

    def is_back(self):
        self.assertEqual(self.number(), "2.0.0.40")
        self.assertEqual({path: path.read_text() for path in self.about}, self.about)
        self.assertFalse(self.trial.exists())
        last = self.page()["last_update"]
        self.assertEqual((last["state"], last["to"]), ("failed", "2.0.0.40"))
        self.assertIn("did not start on this device. The version before is back", last["reason"])

    def test_at_the_restart(self):
        (self.dir / "broken").write_text("2.0.0.41")
        self.assertEqual(self.update("--force").returncode, 1)
        self.is_back()
        # it does not come by itself again, but the next build does, and the user can ask for it
        self.assertIn("waiting for another one", self.start("--trigger", "boot", "--only", "soloist").stderr)
        self.assertEqual((self.number(), self.server.asked), ("2.0.0.40", ["HEAD"]))
        self.server.mark = '"the same file, saved again"'
        for asked in (["HEAD", "GET"], ["HEAD"]):
            self.start("--trigger", "boot", "--only", "soloist")
            self.assertEqual((self.number(), self.server.asked), ("2.0.0.40", asked))
        (self.dir / "broken").unlink()
        self.assertEqual(self.update("--force").returncode, 0)
        self.assertEqual(self.number(), "2.0.0.41")

    def test_neither_does_the_one_before(self):
        (self.dir / "broken").write_text("soloist")
        self.assertEqual(self.update("--force").returncode, 1)
        self.assertEqual(self.number(), "2.0.0.40")
        self.assertIn("Soloist did not start with it either", self.page()["last_update"]["reason"])

    def test_a_soloist_that_is_not_in_use_is_not_judged(self):
        (self.dir / "off").touch()
        self.assertEqual(self.update("--force").returncode, 0)
        self.assertEqual((self.number(), self.page()["last_update"]["state"]), ("2.0.0.41", "installed"))
        self.assertFalse((self.dir / "restarted").exists())

    def test_at_the_next_start_of_the_box(self):
        self.start("--trigger", "poweroff", "--only", "soloist")
        self.ran(2)
        self.ended("0", "success")  # somebody restarts it
        archive, self.server.archive = self.server.archive, None
        for _ in range(4):
            self.ended()  # without the internet nothing can be told
        self.assertEqual(self.number(), "2.0.0.41")
        self.server.archive = archive
        self.ended()
        self.is_back()

    def test_the_third_failure_counts(self):
        self.start("--trigger", "poweroff", "--only", "soloist")
        self.ran(2)
        for number in ("2.0.0.41", "2.0.0.41", "2.0.0.40"):
            self.ended("SEGV", "core-dump")
            self.assertEqual(self.number(), number)
        self.is_back()

    def test_one_that_has_run_stays(self):
        self.start("--trigger", "poweroff", "--only", "soloist")
        self.ran(2)
        self.ended()
        self.ended()
        self.ran(61)
        self.ended()
        self.assertFalse(self.trial.exists())
        self.assertEqual(self.number(), "2.0.0.41")

    def test_two_new_ones_that_nobody_has_seen_running(self):
        """The box comes back to the last one that did."""
        self.start("--trigger", "poweroff", "--only", "soloist")
        self.ran(2)
        self.publish("2.0.0.42")
        (self.dir / "broken").write_text("2.0.0.42")
        self.assertEqual(self.update("--force").returncode, 1)
        self.is_back()

    def test_one_that_is_too_old_does_not_come_back(self):
        self.install("2.0.0.40", days_old=91)
        (self.dir / "broken").write_text("2.0.0.41")
        self.assertEqual(self.update("--force").returncode, 1)
        self.assertEqual(self.number(), "2.0.0.41")
        self.assertIn("was installed, but Soloist did not start", self.page()["last_update"]["reason"])

    def test_an_expired_build_is_replaced_at_once_and_not_every_30_seconds(self):
        self.assertIn("checked less than 1h ago", self.ended("10"))
        (self.state / "soloist.last-check").write_text("1")
        self.ended("10")
        self.assertEqual(self.number(), "2.0.0.41")


class PackageTests(Sandbox):
    def packages(self, *args):
        (self.dir / "calls").write_text("")
        done = self.start("--trigger", "poweroff", "--only", "apt", *args)
        return done.returncode, [line.split()[-1] for line in (self.dir / "calls").read_text().splitlines()]

    def test_once_a_week(self):
        everything = (0, ["-a", "update", "full-upgrade"])
        self.assertEqual(self.packages(), everything)
        self.assertEqual(self.packages(), (0, []))
        self.assertEqual(self.packages("--force"), everything)
        (self.state / "apt.last").write_text(str(int(time.time()) - 7 * DAY))
        self.assertEqual(self.packages(), everything)
        (self.dir / "etc/spotify-dac/config").write_text('APT_UPGRADE="no"\n')
        self.assertEqual(self.packages("--force"), (0, []))

    def test_a_failure_is_tried_again_the_next_time(self):
        (self.dir / "no-apt-get").touch()
        self.assertEqual(self.packages(), (1, ["-a", "update"]))
        self.assertEqual(self.packages()[0], 1)

    def test_both_even_when_the_first_does_not_work(self):
        done = self.start("--trigger", "poweroff", "--force")
        self.assertEqual(done.returncode, 1)
        self.assertIn("full-upgrade", (self.dir / "calls").read_text())


class UpdateStateTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.install("2.0.0.40")

    def record(self, state, stage="", pid=1):
        soloist.RESULT_FILE.write_text("state={}\nstage={}\nreason=\nfrom=\nto=\npid={}\nat={}\n".format(
            state, stage, pid, int(time.time())))

    def test_running_update_shows_its_stage_and_no_old_result(self):
        self.record("running", "download")
        info = self.page(unit_active=True)
        self.assertEqual((info["updating"], info["stage"], info["last_update"]), (True, "download", None))

    def test_update_just_started_has_no_stage_yet(self):
        info = self.page(unit_active=True)
        self.assertEqual((info["updating"], info["stage"]), (True, None))

    def test_automatic_update_is_seen_by_its_process(self):
        self.record("running", "install", pid=77)
        with unittest.mock.patch.object(soloist, "PROC", self.dir):
            (self.dir / "77").mkdir()
            (self.dir / "77/cmdline").write_bytes(b"bash\0/usr/local/sbin/dac-update\0")
            self.assertTrue(self.page()["updating"])

    def test_interrupted_update_is_a_failure(self):
        self.record("running", "install", pid=77)
        with unittest.mock.patch.object(soloist, "PROC", self.dir):
            info = self.page()
        self.assertFalse(info["updating"])
        self.assertEqual(info["last_update"]["state"], "failed")
        self.assertIn("stopped before it finished", info["last_update"]["reason"])

    def test_starting_an_update_forgets_the_earlier_result(self):
        self.record("failed")
        with unittest.mock.patch.object(soloist, "update_running", return_value=False), \
                unittest.mock.patch.object(soloist, "run", return_value=(0, "", "")):
            self.assertEqual(soloist.update(), {"started": True})
        self.assertFalse(soloist.RESULT_FILE.exists())

    def test_second_update_is_refused_while_one_runs(self):
        with unittest.mock.patch.object(soloist, "update_running", return_value=True):
            with self.assertRaises(ApiError) as refused:
                soloist.update()
        self.assertEqual(refused.exception.status, 409)

    def test_log_prefix_is_not_shown_to_the_user(self):
        self.assertEqual(soloist.last_log_line("2026-12-19T18:21:24Z [dac-update:manual] Download failed (x)\n"),
                         "Download failed (x)")


if __name__ == "__main__":
    unittest.main()
