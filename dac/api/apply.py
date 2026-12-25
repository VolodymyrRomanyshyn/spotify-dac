"""Saves settings that the app changes, and makes the services follow them (the rules are in setup/services.py)."""
import os
import time
from typing import NamedTuple

from .. import files, settings
from ..setup import services
from .common import ApiError, systemctl

CASE_SERVICES = {"nespi-fan": "fan", "nespi-power": "power switch"}
CHECK_SECONDS = 2  # a program that cannot use its pin stops right after its start
WATCHER = "spotify-dac-netwatch"
# what the user is told; the rest is done without a word, unless it fails
TOLD = {
    ("soloist", "start"): "Spotify on", ("soloist", "restart"): "Spotify restarted", ("soloist", "stop"): "Spotify off",
    ("nespi-fan", "start"): "fan on", ("nespi-fan", "restart"): "fan restarted", ("nespi-fan", "stop"): "fan off",
    ("nespi-power", "start"): "power switch on", ("nespi-power", "restart"): "power switch restarted",
    ("nespi-power", "disable"): "power switch off from the next start of the box",
    ("spotify-dac-airplay", "stop"): "AirPlay off",
}


class Saved(NamedTuple):
    old: dict     # every setting before
    new: dict
    done: list    # texts for the user
    failed: list  # services


def as_text(value):
    """A value from the app as it is stored. "" is for what can be no setting; every rule refuses it."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or isinstance(value, float) and not value.is_integer():
        return ""
    return str(int(value))


def save(changes, api_key=None):
    try:
        if api_key is not None:
            settings.check_api_key(api_key)
        old, new = settings.save(changes)
    except settings.SettingError as err:
        raise ApiError(400, str(err))
    changed = different(old, new)
    if api_key is not None:
        settings.write_api_key(api_key)
        changed.add("SOLOIST_API_KEY")
    return Saved(old, new, *follow(old, new, changed))


def different(old, new):
    return {key for key in new if new[key] != old[key]}


def follow(old, new, changed):
    todo = services.follow(old, new, changed)
    done, failed = [], []
    for name, action in todo:
        # "restart" starts too. The watcher may be the program that runs this, for the setup page of the hotspot: it cannot wait for its own end.
        command = {"start": ["restart"], "stop": ["stop", *(["--no-block"] if name == WATCHER else [])]}.get(action, [action])
        try:
            ok, detail = systemctl(*command, f"{name}.service")
        except ApiError as err:
            ok, detail = False, err.message
        if not ok:
            failed.append(name)
            done.append(f"{services.NAMES.get(name, name)}: {action} failed: {detail}")
        elif (name, action) in TOLD and (action == "restart" or (name, "restart") not in todo):
            done.append(TOLD[name, action])
    started = [name for name, action in todo if name in CASE_SERVICES and action in ("start", "restart") and name not in failed]
    if started:
        time.sleep(CHECK_SECONDS * float(os.environ.get("SPOTIFY_DAC_SECONDS", "1")))
        failed += [name for name in started if not systemctl("is-active", "--quiet", f"{name}.service")[0]]
    return done, failed


def undo(saved):
    """Puts the settings from before back, when a service does not work with the new ones."""
    changed = different(saved.old, saved.new)
    with files.settings_lock():
        settings.write({key: saved.old[key] for key in changed})
    follow(saved.new, saved.old, changed)
    enabled = services.wanted(saved.old)[0]
    for name in saved.failed:
        if not enabled[name]:
            systemctl("stop", f"{name}.service")  # systemd would try to start it again and again
