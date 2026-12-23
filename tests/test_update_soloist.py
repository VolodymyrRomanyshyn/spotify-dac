"""Soloist updates: the real updater script with a fake download and a fake systemd, and what the web page is told.

No Pi needed: python3 -m unittest discover -s tests
"""
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))
os.environ.setdefault("SPOTIFY_DAC_CONFIG", "/nonexistent/config-for-tests")

from api import soloist  # noqa: E402
from api.common import ApiError  # noqa: E402

VERSION = "soloist {} build 1797616883 (20261218) (g9ed23c064a) (linux/aarch64)"


def program(version, exit_code=0):
    return "#!/bin/sh\necho '{}'\nexit {}\n".format(VERSION.format(version), exit_code)


class Sandbox(unittest.TestCase):
    """The updater with its folders moved to a temporary one, and stand-ins for curl, systemctl and flock."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dac-update-"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.state = self.dir / "state"
        self.state.mkdir()
        self.bin = self.dir / "soloist"
        self.tools = self.dir / "tools"
        self.tools.mkdir()
        self.tool("flock", "exit 0")
        self.tool("uname", "echo aarch64")
        self.tool("sleep", "exit 0")
        self.tool("curl", 'while [ $# -gt 0 ]; do [ "$1" = -o ] && cp "{0}/remote.tar.gz" "$2"; shift; done; '
                          '[ -f "{0}/remote.tar.gz" ]'.format(self.dir))
        # "is-active" fails once the service was restarted, when the file "broken" exists
        self.tool("systemctl", 'case "$1" in restart) cp "{0}/state/soloist.update" "{0}/during-restart"; touch "{0}/restarted" ;; '
                               'is-active) [ ! -f "{0}/broken" ] || [ ! -f "{0}/restarted" ] ;; esac'.format(self.dir))
        text = (ROOT / "bin/dac-update").read_text(encoding="utf-8")
        for real, fake in (("/etc/spotify-dac/config", "config"), ("/var/lib/spotify-dac", "state"),
                           ("/usr/local/bin/soloist", "soloist"), ("/var/log/spotify-dac-update.log", "log"),
                           ("/run/spotify-dac-update.lock", "lock")):
            self.assertIn(real, text)
            text = text.replace(real, str(self.dir / fake))
        self.script = self.dir / "dac-update"
        self.script.write_text(text, encoding="utf-8")
        for name, value in (("STATE_DIR", self.state), ("CHECK_FILE", self.state / "soloist.check"),
                            ("RESULT_FILE", self.state / "soloist.update")):
            patch = unittest.mock.patch.object(soloist, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def tool(self, name, body):
        path = self.tools / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)

    def install(self, version):
        self.bin.write_text(program(version), encoding="utf-8")
        self.bin.chmod(0o755)

    def publish(self, version, exit_code=0):
        source = self.dir / "published"
        source.write_text(program(version, exit_code), encoding="utf-8")
        with tarfile.open(self.dir / "remote.tar.gz", "w:gz") as archive:
            archive.add(source, arcname="release/soloist")

    def update(self, *args):
        env = dict(os.environ, PATH="{}:{}".format(self.tools, os.environ["PATH"]))
        return subprocess.run(["bash", str(self.script), "--trigger", "manual", "--only", "soloist"] + list(args),
                              env=env, capture_output=True, text=True, timeout=60, check=False)

    def page(self, unit_active=False):
        with unittest.mock.patch.object(soloist, "update_running", return_value=unit_active), \
                unittest.mock.patch.object(soloist, "available", return_value=True), \
                unittest.mock.patch.object(soloist, "installed_version", return_value=self.bin.read_text().split("'")[1]):
            return soloist.get_soloist(None)[1]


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
        (self.dir / "remote.tar.gz").unlink()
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
        (self.dir / "remote.tar.gz").unlink()
        self.assertEqual(self.update("--check").returncode, 1)
        info = self.page()
        self.assertEqual((info["check"], info["checked_at"]), ("newer", 1000))

    def test_damaged_download_is_a_failure(self):
        self.install("2.0.0.40")
        (self.dir / "remote.tar.gz").write_text("not an archive")
        self.assertEqual(self.update("--force").returncode, 1)
        self.assertIn("damaged", self.page()["last_update"]["reason"])

    def test_build_that_does_not_run_is_not_installed(self):
        self.install("2.0.0.40")
        self.publish("2.0.0.41", exit_code=1)
        self.assertEqual(self.update("--force").returncode, 1)
        info = self.page()
        self.assertEqual((info["version"], info["last_update"]["state"]), ("2.0.0.40", "failed"))

    def test_soloist_that_does_not_come_back_is_a_failure(self):
        self.install("2.0.0.40")
        self.publish("2.0.0.41")
        (self.dir / "broken").touch()
        self.assertEqual(self.update("--force").returncode, 1)
        last = self.page()["last_update"]
        self.assertEqual(last["state"], "failed")
        self.assertIn("did not start", last["reason"])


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
            self.assertEqual(soloist.post_update(None)[0], 202)
        self.assertFalse(soloist.RESULT_FILE.exists())

    def test_second_update_is_refused_while_one_runs(self):
        with unittest.mock.patch.object(soloist, "update_running", return_value=True):
            with self.assertRaises(ApiError) as refused:
                soloist.post_update(None)
        self.assertEqual(refused.exception.status, 409)

    def test_log_prefix_is_not_shown_to_the_user(self):
        self.assertEqual(soloist.last_log_line("2026-12-19T18:21:24Z [dac-update:manual] Download failed (x)\n"),
                         "Download failed (x)")


if __name__ == "__main__":
    unittest.main()
