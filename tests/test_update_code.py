"""Updating the web interface from GitHub, with real git repositories in a temporary folder.

No Pi needed: python3 -m unittest discover -s tests
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))
os.environ.setdefault("SPOTIFY_DAC_CONFIG", "/nonexistent/config-for-tests")

from api import update  # noqa: E402
from api.common import ApiError  # noqa: E402

GOOD_SERVER = "import sys\nsys.exit(0)\n"


class Request:
    def __init__(self, body=None):
        self.body = body

    def json(self):
        return self.body or {}


class CodeUpdateTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="code-update-"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.github = self.dir / "github"
        self.github.mkdir()
        self.git(self.github, "init", "-q")
        self.git(self.github, "checkout", "-q", "-b", "main")
        self.publish("first", {"web/server.py": GOOD_SERVER, "web/page": "1", "radio/list": "1", "bin/tool": "1"})
        self.clone = self.dir / "clone"
        self.git(self.dir, "clone", "-q", str(self.github), str(self.clone))
        self.opt = self.dir / "opt"
        shutil.copytree(self.clone / "web", self.opt / "web")
        shutil.copytree(self.clone / "radio", self.opt / "radio")
        self.restart = unittest.mock.Mock()
        for name, value in (("WEB_DIR", self.opt / "web"), ("RADIO_DIR", self.opt / "radio"),
                            ("RESULT_FILE", self.dir / "state/code.update"), ("_restart", self.restart),
                            ("CHECK_FILE", self.dir / "state/code.check"), ("_unsaved", None),
                            ("read_config", lambda: {"SOURCE_DIR": str(self.clone)}), ("INSTANCE", "before")):
            patch = unittest.mock.patch.object(update, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def git(self, folder, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                        "-C", str(folder), *args], check=True, capture_output=True)

    def publish(self, message, files):
        for name, text in files.items():
            path = self.github / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.git(self.github, "add", "-A")
        self.git(self.github, "commit", "-q", "-m", message)

    def run_update(self):
        self.assertEqual(update.post_update(Request({"confirm": True}))[0], 202)
        self.assertTrue(update._lock.acquire(timeout=30), "the update did not finish")
        update._lock.release()

    def come_back(self):
        """The web service has restarted: a new run of it answers from now on."""
        patch = unittest.mock.patch.object(update, "INSTANCE", "after")
        patch.start()
        self.addCleanup(patch.stop)

    def status(self):
        return update.get_status(None)[1]

    def check(self):
        return update.get_update(None)[1]

    def page(self):
        return (self.opt / "web/page").read_text()

    def test_nothing_new(self):
        info = self.check()
        self.assertFalse(info["update_available"])
        self.assertIsNone(info["last_update"])

    def test_opening_the_page_does_not_ask_github(self):
        self.publish("second", {"web/page": "2"})
        with unittest.mock.patch.object(update, "_fetch") as fetch:
            info = self.status()
        fetch.assert_not_called()
        self.assertEqual((info["update_available"], info["checked_at"], info["branch"]), (False, None, "main"))

    def test_page_remembers_what_the_last_check_found(self):
        self.publish("second", {"web/page": "2"})
        self.check()
        self.github.rename(self.dir / "moved")
        info = self.status()
        self.assertEqual((info["update_available"], info["commits"]), (True, ["second"]))
        self.assertIsNotNone(info["checked_at"])

    def test_failed_check_is_not_remembered_as_a_check(self):
        self.github.rename(self.dir / "moved")
        with self.assertRaises(ApiError):
            self.check()
        self.assertIsNone(self.status()["checked_at"])
        (self.dir / "moved").rename(self.github)
        self.check()
        update.CHECK_FILE.write_text("1000\n")
        self.github.rename(self.dir / "moved")
        with self.assertRaises(ApiError):
            self.check()
        self.assertEqual(self.status()["checked_at"], 1000)

    def test_missing_project_folder_is_told(self):
        with unittest.mock.patch.object(update, "read_config", return_value={}):
            self.assertIn("project folder", self.status()["error"])

    def test_result_is_newer_than_its_own_check(self):
        self.publish("second", {"web/page": "2"})
        self.run_update()
        self.come_back()
        info = self.status()
        self.assertGreaterEqual(info["last_update"]["at"], info["checked_at"])

    def test_update_is_done_only_after_the_restart(self):
        self.publish("second", {"web/page": "2", "radio/list": "2"})
        offer = self.check()
        self.assertEqual((offer["update_available"], offer["count"], offer["commits"]), (True, 1, ["second"]))
        self.run_update()
        self.restart.assert_called_once()
        self.assertEqual(self.page(), "2")
        self.assertEqual((self.opt / "radio/list").read_text(), "2")
        before = self.status()
        self.assertEqual((before["updating"], before["stage"], before["last_update"]), (True, "restart", None))
        self.come_back()
        after = self.status()
        self.assertFalse(after["updating"])
        last = after["last_update"]
        self.assertEqual((last["state"], last["from"], last["to"]), ("installed", offer["current"], offer["latest"]))
        self.assertFalse(after["installer"])
        self.assertFalse(self.check()["update_available"])

    def test_second_update_is_refused_until_the_restart(self):
        self.publish("second", {"web/page": "2"})
        self.run_update()
        with self.assertRaises(ApiError) as refused:
            update.post_update(Request({"confirm": True}))
        self.assertEqual(refused.exception.status, 409)
        self.assertFalse(update._lock.locked())

    def test_missing_restart_is_a_failure_until_it_happens(self):
        self.publish("second", {"web/page": "2"})
        self.run_update()
        with unittest.mock.patch.object(update.time, "time", return_value=time.time() + 120):
            last = self.status()["last_update"]
        self.assertEqual(last["state"], "failed")
        self.assertIn("did not restart", last["reason"])
        self.come_back()
        self.assertEqual(self.status()["last_update"]["state"], "installed")

    def test_version_that_does_not_start_is_not_installed(self):
        self.publish("broken", {"web/server.py": "import nothing_like_this\n", "web/page": "2"})
        self.run_update()
        last = self.status()["last_update"]
        self.assertEqual(last["state"], "failed")
        self.assertIn("does not start", last["reason"])
        self.assertEqual(self.page(), "1")
        self.restart.assert_not_called()

    def test_failed_update_is_offered_again(self):
        installed = self.check()["current"]
        self.publish("second", {"web/page": "2"})
        with unittest.mock.patch.object(update, "_copy_files", side_effect=OSError("No space left on device")):
            self.run_update()
        info = self.check()
        self.assertIn("disk space", info["last_update"]["reason"])
        # the clone is already at the new commit, but the page does not run it yet
        self.assertEqual((info["update_available"], info["current"]), (True, installed))
        self.run_update()
        self.come_back()
        info = self.check()
        self.assertEqual((self.page(), info["update_available"], info["last_update"]["from"]), ("2", False, installed))

    def test_full_disk_is_told_although_the_result_cannot_be_saved(self):
        self.publish("second", {"web/page": "2"})
        full = OSError(28, "No space left on device")
        write = Path.write_text
        disk = {"full": False}

        def write_text(path, *args, **kwargs):
            if disk["full"]:
                raise full
            return write(path, *args, **kwargs)

        def copy(source):
            disk["full"] = True
            raise full

        with unittest.mock.patch.object(Path, "write_text", write_text), \
                unittest.mock.patch.object(update, "_copy_files", side_effect=copy):
            self.run_update()
            for _ in range(2):
                info = self.status()
                self.assertFalse(info["updating"])
                self.assertIn("disk space", info["last_update"]["reason"])
            self.check()
            with self.assertRaises(ApiError) as refused:
                update.post_update(Request({"confirm": True}))
            self.assertIn("disk space", refused.exception.message)
            self.assertFalse(update._lock.locked())
            # a web service that starts on the full disk finds "running" in the file
            with unittest.mock.patch.object(update, "_unsaved", None):
                self.assertEqual(self.status()["last_update"]["state"], "failed")
        self.run_update()  # there is space again
        self.come_back()
        self.assertEqual((self.page(), self.status()["last_update"]["state"]), ("2", "installed"))

    def test_installer_changes_are_told_until_the_installer_runs(self):
        self.publish("second", {"bin/tool": "2"})
        self.run_update()
        self.come_back()
        self.assertTrue(self.status()["installer"])
        self.publish("third", {"web/page": "3"})
        self.run_update()
        with unittest.mock.patch.object(update, "INSTANCE", "third run"):
            self.assertTrue(self.status()["installer"])
        update.RESULT_FILE.unlink()  # what install.sh does
        self.assertFalse(self.status()["installer"])

    def test_own_changes_in_the_clone_are_a_failure_not_a_loss(self):
        self.publish("second", {"web/page": "2"})
        (self.clone / "web/page").write_text("mine")
        self.run_update()
        self.assertIn("changes of its own", self.status()["last_update"]["reason"])
        self.assertEqual((self.clone / "web/page").read_text(), "mine")

    def test_commits_only_on_the_pi_are_not_an_update(self):
        (self.clone / "web/page").write_text("mine")
        self.git(self.clone, "commit", "-q", "-am", "local")
        self.assertFalse(self.check()["update_available"])

    def test_github_out_of_reach_and_missing_branch_are_explained(self):
        self.git(self.clone, "checkout", "-q", "-b", "gone")
        with self.assertRaises(ApiError) as missing:
            self.check()
        self.assertIn("no longer on GitHub", missing.exception.message)
        self.git(self.clone, "checkout", "-q", "main")
        self.github.rename(self.dir / "moved")
        with self.assertRaises(ApiError) as offline:
            self.check()
        self.assertIn("Could not reach GitHub", offline.exception.message)

    def test_interrupted_update_is_a_failure(self):
        self.publish("second", {"web/page": "2"})
        current = self.check()["current"]
        update._write_record({"state": "running", "stage": "install", "instance": "before", "at": int(time.time()),
                              "from": update._git(str(self.clone), "rev-parse", "HEAD"), "to": None, "installer": False})
        self.come_back()
        info = self.check()
        self.assertEqual((info["last_update"]["state"], info["current"], info["update_available"]), ("failed", current, True))

    def test_status_does_not_disturb_a_running_update(self):
        update._write_record({"state": "running", "stage": "download", "instance": "before", "at": int(time.time()),
                              "from": None, "to": None, "installer": False})
        with update._lock:
            info = self.status()
        self.assertEqual((info["updating"], info["stage"]), (True, "download"))
        self.assertEqual(update._read_record()["state"], "running")


if __name__ == "__main__":
    unittest.main()
