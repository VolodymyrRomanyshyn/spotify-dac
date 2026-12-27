"""The number of a version: VERSION and CHANGELOG.md (dac/release.py), the command that raises it (tools/bump_version.py), and how
Settings > Updates shows it (updates_page.js).

No Pi needed: python3 -m unittest discover -s tests -p test_version.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")

from dac import release  # noqa: E402
from test_live_page import ENGINE  # noqa: E402

LOG = """# What is new
- not a note
## Unreleased
- Not yet.
## 1.10.0 (2027-02-01)
- One.
- Two goes
  on here.

Some text that is no note.
## 1.9.0
- Three.
### Something else
- not a note either
## 1.8.0
"""


class NumberTests(unittest.TestCase):
    def test_what_is_a_number(self):
        for text, wanted in (("1.2.3\n", "1.2.3"), (" 0.0.10 ", "0.0.10"), ("", None), (None, None), ("1.2", None), ("v1.2.3", None),
                             ("01.2.3", None), ("1.2.3\n4.5.6", None), ("<b>1.2.3</b>", None), ("1.2.3-beta", None)):
            self.assertEqual(release.number(text), wanted, text)
        self.assertGreater(release.order("1.10.0"), release.order("1.9.9"))

    def test_the_notes_of_each_number(self):
        self.assertEqual(release.sections(LOG), {"Unreleased": ["Not yet."], "1.10.0": ["One.", "Two goes on here."], "1.9.0": ["Three."], "1.8.0": []})
        self.assertEqual((release.sections(None), release.sections("no titles\n- x")), ({}, {}))

    def test_what_is_new_for_a_box(self):
        def news(*args):
            return [(part["number"], len(part["notes"])) for part in release.news(LOG, *args)]
        self.assertEqual(news("1.8.0"), [(None, 1), ("1.10.0", 2), ("1.9.0", 1)])  # it has missed one
        self.assertEqual(news("1.9.0", LOG), [("1.10.0", 2)])  # the box knows already what is not released
        self.assertEqual(news("1.10.0", LOG), [])
        self.assertEqual(news("2.0.0"), [(None, 1)])
        self.assertEqual(news(None), [(None, 1), ("1.10.0", 2)])  # from a version without a number: not the whole history

    def test_the_files_of_the_project_agree(self):
        """The number on the box, and the newest part of the changelog. Notes are plain text: the app shows every sign as it is."""
        number, parts = release.number((ROOT / "VERSION").read_text(encoding="utf-8")), release.sections((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
        self.assertEqual(list(parts)[:2], ["Unreleased", number])
        numbers = [release.order(title) for title in list(parts)[1:]]
        self.assertEqual(numbers, sorted(numbers, reverse=True))
        for title, notes in parts.items():
            self.assertTrue(notes or title == "Unreleased", f"{title} has no notes")
            for note in notes:
                self.assertNotRegex(note, r"[`<>]|\*\*|\]\(", title)


class BumpTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="bump-"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.github, self.here = self.dir / "github", self.dir / "here"
        self.git("init", "-q", "--bare", "-b", "main", self.github, at=self.dir)
        self.git("clone", "-q", self.github, self.here, at=self.dir)
        self.git("checkout", "-q", "-B", "main")
        for key, value in {"user.name": "t", "user.email": "t@example.com", "commit.gpgsign": "false", "tag.gpgsign": "false"}.items():
            self.git("config", key, value)
        self.write("1.2.3\n", "# What is new\n\n## Unreleased\n\n## 1.2.3\n\n- Old.\n")
        self.commit("first")
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "-b", "feature")

    def git(self, *args, at=None):
        return subprocess.run(["git", "-C", str(at or self.here), *map(str, args)], check=True, capture_output=True, text=True).stdout.strip()

    def write(self, number=None, notes=None):
        for name, text in (("VERSION", number), ("CHANGELOG.md", notes)):
            if text is not None:
                (self.here / name).write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def note(self, text="- New.\n"):
        path = self.here / "CHANGELOG.md"
        path.write_text(path.read_text(encoding="utf-8").replace("## Unreleased\n", "## Unreleased\n\n" + text, 1), encoding="utf-8")
        self.commit("a note")

    def bump(self, *args, ok=True):
        before = self.git("for-each-ref", at=self.github)
        done = subprocess.run([sys.executable, "-B", str(ROOT / "tools/bump_version.py"), *args], cwd=self.here, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode == 0, ok, done.stdout + done.stderr)
        self.assertEqual(self.git("for-each-ref", at=self.github), before, "it has pushed")
        return done.stdout + done.stderr

    def test_each_level(self):
        for level, number in (("patch", "1.2.4"), ("minor", "1.3.0"), ("major", "2.0.0")):
            with self.subTest(level):
                self.git("checkout", "-q", "-B", level, "main")
                self.note("- New.\n- More\n  of it.\n")
                self.assertIn(f"1.2.3 -> {number}", self.bump(level))
                self.assertEqual((self.here / "VERSION").read_text(), number + "\n")
                text = (self.here / "CHANGELOG.md").read_text(encoding="utf-8")
                self.assertRegex(text, rf"(?s)^# What is new\n\n## Unreleased\n\n## {re.escape(number)} \(\d{{4}}-\d\d-\d\d\)\n\n- New\.\n- More\n  of it\.\n\n## 1\.2\.3\n")
                self.assertEqual(release.sections(text), {"Unreleased": [], number: ["New.", "More of it."], "1.2.3": ["Old."]})
                self.assertEqual((self.git("log", "-1", "--format=%s"), self.git("status", "--porcelain")), (f"Version {number}", ""))

    def test_what_it_refuses_changes_nothing(self):
        def refused(*args, says):
            before = self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")
            self.assertIn(says, self.bump(*args, ok=False))
            self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), before)
        refused("minor", says="Write what is new in CHANGELOG.md")
        self.note()
        (self.here / "file").write_text("x")
        refused("minor", says="Commit them first")
        (self.here / "file").unlink()
        refused("huge", says="invalid choice")
        self.bump("minor")
        self.note("- One more.\n")
        refused("patch", says="raised already: 1.2.3 on main, 1.3.0 here")

    def test_a_line_that_the_box_would_not_show(self):
        for wrong in ("* Two.\n", "### Fixed\n- Two.\n", "Some text\n"):
            with self.subTest(wrong):
                self.git("checkout", "-q", "-B", "feature", "main")
                self.note("- One.\n" + wrong)
                self.assertIn(wrong.splitlines()[0], self.bump("patch", ok=False))

    def test_when_the_commit_fails_everything_is_as_before(self):
        self.note()
        hook = self.here / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho not today >&2\nexit 1\n")
        hook.chmod(0o755)
        self.assertIn("not today", self.bump("minor", ok=False))
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual((self.here / "VERSION").read_text(), "1.2.3\n")

    def test_a_branch_from_a_main_that_is_not_pushed_yet(self):
        self.git("checkout", "-q", "main")
        self.note()
        self.bump("minor")
        self.git("checkout", "-q", "-b", "next")
        self.note("- Next.\n")
        self.assertIn("1.3.0 -> 1.3.1", self.bump("patch"))

    def test_two_branches_do_not_get_the_same_number(self):
        self.git("checkout", "-q", "main")
        self.note()
        self.bump("minor")
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "feature")
        self.note("- Mine.\n")
        self.assertIn("Merge main into this branch first", self.bump("minor", ok=False))

    def test_the_tag_is_on_the_merge(self):
        self.note()
        self.bump("minor")
        self.assertIn("branch main first", self.bump("--tag", ok=False))
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "feature", "-m", "Merge feature")
        merge = self.git("rev-parse", "HEAD")
        (self.here / "docs").write_text("later")
        self.commit("later")
        output = self.bump("--tag")
        self.assertIn("git push origin v1.3.0", output)
        self.assertNotIn("not a merge", output)
        self.assertEqual(self.git("rev-parse", "v1.3.0^{commit}"), merge)
        self.assertIn("there already", self.bump("--tag", ok=False))
        self.note("- Without a branch.\n")
        self.bump("patch")
        self.assertIn("not a merge", self.bump("--tag"))


class PageTests(unittest.TestCase):
    @unittest.skipUnless(ENGINE, "needs Node or macOS")
    def test_the_page(self):
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as script:
            script.write("if (typeof print === 'undefined') globalThis.print = console.log;\n")
            for path in (ROOT / "tests/updates_page.js", ROOT / "web/static/updates.js"):
                script.write(path.read_text(encoding="utf-8"))
            script.flush()
            done = subprocess.run([ENGINE, script.name], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout + done.stderr).strip(), "done")


if __name__ == "__main__":
    unittest.main()
