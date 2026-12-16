"""Soloist on the Status page: the installed build, whether a newer one exists, and updating it.

The updater (bin/dac-update) does the work. This module starts it, so the web page never waits for a
download. A check downloads the archive and compares it with the installed one, without installing.
"""
import subprocess
from pathlib import Path

from .common import ApiError, installed, read_config, run

UPDATER = "/usr/local/sbin/dac-update"
STATE_DIR = Path("/var/lib/spotify-dac")
CHECK_FILE = STATE_DIR / "soloist.check"
LAST_CHECK = STATE_DIR / "soloist.last-check"
UPDATE_UNIT = "spotify-dac-soloist-update"


def parse_check(text):
    """The answer of a check: "newer", "up-to-date", or None when no check has run."""
    value = (text or "").strip()
    return value if value in ("newer", "up-to-date") else None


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
    try:
        check = parse_check(CHECK_FILE.read_text(encoding="utf-8"))
    except OSError:
        check = None
    try:
        checked_at = int(LAST_CHECK.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        checked_at = None
    return 200, {"available": available(), "installed": installed_version(), "check": check,
                 "checked_at": checked_at, "updating": update_running()}


def post_check(req):
    if update_running():
        raise ApiError(409, "An update is running; wait for it to finish")
    rc, _, err = run([UPDATER, "--trigger", "manual", "--only", "soloist", "--check"], timeout=180)
    if rc != 0:
        raise ApiError(502, "The check failed: " + (err.strip() or "see the update log"))
    return get_soloist(req)


def post_update(req):
    if update_running():
        raise ApiError(409, "An update is already running")
    # a transient unit runs the updater in the background; the page reads the log while it runs
    rc, _, err = run(["systemd-run", "--unit=" + UPDATE_UNIT, "--collect",
                      UPDATER, "--trigger", "manual", "--only", "soloist", "--force"], timeout=20)
    if rc != 0:
        raise ApiError(502, "Could not start the update: " + err.strip())
    return 202, {"started": True}
