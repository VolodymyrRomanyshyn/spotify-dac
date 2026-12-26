"""Why the box is about to be gone, for the open pages:

    switching-off   the switch of the case was used. The box is still there, and may install updates first
    off             it goes now       restart   the whole box restarts       app   only this server restarts

A restart, and "poweroff" in a terminal: systemd stops this server, and still answers it, because the server is stopped before
the message bus and before the network. The switch of the case is different: nespi-power stops nothing until the end, and then
cuts the power. So it leaves a note, first "switching-off" and at the end "off", and sends SIGUSR1 when the note has come or gone.
"""
import subprocess

from .. import paths
from . import events

TARGETS = {"poweroff.target": "off", "halt.target": "off", "reboot.target": "restart", "kexec.target": "restart", "soft-reboot.target": "restart"}


def note():
    """What nespi-power has noted, or None. It takes the note back when the box stays on after all."""
    try:
        text = paths.LEAVING.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    return text if text in ("switching-off", "off") else None


def tell():
    """The note has come or gone, or was there before this server started."""
    events.feed.tell("leaving", note())


def why():
    """While this server is being stopped."""
    try:
        jobs = subprocess.run(["systemctl", "list-jobs", "--no-legend", "--plain"], capture_output=True, text=True, timeout=3, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        jobs = ""
    return next((TARGETS[word] for word in jobs.split() if word in TARGETS), None) or note() or "app"
