"""Code updates: see whether the GitHub branch is ahead, then pull it and reload the web UI.

Light update only: the web and radio files are copied and the web service restarts. Audio, boot
and service changes still need the installer (sudo bash install.sh from the project folder); an
update that contains such changes says so.

An update runs in the background. Each step and the result are recorded in RESULT_FILE, because the
web service that starts the update is not the one that finishes it: the restarted one does.
"""
import json
import os
import pwd
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from .common import ApiError, read_config, run

WEB_DIR = Path("/opt/spotify-dac/web")
RADIO_DIR = Path("/opt/spotify-dac/radio")
RESULT_FILE = Path("/var/lib/spotify-dac/code.update")
CHECK_FILE = Path("/var/lib/spotify-dac/code.check")  # when GitHub last answered
INSTALLER_PATHS = ("install.sh", "bin", "files", "lib")  # not copied by this update
RESTART_SECONDS = 60  # the service restarts a few seconds after the copy
INSTANCE = secrets.token_hex(8)  # tells this run of the web service from the one before the restart

_lock = threading.Lock()  # one update at a time
_unsaved = None  # a result that could not be written to RESULT_FILE, for example on a full disk


# ---------- the record of the last update ----------

def _read_record():
    if _unsaved is not None:
        return dict(_unsaved)
    try:
        record = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
        return record if isinstance(record, dict) and "state" in record else None
    except (OSError, ValueError):
        return None


def _write_record(record):
    global _unsaved
    RESULT_FILE.parent.mkdir(parents=True, exist_ok=True)
    new = RESULT_FILE.with_name(RESULT_FILE.name + ".new")
    new.write_text(json.dumps(record), encoding="utf-8")
    new.replace(RESULT_FILE)
    _unsaved = None


def _save_result(record):
    """Like _write_record, but a result that cannot be written is kept in memory: the page must still learn it."""
    global _unsaved
    try:
        _write_record(record)
    except OSError as err:
        print(f"code update: the result was not saved: {err}", flush=True)
        _unsaved = dict(record)


def settle(record, instance, now, running):
    """What a record means now. "running" and "restarting" become a result once their update is over.

    running: an update runs in this web service.
    """
    if not record or running:
        return record
    if record["state"] == "running":
        return dict(record, state="failed", reason="The update stopped before it finished.")
    if record["state"] == "restarting":
        if record.get("instance") != instance:
            return dict(record, state="installed", at=int(now))  # this is the new code, and it runs
        if now - record["at"] > RESTART_SECONDS:
            return dict(record, state="failed", reason="The web service did not restart. Restart the Pi to finish.")
    return record


def _record():
    # the lock is looked at on both sides of the read: an update may start or finish in between
    running = _lock.locked()
    record = _read_record()
    running = _lock.locked() or running
    settled = settle(record, INSTANCE, time.time(), running)
    # a missing restart is not written down: it can still come, for example when the Pi is restarted
    if settled != record and (settled["state"] == "installed" or record["state"] == "running"):
        _save_result(settled)
    return settled


def _busy(record):
    return bool(record) and record["state"] in ("running", "restarting")


# ---------- git ----------

def _source():
    """The project's git clone, recorded by the installer as SOURCE_DIR."""
    source = read_config().get("SOURCE_DIR")
    if not source or not (Path(source) / ".git").is_dir():
        raise ApiError(409, "the project folder is not known; run the installer from the cloned project once")
    return source


def _git(source, *args, timeout=60):
    """Run git as the owner of the clone, so pulls leave no root-owned files behind."""
    owner = pwd.getpwuid(os.stat(source).st_uid).pw_name
    prefix = ["runuser", "-u", owner, "--"] if os.geteuid() == 0 and owner != "root" else []
    rc, out, err = run(prefix + ["git", "-C", source, *args], timeout=timeout)
    if rc != 0:
        raise ApiError(502, "git: " + (err.strip() or out.strip() or "failed"))
    return out.strip()


def _branch(source):
    return _git(source, "rev-parse", "--abbrev-ref", "HEAD")


def _fetch(source, branch):
    try:
        _git(source, "fetch", "-q", "origin", branch, timeout=120)
    except ApiError as err:
        if "couldn't find remote ref" in err.message:
            raise ApiError(502, f'The branch "{branch}" is no longer on GitHub.')
        raise ApiError(502, "Could not reach GitHub. Check the internet connection.")
    # not the time of git's own FETCH_HEAD: a failed fetch changes that file too
    try:
        CHECK_FILE.parent.mkdir(parents=True, exist_ok=True)
        CHECK_FILE.write_text(f"{int(time.time())}\n", encoding="utf-8")
    except OSError as err:
        print(f"code update: the time of the check was not saved: {err}", flush=True)


