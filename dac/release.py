"""The number of a version and what is new in it: the files VERSION and CHANGELOG.md. How a number is raised: docs/versions.md."""
import re

NUMBER_FILE, NOTES_FILE = "VERSION", "CHANGELOG.md"
UNRELEASED = "Unreleased"
PART = r"(?:0|[1-9]\d{0,5})"
NUMBER = re.compile(rf"{PART}\.{PART}\.{PART}")
TITLE = re.compile(rf"## ({UNRELEASED}|{NUMBER.pattern})(?: .*)?")


def number(text):
    """The number in the text of a VERSION file, or None."""
    text = (text or "").strip()
    return text if NUMBER.fullmatch(text) else None


def order(found):
    """For comparing: 1.10.0 is newer than 1.9.0."""
    return tuple(int(part) for part in found.split("."))


def sections(text):
    """{"Unreleased" or a number: [its notes]}, in the order of the file. A note starts with "- "; an indented line goes on with it."""
    found, notes = {}, None
    for line in (text or "").splitlines():
        title = TITLE.fullmatch(line.rstrip())
        if title:
            notes = found.setdefault(title.group(1), [])
        elif line.startswith("#"):
            notes = None
        elif notes is not None and line.startswith("- ") and line[2:].strip():
            notes.append(line[2:].strip())
        elif notes and line.startswith("  ") and line.strip():
            notes[-1] += " " + line.strip()
    return found


def news(text, since, seen=None):
    """What the changelog "text" tells to somebody who has the version "since", as [{"number", "notes"}]. The number is None for what is
    not released yet. seen: the changelog of the version that they have. Without a number to start from it is only the newest one."""
    parts = sections(text)
    known = sections(seen).get(UNRELEASED, [])
    found = [{"number": None, "notes": [note for note in parts.get(UNRELEASED, []) if note not in known]}]
    numbers = [title for title in parts if title != UNRELEASED]
    newer = [one for one in numbers if order(one) > order(since)] if since else numbers[:1]
    found += [{"number": one, "notes": parts[one]} for one in newer]
    return [part for part in found if part["notes"]]
