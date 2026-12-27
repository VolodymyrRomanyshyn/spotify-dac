"""The versions of the box in the app (dac/updates.py) and the record of the setup, with real git repositories.

The update itself is in test_setup.py. No Pi needed: python3 -m unittest discover -s tests
"""
import fcntl
import json
import os
import shutil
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

from dac import helper, paths, updates  # noqa: E402
from dac.api import update  # noqa: E402
import fakes  # noqa: E402
from dac.api.common import ApiError  # noqa: E402
from dac.setup import record  # noqa: E402


class Request:
    def __init__(self, body=None):
        self.body = body

    def json(self):
        return self.body or {}


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="code-update-"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.github, self.clone = self.dir / "github", self.dir / "clone"
        self.github.mkdir()
        self.git(self.github, "init", "-q")
        self.git(self.github, "checkout", "-q", "-b", "main")
        self.publish("first")
        self.git(self.dir, "clone", "-q", str(self.github), str(self.clone))
        opt, state = self.dir / "opt", self.dir / "state"
        self.started = []
        for name, value in {"CONFIG": self.dir / "config", "RECORD": state / "code.update", "CHECKED": state / "code.check",
                            "SWITCHING": state / "switching.json", "RECORD_FALLBACK": self.dir / "run/record", "LOCK": self.dir / "run/lock",
                            "VERSIONS": opt / "versions", "CURRENT": opt / "current", "PREVIOUS": opt / "previous"}.items():
            self.patch(paths, name, value)
        self.patch(helper, "call", fakes.ask_directly)
        self.patch(updates, "run", lambda args, timeout=10: self.started.append(args) or (0, "", ""))
        self.boot = self.patch(record, "boot_id", unittest.mock.Mock(return_value="boot-1"))
        (self.dir / "run").mkdir()
        paths.CONFIG.write_text(f'SOURCE_DIR="{self.clone}"\n')
        self.install("current", self.head(self.clone))

    def patch(self, *args):
        patch = unittest.mock.patch.object(*args)
        self.addCleanup(patch.stop)
        return patch.start()

    def git(self, folder, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "-C", str(folder), *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def head(self, folder):
        return self.git(folder, "rev-parse", "HEAD")

    def publish(self, message):
        (self.github / "file").write_text(message)
        self.git(self.github, "add", "-A")
        self.git(self.github, "commit", "-q", "-m", message)

    def install(self, link, commit):
        folder = paths.VERSIONS / commit[:12]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "version.json").write_text(json.dumps({"id": commit[:12], "commit": commit, "subject": "about " + commit[:7]}))
        (paths.VERSIONS.parent / link).unlink(missing_ok=True)
        (paths.VERSIONS.parent / link).symlink_to(folder)

    def status(self):
        return update.get_status(None)[1]

    def check(self):
        return update.get_update(None)[1]

    def write(self, **values):
        record.write({"state": "running", "stage": "packages", "reason": None, "from": None, "to": None, "at": int(time.time()), **values})

    # ---------- is there a newer one? ----------

    def test_nothing_new(self):
        info = self.check()
        self.assertEqual((info["update_available"], info["last_update"], info["previous"]), (False, None, None))

    def test_opening_the_page_does_not_ask_github(self):
        self.publish("second")
        with unittest.mock.patch.object(updates.source, "fetch") as fetch:
            info = self.status()
        fetch.assert_not_called()
        self.assertEqual((info["update_available"], info["checked_at"], info["branch"]), (False, None, "main"))

    def test_page_remembers_what_the_last_check_found(self):
        self.publish("second")
        self.check()
        self.github.rename(self.dir / "moved")
        info = self.status()
        self.assertEqual((info["update_available"], info["commits"], info["latest"]), (True, ["second"], self.git(self.clone, "rev-parse", "origin/main")[:7]))
        self.assertIsNotNone(info["checked_at"])

    def test_failed_check_is_not_remembered_as_a_check(self):
        self.github.rename(self.dir / "moved")
        with self.assertRaises(ApiError) as offline:
            self.check()
        self.assertIn("Could not reach GitHub", offline.exception.message)
        self.assertIsNone(self.status()["checked_at"])
        (self.dir / "moved").rename(self.github)
        self.check()
        paths.CHECKED.write_text("1000\n")
        self.github.rename(self.dir / "moved")
        with self.assertRaises(ApiError):
            self.check()
        self.assertEqual(self.status()["checked_at"], 1000)

    def test_a_folder_that_cannot_be_written_is_not_the_internet(self):
        """After "sudo git pull", files of root are in the way."""
        self.publish("second")
        self.check()
        head = self.clone / ".git/FETCH_HEAD"
        head.chmod(0)
        self.addCleanup(head.chmod, 0o644)
        with self.assertRaises(ApiError) as refused:
            self.check()
        self.assertIn("cannot be updated", refused.exception.message)
        self.assertNotIn("internet", refused.exception.message)

    def test_a_branch_that_is_gone_is_explained(self):
        self.git(self.clone, "checkout", "-q", "-b", "gone")
        with self.assertRaises(ApiError) as missing:
            self.check()
        self.assertIn('"gone" is no longer on GitHub', missing.exception.message)

    def test_missing_project_folder_is_told(self):
        paths.CONFIG.write_text("")
        self.assertIn("project folder", self.status()["error"])
        with self.assertRaises(ApiError):
            update.post_update(Request({"confirm": True}))
        self.assertEqual(self.started, [])

    def test_what_the_box_runs_and_where_it_comes_from(self):
        installed = self.head(self.clone)
        self.publish("second")
        self.git(self.clone, "pull", "-q")
        self.git(self.clone, "config", "remote.origin.url", "https://somebody:secret@github.com/example/spotify-dac.git")
        info = self.status()
        self.assertEqual((info["subject"], info["repository"]), ("about " + installed[:7], "https://github.com/example/spotify-dac"))
        paths.CURRENT.unlink()  # not installed from a version folder: the clone says it
        self.git(self.clone, "remote", "remove", "origin")
        info = self.status()
        self.assertEqual((info["subject"], info["repository"]), ("second", None))

    def test_commits_only_on_the_box_are_not_an_update(self):
        (self.clone / "file").write_text("mine")
        self.git(self.clone, "commit", "-q", "-am", "local")
        self.install("current", self.head(self.clone))
        self.assertFalse(self.check()["update_available"])

    def test_a_failed_update_is_offered_again(self):
        """The clone is already at the new commit, but the box does not run it."""
        installed = self.head(self.clone)
        self.publish("second")
        self.git(self.clone, "pull", "-q")
        self.write(state="failed", reason="No space.", to=self.head(self.clone))
        info = self.status()
        self.assertEqual((info["update_available"], info["current"], info["last_update"]["state"]), (True, installed[:7], "failed"))

    # ---------- its number, and what is new in it ----------

    def release(self, number, *notes, at="main", message="Merge something"):
        """A commit on GitHub that brings a new number."""
        self.git(self.github, "checkout", "-q", at)
        path = self.github / "CHANGELOG.md"
        old = path.read_text().partition("## Unreleased\n")[2] if path.exists() else ""
        path.write_text(f"## Unreleased\n## {number}\n" + "".join(f"- {note}\n" for note in notes) + old)
        (self.github / "VERSION").write_text(number + "\n")
        self.publish(message)
        return self.head(self.github)

    def install_from_clone(self, link="current"):
        """The version that the clone is at, with its files."""
        self.git(self.clone, "pull", "-q")
        commit = self.head(self.clone)
        self.install(link, commit)
        for name in ("VERSION", "CHANGELOG.md"):
            if (self.clone / name).exists():
                shutil.copy(self.clone / name, paths.VERSIONS / commit[:12] / name)
        return commit

    def test_a_release_is_called_by_its_number(self):
        self.release("1.1.0", "Old.")
        self.install_from_clone()
        self.release("1.2.0", "Faster.")
        latest = self.release("1.10.0", "A <b>new</b> thing.", "Another.")
        before = self.git(self.clone, "status", "--porcelain"), self.head(self.clone)
        info = self.check()
        self.assertEqual((info["name"], info["latest_name"], info["latest"]), ("1.1.0", "1.10.0", latest[:7]))
        self.assertEqual(info["notes"], [{"number": "1.10.0", "notes": ["A <b>new</b> thing.", "Another."]}, {"number": "1.2.0", "notes": ["Faster."]}])
        self.assertEqual((self.git(self.clone, "status", "--porcelain"), self.head(self.clone)), before)  # nothing is downloaded into the folder
        self.assertEqual(self.status()["latest_name"], "1.10.0")

    def test_a_merge_is_the_release(self):
        """The number is raised on the branch; the commit that the boxes get is the merge."""
        self.git(self.github, "checkout", "-q", "-b", "work")
        self.release("1.1.0", "New.", at="work", message="Version 1.1.0")
        self.git(self.github, "checkout", "-q", "main")
        self.git(self.github, "merge", "-q", "--no-ff", "work", "-m", "Merge work")
        self.assertEqual(self.check()["latest_name"], "1.1.0")

    def test_the_same_number_with_new_commits_is_offered_and_told_apart(self):
        self.release("1.1.0", "Old.")
        self.install_from_clone()
        self.publish("forgot to raise it")
        info = self.check()
        self.assertEqual((info["update_available"], info["name"], info["latest_name"]), (True, "1.1.0", f"1.1.0 (test version {info['latest']})"))
        self.assertEqual((info["notes"], info["commits"]), ([], ["forgot to raise it"]))
        self.install_from_clone()
        info = self.status()
        self.assertEqual((info["update_available"], info["name"]), (False, f"1.1.0 (test version {info['current']})"))

    def test_a_branch_for_tests(self):
        self.release("1.1.0", "Old.")
        self.install_from_clone()
        self.git(self.github, "checkout", "-q", "-b", "work")
        (self.github / "CHANGELOG.md").write_text("## Unreleased\n- Almost done.\n## 1.1.0\n- Old.\n")
        self.publish("work")
        self.git(self.clone, "fetch", "-q", "origin", "work")
        self.git(self.clone, "checkout", "-q", "-b", "work", "FETCH_HEAD")
        self.git(self.clone, "config", "branch.work.remote", "origin")
        self.git(self.clone, "config", "branch.work.merge", "refs/heads/work")
        info = self.check()
        self.assertEqual((info["branch"], info["name"], info["latest_name"]), ("work", "1.1.0", f"1.1.0 (test version {info['latest']})"))
        self.assertEqual(info["notes"], [{"number": None, "notes": ["Almost done."]}])
        self.install_from_clone()
        self.release("1.2.0", "Almost done.", at="work", message="Version 1.2.0")
        self.assertRegex(self.check()["latest_name"], r"^1\.2\.0 \(test version")  # raised, but not merged yet
        # the merge has the same number: going on with main is an update too
        self.install_from_clone()
        self.git(self.github, "checkout", "-q", "main")
        self.git(self.github, "merge", "-q", "--no-ff", "work", "-m", "Merge work")
        self.git(self.clone, "checkout", "-q", "main")
        info = self.check()
        self.assertEqual((info["update_available"], info["latest_name"], info["notes"]), (True, "1.2.0", []))
        self.assertIn("test version", info["name"])

    def test_a_clone_that_only_knows_the_branch_stable(self):
        """The one on an SD card with everything on it."""
        self.git(self.github, "checkout", "-q", "-b", "stable")
        self.release("1.1.0", "Old.", at="stable")
        shutil.rmtree(self.clone)
        self.git(self.dir, "clone", "-q", "--branch", "stable", "--single-branch", str(self.github), str(self.clone))
        self.install_from_clone()
        self.release("1.2.0", "New.", at="stable")
        info = self.check()
        self.assertEqual((info["name"], info["latest_name"]), ("1.1.0", "1.2.0"))

    def test_two_releases_with_one_number_are_told_apart(self):
        old = self.release("1.1.0", "Old.")
        self.install_from_clone()
        self.release("1.0.0", "Taken back.")
        self.release("1.1.0", "Again.")
        info = self.check()
        self.assertEqual((info["name"], info["latest_name"]), ("1.1.0", f"1.1.0 ({info['latest']})"))
        self.install_from_clone("previous")
        self.assertEqual(self.status()["previous"]["name"], f"1.1.0 ({info['latest']})")
        self.write(state="installed", **{"from": self.head(self.clone), "to": old})
        self.assertEqual([self.status()["last_update"][key] for key in ("from_name", "to_name")], [f"1.1.0 ({info['latest']})", "1.1.0"])

    def test_changes_that_are_in_no_commit_are_no_release(self):
        commit = self.release("1.1.0", "Old.")
        self.install_from_clone()
        folder = paths.CURRENT.resolve()
        (folder / "version.json").write_text(json.dumps({"id": commit[:12] + "-abcdef", "commit": commit, "subject": "x (with changes)"}))
        self.assertEqual(self.status()["name"], f"1.1.0 (test version {commit[:7]})")
        self.git(self.clone, "commit", "-q", "--allow-empty", "-m", "x")
        test = self.head(self.clone)
        for link, version_id in (("previous", test[:12]), ("current", test[:12] + "-abcdef")):
            folder = paths.VERSIONS / version_id
            shutil.copytree(paths.VERSIONS / commit[:12], folder)
            (folder / "version.json").write_text(json.dumps({"id": version_id, "commit": test, "subject": "x"}))
            (paths.VERSIONS.parent / link).unlink(missing_ok=True)
            (paths.VERSIONS.parent / link).symlink_to(folder)
        self.assertEqual(self.status()["previous"]["name"], f"1.1.0 (test version {test[:7]})")  # the commit once

    def test_a_version_from_before_the_numbers(self):
        """The record was written by the older program, which knows only commits."""
        old = self.install_from_clone("previous")
        new = self.release("1.0.0", "It has a number.")
        self.install_from_clone()
        self.write(state="installed", stage=None, **{"from": old, "to": new})
        info = self.status()
        self.assertEqual((info["name"], info["previous"]["name"]), ("1.0.0", old[:7]))
        self.assertEqual([info["last_update"][key] for key in ("from_name", "to_name", "notes")],
                         [old[:7], "1.0.0", [{"number": "1.0.0", "notes": ["It has a number."]}]])
        for one, other in ((old, None), (None, None), ("f" * 40, "e" * 40)):  # also commits that this clone does not know
            self.write(state="failed", reason="x", **{"from": one, "to": other})
            last = self.status()["last_update"]
            self.assertEqual((last["from_name"], last["to_name"], last["notes"]), (last["from"], last["to"], []))
        self.write(state="failed", reason="x", **{"from": old, "to": new})  # it did not get through, whatever is installed
        self.assertEqual(self.status()["last_update"]["notes"], [])

    def test_what_was_new_in_the_last_update(self):
        self.release("1.1.0", "Old.")
        old = self.install_from_clone("previous")
        self.release("1.2.0", "Faster.")
        self.release("1.3.0", "New.")
        new = self.install_from_clone()
        self.write(state="installed", **{"from": old, "to": new})
        self.assertEqual([part["number"] for part in self.status()["last_update"]["notes"]], ["1.3.0", "1.2.0"])

    def test_damaged_files_are_no_number(self):
        commit = self.release("1.1.0", "Old.")
        self.install_from_clone()
        for damaged in (b"\xff\xfe", b"", b"one\n"):
            (paths.CURRENT.resolve() / "VERSION").write_bytes(damaged)
            (paths.CURRENT.resolve() / "CHANGELOG.md").write_bytes(damaged)
            self.assertEqual(self.status()["name"], commit[:7])
        (self.github / "CHANGELOG.md").write_bytes(b"\xff\xfe")
        (self.github / "VERSION").write_bytes(b"\xff\xfe")
        self.publish("damaged")
        info = self.check()
        self.assertEqual((info["latest_name"], info["notes"], info["commits"]), (info["latest"], [], ["damaged"]))

    # ---------- starting ----------

    def test_the_update_runs_in_a_service_of_its_own(self):
        self.assertEqual(update.post_update(Request({"confirm": True})), (202, {"started": True}))
        self.assertEqual(self.started[0][0], "systemd-run")
        self.assertEqual(self.started[0][-2:], [str(paths.CURRENT.resolve() / "bin/dac"), "update"])
        info = self.status()
        self.assertEqual((info["updating"], info["stage"], info["last_update"]), (True, "download", None))
        with self.assertRaises(ApiError) as second:
            update.post_update(Request({"confirm": True}))
        self.assertEqual(second.exception.status, 409)
        self.assertEqual(len(self.started), 1)

    def test_two_requests_at_once_start_one_update(self):
        self.patch(updates, "run", lambda args, timeout=10: time.sleep(0.2) or self.started.append(args) or (0, "", ""))
        answers = []

        def ask():
            try:
                answers.append(update.post_update(Request({"confirm": True}))[0])
            except ApiError as err:
                answers.append(err.status)
        both = [threading.Thread(target=ask) for _ in range(2)]
        for thread in both:
            thread.start()
        for thread in both:
            thread.join()
        self.assertEqual((sorted(answers), len([args for args in self.started if "systemd-run" in str(args)])), ([202, 409], 1))
        self.assertEqual(record.read()["state"], "running")

    def test_a_service_that_does_not_start_is_a_failure(self):
        with unittest.mock.patch.object(updates, "run", lambda args, timeout=10: (1, "", "no")), self.assertRaises(ApiError):
            update.post_update(Request({"confirm": True}))
        info = self.status()
        self.assertEqual((info["updating"], info["last_update"]["state"]), (False, "failed"))

    def test_going_back(self):
        with self.assertRaises(ApiError) as nothing:
            update.post_rollback(Request({"confirm": True}))
        self.assertEqual(nothing.exception.status, 409)
        self.install("previous", "0123456789abcdef")
        self.assertEqual(self.status()["previous"], {"version": "0123456", "subject": "about 0123456", "name": "0123456"})
        with self.assertRaises(ApiError):
            update.post_rollback(Request({}))
        update.post_rollback(Request({"confirm": True}))
        self.assertEqual(self.started[0][-2:], ["rollback", "--yes"])

    def test_after_going_back_the_other_version_is_the_newer_one(self):
        old = self.head(self.clone)
        self.publish("second")
        self.git(self.clone, "pull", "-q")
        new = self.head(self.clone)
        for current, previous, newer in ((new, old, False), (old, new, True), (old, "0123456789abcdef", False)):
            self.install("current", current)
            self.install("previous", previous)
            self.assertIs(self.status()["previous_is_newer"], newer)

    def test_of_two_branches_none_is_the_newer_one(self):
        """Else going from one branch for tests to another would look like going back."""
        self.git(self.clone, "checkout", "-q", "-b", "one")
        self.git(self.clone, "commit", "-q", "--allow-empty", "-m", "one")
        one = self.head(self.clone)
        self.git(self.clone, "checkout", "-q", "main")
        self.git(self.clone, "commit", "-q", "--allow-empty", "-m", "two")
        for current, previous in ((one, self.head(self.clone)), (self.head(self.clone), one), (one, one)):
            self.install("current", current)
            self.install("previous", previous)
            self.assertIs(self.status()["previous_is_newer"], False)

    def test_an_update_that_ends_while_the_app_asks(self):
        """An answer that says "it is over" has everything about the versions."""
        for answers in ([True, False], [False, True], [True, True], [False, False]):
            with unittest.mock.patch.object(record, "running", side_effect=answers + [False] * 9):
                info = self.status()
            self.assertTrue(info["updating"] or "name" in info, answers)

    def test_going_back_shows_its_step(self):
        self.install("previous", "0123456789abcdef")
        update.post_rollback(Request({"confirm": True}))
        self.assertEqual(self.status()["stage"], "back")

    # ---------- the record ----------

    def test_a_running_setup_is_told_by_its_lock(self):
        self.write(at=int(time.time()) - 3600)  # one step can take long
        with open(paths.LOCK, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            info = self.status()
            self.assertEqual((info["updating"], info["stage"]), (True, "packages"))
        info = self.status()
        self.assertEqual((info["updating"], info["last_update"]["state"]), (False, "failed"))
        self.assertIn("Nothing was changed", info["last_update"]["reason"])

    def test_the_lock_stays_when_the_program_becomes_another_one(self):
        after = f"""
import os, sys, fcntl
sys.path.insert(0, {str(ROOT)!r})
from dac.setup import record
with record.take():
    other = open(record.paths.LOCK, "ab")
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("free")
    except BlockingIOError:
        print("held", "SPOTIFY_DAC_LOCK" in os.environ)
"""
        before = f"""
import os, sys
sys.path.insert(0, {str(ROOT)!r})
from dac.setup import record
with record.take() as lock:
    os.execve(sys.executable, [sys.executable, "-B", "-c", {after!r}], {{**os.environ, **record.pass_on(lock)}})
"""
        done = subprocess.run([sys.executable, "-B", "-c", before], capture_output=True, text=True, check=False,
                              env={**os.environ, "SPOTIFY_DAC_ROOT": str(self.dir / "root")})
        self.assertEqual((done.stdout, done.stderr), ("held False\n", ""))

    def test_a_switch_that_was_cut_off_goes_on_after_the_start(self):
        paths.SWITCHING.parent.mkdir(exist_ok=True)
        paths.SWITCHING.write_text("{}")
        self.write(at=int(time.time()) - 60)
        self.assertTrue(self.status()["updating"])
        self.write(at=int(time.time()) - 3600)
        self.assertIn("Restart the box", self.status()["last_update"]["reason"])

    def test_the_restart_is_asked_for_until_it_happened(self):
        self.write(state="installed", restart_box="boot-1")
        self.assertTrue(self.status()["installer"])
        self.boot.return_value = "boot-2"
        self.assertFalse(self.status()["installer"])

    def test_a_full_disk_is_told_although_the_record_cannot_be_saved(self):
        self.write(state="running", at=1)
        write = record.files.write

        def full(path, *args, **kwargs):
            if path == paths.RECORD:
                raise OSError(28, "No space left on device")
            return write(path, *args, **kwargs)

        with unittest.mock.patch.object(record.files, "write", full):
            self.write(state="failed", reason="The disk is full.")
        self.assertEqual(self.status()["last_update"]["reason"], "The disk is full.")
        self.write(state="installed")  # there is space again
        self.assertEqual(self.status()["last_update"]["state"], "installed")
        self.assertFalse(paths.RECORD_FALLBACK.exists())


if __name__ == "__main__":
    unittest.main()
