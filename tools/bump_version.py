#!/usr/bin/env python3
"""Raises the version number of the project. Only for the developer's computer; see docs/versions.md.

  tools/bump_version.py patch     1.2.3 -> 1.2.4   something was repaired
  tools/bump_version.py minor     1.2.3 -> 1.3.0   something is new
  tools/bump_version.py major     1.2.3 -> 2.0.0   the user has to do something after the update
  tools/bump_version.py --tag     on main, after the merge: gives the merge its tag, v1.3.0

The notes under "Unreleased" in CHANGELOG.md become the notes of the new number. It makes a commit, or a tag, and never pushes.
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
sys.dont_write_bytecode = True
from dac import release  # noqa: E402

LEVELS = ("major", "minor", "patch")
MAIN = "origin/main"


def git(folder, *args, ok=True):
    """What git answers; None when it says no and that is fine."""
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=False)
    if done.returncode and ok:
        sys.exit("git: " + (done.stderr.strip() or done.stdout.strip()))
    return None if done.returncode else done.stdout.strip()


def raised(number, level):
    parts, at = list(release.order(number)), LEVELS.index(level)
    return ".".join(str(part) for part in [*parts[:at], parts[at] + 1, *[0] * (2 - at)])


def with_number(text, number, day):
    """The changelog, with an empty "Unreleased" and its notes below the new number."""
    return re.sub(rf"^## {release.UNRELEASED}\b.*$", f"## {release.UNRELEASED}\n\n## {number} ({day})", text, count=1, flags=re.M)


def not_a_note(text):
    """The first line below "Unreleased" that the box would not show, or None."""
    inside = note = False
    for line in text.splitlines():
        if line.startswith("## "):
            inside, note = release.TITLE.fullmatch(line.rstrip()) and line.split()[1] == release.UNRELEASED, False
        elif inside and line.strip():
            note = line.startswith("- ") or note and line.startswith("  ")
            if not note:
                return line
    return None


def raised_here(folder, number):
    """The number of main, when this branch has another one. main can be newer here than on GitHub."""
    on_main = [release.number(git(folder, "show", f"{branch}:{release.NUMBER_FILE}", ok=False)) for branch in (MAIN, "main")]
    return on_main[0] if on_main[0] and number not in on_main else None


def bump(folder, level):
    if git(folder, "status", "--porcelain"):
        sys.exit("There are changes that are not in a commit. Commit them first.")
    number_file, notes_file = folder / release.NUMBER_FILE, folder / release.NOTES_FILE
    old, text = release.number(number_file.read_text(encoding="utf-8")), notes_file.read_text(encoding="utf-8")
    if not old:
        sys.exit(f"There is no number like 1.2.3 in {release.NUMBER_FILE}.")
    if git(folder, "rev-parse", "--verify", "-q", MAIN, ok=False):
        if git(folder, "merge-base", "--is-ancestor", MAIN, "HEAD", ok=False) is None:
            sys.exit("main has commits that are not here. Merge main into this branch first, so that the number follows the newest one.")
        if raised_here(folder, old):
            sys.exit(f"The number is raised already: {raised_here(folder, old)} on main, {old} here.")
    parts = release.sections(text)
    if not parts.get(release.UNRELEASED):
        sys.exit(f'Write what is new in {release.NOTES_FILE} first, below "## {release.UNRELEASED}": one line for each note, "- " and plain words.\n'
                 f"Are your notes below {old}, because another branch has taken that number too? Move them back below Unreleased.")
    if not_a_note(text):
        sys.exit(f'The box would not show this line of {release.NOTES_FILE}: "{not_a_note(text)}"\nStart each note with "- ", and go on with two spaces.')
    new = raised(old, level)
    if new in parts:
        sys.exit(f"{release.NOTES_FILE} has a part for {new} already.")
    number_file.write_text(new + "\n", encoding="utf-8")
    notes_file.write_text(with_number(text, new, time.strftime("%Y-%m-%d")), encoding="utf-8")
    try:
        git(folder, "commit", "-q", "-m", f"Version {new}", "--", release.NUMBER_FILE, release.NOTES_FILE)
    except SystemExit:  # for example a hook of git: as it was before
        number_file.write_text(old + "\n", encoding="utf-8")
        notes_file.write_text(text, encoding="utf-8")
        raise
    print(f"{old} -> {new}. The box will show:")
    for note in parts[release.UNRELEASED]:
        print("  - " + note)
    print("It is in a commit. Now merge the branch into main.")


def tag(folder):
    """The tag belongs to the commit that brought the number to main: the merge."""
    if git(folder, "rev-parse", "--abbrev-ref", "HEAD") != "main":
        sys.exit("The tag belongs to the merge. Go to the branch main first.")
    number = release.number(git(folder, "show", f"HEAD:{release.NUMBER_FILE}", ok=False))
    if not number:
        sys.exit(f"There is no number like 1.2.3 in {release.NUMBER_FILE}.")
    name, commit = f"v{number}", git(folder, "log", "-1", "--first-parent", "--format=%H", "--", release.NUMBER_FILE)
    if git(folder, "rev-parse", "--verify", "-q", f"refs/tags/{name}", ok=False):
        sys.exit(f"The tag {name} is there already.")
    git(folder, "tag", "-a", name, "-m", f"Version {number}", commit)
    if len(git(folder, "rev-list", "--parents", "-n", "1", commit).split()) < 3:
        print("Note: this commit is not a merge. Use git merge --no-ff, else older releases are called test versions on the boxes.")
    print(f"{name} is the commit {commit[:7]}. To put it on GitHub: git push origin {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("level", nargs="?", choices=LEVELS)
    what.add_argument("--tag", action="store_true")
    args = parser.parse_args()
    folder = Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
    if not (folder / release.NUMBER_FILE).exists() or not (folder / release.NOTES_FILE).exists():
        sys.exit("Run it in the project folder.")
    if args.tag:
        tag(folder)
    else:
        bump(folder, args.level)


if __name__ == "__main__":
    main()
