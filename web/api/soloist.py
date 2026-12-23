"""Soloist on the Settings page: the installed build, whether a newer one exists, and updating it.

The updater (bin/dac-update) does the work. This module starts it, so the web page never waits for a
download. A check downloads the archive and compares it with the installed one, without installing.
The updater records each install run in RESULT_FILE, so the page can show the progress and the result.
"""
import re
from pathlib import Path

from .common import ApiError, installed, read_config, run

UPDATER = "/usr/local/sbin/dac-update"
STATE_DIR = Path("/var/lib/spotify-dac")
CHECK_FILE = STATE_DIR / "soloist.check"
RESULT_FILE = STATE_DIR / "soloist.update"
PROC = Path("/proc")
UPDATE_UNIT = "spotify-dac-soloist-update"


def parse_check(text):
    """The answer of a check: "newer", "up-to-date", or None when no check has run."""
    value = (text or "").strip().split("\n")[0].strip()
    return value if value in ("newer", "up-to-date") else None


def short_version(line):
    """The number in "soloist 2.0.0.40 build 1797616883 (20261218) ...", or None."""
    found = re.match(r"soloist (\d[\w.]*)", (line or "").strip())
    return found.group(1) if found else None


def parse_result(text):
    """The updater's record of its last install run (key=value lines) as a dict, or None."""
    values = dict(line.split("=", 1) for line in (text or "").splitlines() if "=" in line)
    if values.get("state") not in ("running", "installed", "unchanged", "failed"):
        return None
    number = {key: int(values[key]) if values.get(key, "").isdigit() else None for key in ("pid", "at")}
    return {"state": values["state"], "stage": values.get("stage") or None, "reason": values.get("reason") or None,
            "from": short_version(values.get("from")), "to": short_version(values.get("to")), **number}


def updater_alive(pid):
    """True while the updater with this process id runs (the id alone could belong to a later process)."""
    try:
        return b"dac-update" in (PROC / str(pid) / "cmdline").read_bytes()
    except OSError:
        return False


def read_text(path):
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def checked_at():
    """When a check or an update last compared the builds. The updater writes CHECK_FILE only then, while its
    own soloist.last-check is the time of the last try, also of one that failed."""
    try:
        return int(CHECK_FILE.stat().st_mtime)
    except OSError:
        return None


def update_state():
    """(updating, stage, last result). A run that ended without a result, such as a power cut, is a failure."""
    # the unit is asked first: a run that ends in between has then already written its result
    unit = update_running()
    result = parse_result(read_text(RESULT_FILE))
    running = result is not None and result["state"] == "running"
    if unit or (running and updater_alive(result["pid"])):
        return True, result["stage"] if running else None, None
    if running:
        result.update(state="failed", stage=None, reason="The update stopped before it finished.")
    if result:
        del result["pid"]
    return False, None, result


def installed_version():
    rc, out, _ = run(["/usr/local/bin/soloist", "--version"], timeout=10)
    return out.strip().splitlines()[0] if rc == 0 and out.strip() else "not installed"


def update_running():
    rc, out, _ = run(["systemctl", "is-active", UPDATE_UNIT], timeout=5)
    return out.strip() == "activating" or out.strip() == "active"


def available():
    """The Soloist section shows only when Spotify is turned on and Soloist is installed."""
    return read_config().get("SPOTIFY_ENABLED") == "yes" and installed("spotify")


def get_soloist(req):
    check_text = read_text(CHECK_FILE)
    check = parse_check(check_text)
    updating, stage, last_update = update_state()
    version = installed_version()
    return 200, {"available": available(), "installed": version, "version": short_version(version),
                 "check": check, "latest": short_version(check_text.partition("\n")[2]) if check == "newer" else None,
                 "checked_at": checked_at(),
                 "updating": updating, "stage": stage, "last_update": last_update}


def last_log_line(text):
    """The last line of the updater's output, without its time and "[dac-update:...]" prefix."""
    lines = [line for line in (text or "").splitlines() if line.strip()]
    return re.sub(r"^\S+ \[dac-update:\w+\] ", "", lines[-1]).strip() if lines else ""


def post_check(req):
    if update_state()[0]:
        raise ApiError(409, "An update is running; wait for it to finish")
    rc, _, err = run([UPDATER, "--trigger", "manual", "--only", "soloist", "--check"], timeout=180)
    if rc != 0:
        raise ApiError(502, "The check failed: " + (last_log_line(err) or "see the update log"))
    return get_soloist(req)


def post_update(req):
    if update_state()[0]:
        raise ApiError(409, "An update is already running")
    # the page must not take the result of an earlier run for the result of this one
    RESULT_FILE.unlink(missing_ok=True)
    # a transient unit runs the updater in the background; the page asks for its state while it runs
    rc, _, err = run(["systemd-run", "--unit=" + UPDATE_UNIT, "--collect",
                      UPDATER, "--trigger", "manual", "--only", "soloist", "--force"], timeout=20)
    if rc != 0:
        raise ApiError(502, "Could not start the update: " + err.strip())
    return 202, {"started": True}
