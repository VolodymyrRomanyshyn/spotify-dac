"""AirPlay receiver (shairport-sync, a systemd service running as the soloist user).

Settings decides whether AirPlay is allowed (AIRPLAY_ENABLED). The Playing screen starts and stops the
receiver. The receiver is never started at boot: the user turns it on in the app.
"""
import pwd

from .. import settings
from . import spotify
from .common import systemctl, SOLOIST_CTL, SOLOIST_USER, ApiError, installed, run

UNIT = "spotify-dac-airplay.service"


def _env():
    uid = pwd.getpwnam(SOLOIST_USER).pw_uid
    return ["runuser", "-u", SOLOIST_USER, "--", "env", f"XDG_RUNTIME_DIR=/run/user/{uid}"]


def is_active():
    _, active, _ = run(["systemctl", "is-active", UNIT], timeout=10)
    return active.strip() == "active"


def playing():
    """True while an Apple device streams into the DAC (the stream belongs to shairport-sync and is not corked)."""
    try:
        env = _env()
    except KeyError:
        return False
    rc, out, _ = run(env + ["pactl", "list", "sink-inputs"], timeout=10)
    if rc != 0:
        return False
    return any("shairport" in block.lower() and "Corked: no" in block for block in out.split("Sink Input #")[1:])


def set_volume(percent):
    """Sets the volume of the AirPlay stream in the soloist session. True when a stream was found."""
    try:
        env = _env()
    except KeyError:
        return False
    rc, out, _ = run(env + ["pactl", "list", "sink-inputs"], timeout=10)
    if rc != 0:
        return False
    changed = False
    for block in out.split("Sink Input #")[1:]:
        index = block.split("\n", 1)[0].strip()
        if index.isdigit() and "shairport" in block.lower():
            rc2, _, _ = run(env + ["pactl", "set-sink-input-volume", index, f"{int(percent)}%"], timeout=10)
            changed = changed or rc2 == 0
    return changed


def get_airplay(req):
    active = is_active()
    return 200, {
        "installed": installed("airplay"),
        "enabled": settings.is_on("AIRPLAY_ENABLED"),
        "active": active,
        "playing": playing() if active else False,
        "name": settings.current()["DEVICE_NAME"] + " AirPlay",
    }


def post_airplay(req):
    """Home: turn the receiver on (radio and Spotify stop) or off."""
    on = req.json().get("on")
    if not isinstance(on, bool):
        raise ApiError(400, "on must be true or false")
    if on:
        if not settings.is_on("AIRPLAY_ENABLED"):
            raise ApiError(409, "AirPlay is not allowed: turn it on in Settings first")
        from .radio import stop_playback  # local import: radio imports this module
        stop_playback()
        spotify.end_jump()
        run(SOLOIST_CTL + ["pause"], timeout=10)  # Spotify pauses; it may already be paused
        ok, detail = systemctl("start", UNIT)
        if not ok:
            raise ApiError(502, f"AirPlay did not start: {detail}")
    else:
        ok, detail = systemctl("stop", UNIT)
        if not ok:
            raise ApiError(502, f"AirPlay did not stop: {detail}")
    return 200, {"active": is_active()}
