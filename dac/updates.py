"""The versions of the box in the app: is there a newer one on GitHub, update to it, go back to the one before.

Runs in the helper, as root: the project folder belongs to somebody else. The work is done by dac/setup, in a service of its own:
it restarts the web interface and the helper on the way. What it does and how it ended is in its record (dac/setup/record.py),
which is all that this module reads.
"""
import re
import threading
import time
from urllib.parse import urlsplit

from . import paths, release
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


def begin(stage, command, to=None, kind=None, prepare=lambda: None):
    """Starts "dac <command>". prepare(): what must be done before, when nothing else is running. An ApiError of it stops everything."""
    with _lock:
        if record.running():
            raise ApiError(409, "An update or a setup is already running")
        prepare()
        return _begin_alone(stage, command, to, kind)


def _begin_alone(stage, command, to, kind):
    old = source.installed()
    try:  # so that the app has something to show until the setup writes the record itself
        before = record.read() or {}
        record.write({"state": "running", "stage": stage, "reason": None, "from": old.commit if old else None, "to": to,
                      "at": int(time.time()), "kind": kind, "restart_box": before.get("restart_box")})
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


class _Names:
    """What the app calls a version: "1.2.0". One that is no release has its commit too, because others have the same number:
    "1.2.0 (test version a1b2c3d)". One from before the numbers has only its commit."""

    def __init__(self, folder=None):
        """folder: the clone. Without it only the installed versions have a number, and nobody can say which one is a release."""
        self.folder = folder
        self.releases = source.releases(folder) if folder else None
        self.installed = {}
        for link in (paths.PREVIOUS, paths.CURRENT):
            version = source.read_version(link)
            if version:
                self.installed[version.commit] = source.number(link)

    def number(self, commit):
        if commit not in self.installed and self.folder:
            self.installed[commit] = release.number(source.at_commit(self.folder, commit, release.NUMBER_FILE))
        return self.installed.get(commit)

    def of(self, commit, changed=False):
        """changed: with changes that are in no commit."""
        number = self.number(commit) if commit else None
        if not number or self.releases is None or commit in self.releases and not changed:
            return number or _short(commit)
        return f"{number} (test version {_short(commit)})"

    def of_version(self, version):
        return self.of(version.commit, changed=version.id != version.commit[:12])

    def beside(self, commit, other):
        """For a version that is shown next to another one: never the same name for both."""
        name = self.of(commit)
        return f"{name} ({_short(commit)})" if name and name == other and _short(commit) not in name else name


def _status(names=None):
    last = record.read()
    busy = record.running()
    names = names or _Names()
    result = None
    if last and not busy and not last.get("kind"):  # the setup page shows its own
        old, new = last.get("from"), last.get("to")
        result = {"state": last["state"], "reason": last.get("reason"), "works": last.get("works", False), "at": last["at"],
                  "from": _short(old), "to": _short(new), "from_name": names.beside(old, names.of(new)), "to_name": names.of(new),
                  "notes": _notes_of_result(names, last["state"], old, new)}
    before = source.read_version(paths.PREVIOUS) if versions.linked(paths.PREVIOUS) else None
    current = source.installed()
    return {"updating": busy, "stage": last.get("stage") if busy and last else None, "last_update": result,
            "installer": record.needs_restart(last),  # the name is from the time when the installer had to run by hand
            "previous": {"version": _short(before.commit), "subject": before.subject, "name": _name_of_previous(names, before, current)} if before else None}


def _name_of_previous(names, before, current):
    if before.id != before.commit[:12]:
        return names.of_version(before)
    return names.beside(before.commit, names.of_version(current) if current else None)


def _notes_of_result(names, state, old, new):
    """What is new since the last update, from the files of the installed version."""
    version = source.installed()
    if state != "installed" or not version or version.commit != new or old == new:
        return []
    before = source.read_version(paths.PREVIOUS)
    return release.news(source.notes(paths.CURRENT), names.number(old), source.notes(paths.PREVIOUS) if before and before.commit == old else None)


def _checked_at():
    try:
        return int(paths.CHECKED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _is_newer(folder, one, other):
    """Whether one version was made from the other. After going back, "previous" is the newer one. Of two branches none is."""
    try:
        source.git(folder, "merge-base", "--is-ancestor", other, one)
    except SetupError:
        return False  # also for a version that this clone does not have
    return one != other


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


def _known(folder, names):
    """The version in use, and the newer one that the clone knows of since the last check. Does not ask GitHub."""
    branch = source.branch_of(folder)
    version = source.installed()
    current = version.commit if version else source.git(folder, "rev-parse", "HEAD")
    name = names.of_version(version) if version else names.of(current)
    latest, subjects, notes = None, [], []
    try:
        latest = source.git(folder, "rev-parse", "--verify", "-q", f"origin/{branch}")
        # commits that only this clone has are not an update
        subjects = source.git(folder, "log", "--format=%s", f"{current}..{latest}").splitlines()
    except SetupError:
        pass  # this branch was never fetched
    if subjects:
        notes = release.news(source.at_commit(folder, latest, release.NOTES_FILE), names.number(current),
                             source.notes(paths.CURRENT) if version else source.at_commit(folder, current, release.NOTES_FILE))
    before = source.read_version(paths.PREVIOUS)
    subject = version.subject if version else source.git(folder, "log", "-1", "--format=%s")
    return {"name": name, "latest_name": names.beside(latest, name) if subjects else names.of(latest), "notes": notes,
            "subject": subject, "repository": _repository(folder), "previous_is_newer": before is not None and _is_newer(folder, before.commit, current), "branch": branch, "current": current[:7], "latest": _short(latest), "source": str(folder),
            "update_available": bool(subjects), "count": len(subjects), "commits": subjects[:10], "checked_at": _checked_at()}


def state():
    """The state of an update and the last known answer from GitHub: quick, and it works without internet."""
    info = _status()
    if info["updating"]:  # asked once: it may end at any moment, and the answer must be of one kind
        return info
    try:
        folder = source.clone_folder()
        names = _Names(folder)
        return dict(_status(names), **_known(folder, names))
    except SetupError as err:
        return dict(info, error=err.reason)


def look():
    """Asks GitHub for a newer version. Runs only when the user presses the button."""
    info = _status()
    if info["updating"]:
        return dict(info, update_available=False, commits=[])
    try:
        folder = source.clone_folder()
        source.fetch(folder, source.branch_of(folder))
        names = _Names(folder)
        return dict(_status(names), **_known(folder, names))
    except SetupError as err:
        raise ApiError(502, err.reason)


def update():
    try:
        source.clone_folder()
    except SetupError as err:
        raise ApiError(409, err.reason)
    return begin("download", ["update"])


def rollback():
    version = source.read_version(paths.PREVIOUS) if versions.linked(paths.PREVIOUS) else None
    if version is None:
        raise ApiError(409, "There is no version to go back to")
    return begin("back", ["rollback", "--yes"], to=version.commit)
