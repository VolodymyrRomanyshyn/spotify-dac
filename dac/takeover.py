"""What the web interface keeps for itself moved to folders of its own when it stopped being root (paths.APP_STATE, APP_RUN).

So that an update, or going back to a version from before that, changes neither the level nor what plays: the files go along.
This module can go when no box has a version from before the helper any more.
"""
import contextlib
import json
import os

from . import files, paths

OLD_LEVEL = paths.RUN / "spotify-dac-level.env"
OLD_MARK, MARK = paths.RUN / "spotify-dac-volume-started", paths.APP_RUN / "started"
MOVED = ((paths.STATE / "volume.json", paths.APP_STATE / "volume.json"),
         (paths.RUN / "spotify-dac-radio.json", paths.APP_RUN / "radio.json"),
         (OLD_MARK, MARK))  # the mark is the last one


def take():
    """At the start of the web interface: its files of the version before, when that one has run since the last boot."""
    if not OLD_MARK.exists():
        return
    if MARK.exists() and max(old.stat().st_mtime for old, _ in MOVED if old.exists()) <= MARK.stat().st_mtime:
        return  # taken already, and the version before has written nothing since then
    for old, new in MOVED:
        with contextlib.suppress(OSError):
            if old.exists():
                files.write(new, old.read_bytes())
            else:
                new.unlink(missing_ok=True)


def give_back():
    """By root, before a version from before the helper starts. The web interface does not run now, but its files were written
    by a user who is not root: no link is followed, and only what these files can have in them is copied."""
    found = {old: _read(new) for old, new in MOVED[:2]}
    level, radio = found[MOVED[0][0]], found[MOVED[1][0]]
    percent = level.get("percent") if isinstance(level, dict) else None
    if isinstance(percent, int) and 0 <= percent <= 100:
        files.write(MOVED[0][0], json.dumps({"percent": percent}))
        files.write(OLD_LEVEL, f"DEFAULT_VOLUME={percent}\n")
    if _is_choice(radio):
        files.write(MOVED[1][0], json.dumps({key: radio[key] for key in ("station", "url", "addresses")}))
    else:
        MOVED[1][0].unlink(missing_ok=True)
    if MARK.exists():
        files.write(OLD_MARK, "")
    for _, new in MOVED:
        with contextlib.suppress(OSError):  # a folder, for example: it does no harm there
            new.unlink()


def forget():
    """By root, after an update that works: the old files would be wrong the next time somebody reads them."""
    if MARK.exists():
        for path in (*(old for old, _ in MOVED), OLD_LEVEL):
            path.unlink(missing_ok=True)


def _is_choice(radio):
    """What dac/sources/radio.py writes about the station that should play."""
    return (isinstance(radio, dict) and all(isinstance(radio.get(key), str) for key in ("station", "url"))
            and isinstance(radio.get("addresses"), list) and all(isinstance(url, str) for url in radio["addresses"]))


def _read(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            return json.loads(handle.read(65536))
    except (OSError, ValueError, RecursionError):
        return None
