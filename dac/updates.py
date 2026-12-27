"""The versions of the box in the app: is there a newer one on GitHub, update to it, go back to the one before.

Runs in the helper, as root: the project folder belongs to somebody else. The work is done by dac/setup, in a service of its own:
it restarts the web interface and the helper on the way. What it does and how it ended is in its record (dac/setup/record.py),
which is all that this module reads.
"""
import re
import threading
import time
from urllib.parse import urlsplit

from . import paths
from .setup import record, source, versions
from .setup.engine import SetupError
from .system import ApiError, run

SERVICE = "spotify-dac-update"
_lock = threading.Lock()  # two requests at once: only one starts something


def _start(command):
    """Starts "dac <command>" so that it goes on when this service is restarted."""
    rc, out, err = run(["systemd-run", f"--unit={SERVICE}", "--collect", "--quiet", "/usr/bin/python3", "-B",
                        str(paths.CURRENT.resolve() / "bin/dac"), *command], timeout=30)
    if rc != 0:
        print(f"update: systemd-run: {err.strip() or out.strip()}", flush=True)
        raise ApiError(500, "The update could not be started. Try again, or restart the box.")


def _begin(stage, command, to=None):
    with _lock:
        return _begin_alone(stage, command, to)


def _begin_alone(stage, command, to):
    if record.running():
        raise ApiError(409, "An update is already running")
    old = source.installed()
    try:  # so that the app has something to show until the setup writes the record itself
        before = record.read() or {}
        record.write({"state": "running", "stage": stage, "reason": None, "from": old.commit if old else None, "to": to,
                      "at": int(time.time()), "restart_box": before.get("restart_box")})
    except OSError as err:
        print(f"update: {err}", flush=True)
        raise ApiError(507, "The update cannot be saved on the box. Check the free disk space.")
    try:
        _start(command)
    except ApiError as err:
        record.write({**record.read(), "state": "failed", "stage": None, "reason": err.message, "at": int(time.time())})
        raise
    return {"started": True}


def _short(commit):
    return commit[:7] if commit else None


def _status():
    last = record.read()
    busy = record.running()
    result = None
    if last and not busy:
        result = {"state": last["state"], "reason": last.get("reason"), "works": last.get("works", False), "at": last["at"],
                  "from": _short(last.get("from")), "to": _short(last.get("to"))}
    before = source.read_version(paths.PREVIOUS) if versions.linked(paths.PREVIOUS) else None
    return {"updating": busy, "stage": last.get("stage") if busy and last else None, "last_update": result,
            "installer": record.needs_restart(last),  # the name is from the time when the installer had to run by hand
            "previous": {"version": _short(before.commit), "subject": before.subject} if before else None}


def _checked_at():
    try:
        return int(paths.CHECKED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _is_newer(folder, one, other):
    """Whether one version was made after the other. After going back, "previous" is the newer one."""
    try:
        return bool(source.git(folder, "log", "-1", "--format=%h", f"{other}..{one}"))
    except SetupError:
        return False  # a version that this clone does not have


def web_address(remote):
    """The page of the project for the address that git downloads from, or None. Never with a name or a password that is in there."""
    if "://" not in remote:  # git@github.com:owner/project.git
        host, _, path = remote.partition(":")
        remote = f"ssh://{host}/{path}" if path else ""
    try:
        parts = urlsplit(remote)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return None
    path = parts.path.strip("/").removesuffix(".git")
    if parts.scheme not in ("https", "http", "ssh", "git") or not re.fullmatch(r"[\w-]+(\.[\w-]+)+", host) or not re.fullmatch(r"[\w.~/-]+", path):
        return None  # a folder, for example
    return f"https://{host}{f':{port}' if port and parts.scheme == 'https' else ''}/{path}"


def _repository(folder):
    try:
        return web_address(source.git(folder, "config", "--get", "remote.origin.url"))
    except SetupError:
        return None  # a clone without an origin


def _known(folder):
    """The version in use, and the newer one that the clone knows of since the last check. Does not ask GitHub."""
    branch = source.branch_of(folder)
    version = source.installed()
    current = version.commit if version else source.git(folder, "rev-parse", "HEAD")
    latest, subjects = None, []
    try:
        latest = source.git(folder, "rev-parse", "--verify", "-q", f"origin/{branch}")
        # commits that only this clone has are not an update
        subjects = source.git(folder, "log", "--format=%s", f"{current}..{latest}").splitlines()
    except SetupError:
        pass  # this branch was never fetched
    before = source.read_version(paths.PREVIOUS)
    subject = version.subject if version else source.git(folder, "log", "-1", "--format=%s")
    return {"subject": subject, "repository": _repository(folder), "previous_is_newer": before is not None and _is_newer(folder, before.commit, current), "branch": branch, "current": current[:7], "latest": _short(latest), "source": str(folder),
            "update_available": bool(subjects), "count": len(subjects), "commits": subjects[:10], "checked_at": _checked_at()}


def state():
    """The state of an update and the last known answer from GitHub: quick, and it works without internet."""
    info = _status()
    if not info["updating"]:
        try:
            info.update(_known(source.clone_folder()))
        except SetupError as err:
            info["error"] = err.reason
    return info


def look():
    """Asks GitHub for a newer version. Runs only when the user presses the button."""
    info = _status()
    if info["updating"]:
        return dict(info, update_available=False, commits=[])
    try:
        folder = source.clone_folder()
        source.fetch(folder, source.branch_of(folder))
        return dict(info, **_known(folder))
    except SetupError as err:
        raise ApiError(502, err.reason)


def update():
    try:
        source.clone_folder()
    except SetupError as err:
        raise ApiError(409, err.reason)
    return _begin("download", ["update"])


def rollback():
    version = source.read_version(paths.PREVIOUS) if versions.linked(paths.PREVIOUS) else None
    if version is None:
        raise ApiError(409, "There is no version to go back to")
    return _begin("back", ["rollback", "--yes"], to=version.commit)
