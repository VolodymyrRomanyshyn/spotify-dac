"""The record of the last installation, update or going back. The setup writes it, and the app shows it.

state: running (with its stage, the name of a step in steps.py), installed or failed. A run that ended without a result
(a power cut, a crash) is found by its lock: nobody holds it any more.
"""
import contextlib
import fcntl
import json
import os
import time

from .. import files, paths

START_SECONDS = 20    # from the button until the setup has its lock
FINISH_SECONDS = 600  # after a power cut in the middle of the switch, the next start of the box finishes it
BOOT_SECONDS = 300    # so long after its start the box may still be about to finish: it waits for the network first


class Busy(Exception):
    """Another installation, update or going back is running."""


def just_started():
    try:
        return float((files.read(paths.real("/proc/uptime")) or "").split()[0]) < BOOT_SECONDS
    except (IndexError, ValueError):
        return False


def boot_id():
    return (files.read(paths.real("/proc/sys/kernel/random/boot_id")) or "").strip()


def write(record):
    text = json.dumps(record)
    try:
        files.write(paths.RECORD, text)
        paths.RECORD_FALLBACK.unlink(missing_ok=True)
    except OSError:
        files.write(paths.RECORD_FALLBACK, text)  # a full disk; /run is in memory


def _read(path):
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        return record if isinstance(record, dict) and "state" in record and "at" in record else None
    except (OSError, ValueError):
        return None


def read():
    found = [record for record in (_read(paths.RECORD), _read(paths.RECORD_FALLBACK)) if record]
    return settle(max(found, key=lambda record: record["at"], default=None))


def settle(record):
    """A run that is over without a result has failed."""
    if not record or record["state"] != "running" or locked():
        return record
    unfinished = paths.SWITCHING.exists() or paths.UNDO.exists()
    if time.time() - record["at"] < (FINISH_SECONDS if unfinished else START_SECONDS) or unfinished and just_started():
        return record
    reason = ("It stopped in the middle. Restart the box to finish it." if unfinished
              else "It stopped before it was finished. Nothing was changed.")
    return dict(record, state="failed", reason=reason)


def running():
    record = read()
    return locked() or bool(record) and record["state"] == "running"


def needs_restart(record):
    """A boot setting was changed, and the box has not been restarted since."""
    return bool(record and record.get("restart_box") and record["restart_box"] == boot_id())


# ---------- one at a time ----------

def locked():
    try:
        with open(paths.LOCK, "rb") as handle:  # only to look: a try to take it would be in the way of the setup
            info = os.fstat(handle.fileno())
    except OSError:
        return False
    entry = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    locks = files.read(paths.real("/proc/locks"))
    if locks is not None:
        return any(entry in line.split() for line in locks.splitlines())
    try:  # no Linux
        with take():
            return False
    except Busy:
        return True


@contextlib.contextmanager
def take():
    """The lock of the setup. It goes on in the program that this one becomes (exec), see pass_on()."""
    paths.LOCK.parent.mkdir(parents=True, exist_ok=True)
    given = os.environ.pop("SPOTIFY_DAC_LOCK", "")
    handle = os.fdopen(int(given), "ab") if given else files.open_lock(paths.LOCK)
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("An installation or an update is running already.") from None
        yield handle


def pass_on(handle):
    """For the environment of the program that continues with the lock."""
    os.set_inheritable(handle.fileno(), True)
    return {"SPOTIFY_DAC_LOCK": str(handle.fileno())}
