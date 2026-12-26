"""Why the box is about to be gone, for the open pages: "off", "restart" (the whole box), or "app" (only this server restarts).

A restart, and "poweroff" in a terminal: systemd stops this server, and still answers it, because the server is stopped before
the message bus and before the network. The power switch of the case is different: nothing is stopped, the power is cut at the
end. So nespi-power leaves a note and sends SIGUSR1.
"""
import subprocess

from .. import paths
from . import events

TARGETS = {"poweroff.target": "off", "halt.target": "off", "reboot.target": "restart", "kexec.target": "restart", "soft-reboot.target": "restart"}


def switched_off():
    """What nespi-power has noted, or None. The note is gone after the next start."""
    try:
        return "off" if paths.LEAVING.read_text(encoding="utf-8").strip() == "off" else None
    except (OSError, ValueError):
        return None


def tell():
    """The switch of the case was used, now or before this server started."""
    if switched_off():
        events.feed.tell("leaving", "off")


def why():
    """While this server is being stopped."""
    try:
        jobs = subprocess.run(["systemctl", "list-jobs", "--no-legend", "--plain"], capture_output=True, text=True, timeout=3, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        jobs = ""
    return next((TARGETS[word] for word in jobs.split() if word in TARGETS), None) or switched_off() or "app"