def _checked_at():
    try:
        return int(CHECK_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _installed_commit(source, record):
    """The commit the web page runs. After a failed update the clone can be ahead of it."""
    if record and record["state"] == "failed" and record.get("from"):
        return record["from"]
    return _git(source, "rev-parse", "HEAD")


# ---------- the update ----------

def _check_starts(source):
    """The new web server must at least start; otherwise the page that could repair it would be lost."""
    rc, _, err = run([sys.executable, "-B", str(Path(source) / "web" / "server.py"), "--help"], timeout=60)
    if rc != 0:
        print("code update: the new version does not start:\n" + err, flush=True)
        raise ApiError(502, "The new version does not start on this device, so it was not installed.")


def _copy_files(source):
    # the same files the installer copies; the station list in /etc is not touched
    shutil.copytree(Path(source) / "web", WEB_DIR, dirs_exist_ok=True)
    # copy the new catalogs beside the old ones; a failed copy leaves the current catalogs untouched
    radio_new = RADIO_DIR.with_name(RADIO_DIR.name + ".new")
    radio_old = RADIO_DIR.with_name(RADIO_DIR.name + ".old")
    shutil.rmtree(radio_new, ignore_errors=True)
    shutil.copytree(Path(source) / "radio", radio_new)
    shutil.rmtree(radio_old, ignore_errors=True)
    if RADIO_DIR.exists():
        RADIO_DIR.rename(radio_old)
    radio_new.rename(RADIO_DIR)
    shutil.rmtree(radio_old, ignore_errors=True)


def _restart():
    # after a moment, so that the page can still be told about this step
    subprocess.Popen(
        # the network watcher runs from the same files; try-restart leaves it off where it is off
        ["sh", "-c", "sleep 2; systemctl try-restart spotify-dac-netwatch; systemctl restart spotify-dac-web"],
        start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _update(source, record):
    """All steps of an update. Runs in its own thread, which holds _lock."""
    def step(**changes):
        record.update(changes, at=int(time.time()))
        _write_record(record)

    def failed(reason):
        record.update(state="failed", reason=reason, at=int(time.time()))
        _save_result(record)

    try:
        branch = _branch(source)
        _fetch(source, branch)
        try:
            _git(source, "merge", "-q", "--ff-only", f"origin/{branch}")
        except ApiError as err:
            print("code update: " + err.message, flush=True)
            raise ApiError(502, "The project folder on the Pi has changes of its own, so the update cannot be applied.")
        new = _git(source, "rev-parse", "HEAD")
        changed = _git(source, "diff", "--name-only", record["from"], new, "--", *INSTALLER_PATHS)
        step(stage="check", to=new, installer=bool(changed) or record["installer"])
        _check_starts(source)
        step(stage="install")
        _copy_files(source)
        step(state="restarting", stage="restart")
        _restart()
    except ApiError as err:
        failed(err.message)
    except OSError as err:
        print(f"code update: {err}", flush=True)
        failed("The new files could not be saved. Check the free disk space.")
    except Exception:  # the page must learn about it; details go to the journal
        traceback.print_exc()
        failed("Unexpected error; see the journal of spotify-dac-web.")
    finally:
        _lock.release()


# ---------- routes ----------

def _public(record):
    """The record for the page, with short commit names."""
    if not record or _busy(record):
        return None
    return {"state": record["state"], "reason": record.get("reason"), "at": record["at"],
            "from": (record.get("from") or "")[:7] or None, "to": (record.get("to") or "")[:7] or None}


def _status(record):
    busy = _busy(record)
    return {"updating": busy, "stage": record.get("stage") if busy else None, "last_update": _public(record),
            "installer": bool(record and record.get("installer") and record["state"] == "installed")}


def _known(source, record):
    """The installed commit and the update the clone knows about since the last fetch. Does not ask GitHub."""
    branch = _branch(source)
    current = _installed_commit(source, record)
    latest, subjects = None, []
    try:
        latest = _git(source, "rev-parse", "--verify", "-q", f"origin/{branch}")
        # commits that only this clone has are not an update
        subjects = _git(source, "log", "--format=%s", f"{current}..{latest}").splitlines()
    except ApiError:
        pass  # this branch was never fetched
    return {"branch": branch, "current": current[:7], "latest": latest[:7] if latest else None, "source": source,
            "update_available": bool(subjects), "count": len(subjects), "commits": subjects[:10],
            "checked_at": _checked_at()}


def get_status(req):
    """The state of an update and the last known answer from GitHub: quick, and it works without internet."""
    record = _record()
    info = _status(record)
    if not info["updating"]:
        try:
            info.update(_known(_source(), record))
        except ApiError as err:
            info["error"] = err.message
    return 200, info


def get_update(req):
    """Asks GitHub for a newer version. Runs only when the user presses the button."""
    source = _source()
    record = _record()
    if _busy(record):
        return 200, dict(_status(record), update_available=False, commits=[])
    _fetch(source, _branch(source))
    return 200, dict(_status(record), **_known(source, record))


def post_update(req):
    if req.json().get("confirm") is not True:
        raise ApiError(400, "confirm must be true to update")
    source = _source()
    if not _lock.acquire(blocking=False):
        raise ApiError(409, "An update is already running")
    started = False
    try:
        previous = settle(_read_record(), INSTANCE, time.time(), False)
        if previous and previous["state"] == "restarting":
            raise ApiError(409, "An update is already running")
        record = {"state": "running", "stage": "download", "reason": None, "instance": INSTANCE, "to": None,
                  "from": _installed_commit(source, previous), "at": int(time.time()),
                  # stays until the installer has run, also when a later update has no such changes
                  "installer": bool(previous and previous.get("installer"))}
        try:
            _write_record(record)
        except OSError as err:
            print(f"code update: {err}", flush=True)
            raise ApiError(507, "The update cannot be saved on the Pi. Check the free disk space.")
        threading.Thread(target=_update, args=(source, record), daemon=True).start()
        started = True
    finally:
        if not started:
            _lock.release()
    return 202, {"started": True}
