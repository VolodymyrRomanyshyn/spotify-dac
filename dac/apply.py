"""Saves settings that the app changes, and makes the services follow them (the rules are in setup/services.py).

Runs in the helper, as root (dac/helper)."""
import os
import time
from typing import NamedTuple

from . import files, settings
from .setup import services
from .system import ApiError, systemctl

CASE_SERVICES = {"nespi-fan": "fan", "nespi-power": "power switch"}
CHECK_SECONDS = 2  # a program that cannot use its pin stops right after its start
# what the user is told; the rest is done without a word, unless it fails
TOLD = {
    ("soloist", "start"): "Spotify on", ("soloist", "restart"): "Spotify restarted", ("soloist", "stop"): "Spotify off",
    ("nespi-fan", "start"): "fan on", ("nespi-fan", "restart"): "fan restarted", ("nespi-fan", "stop"): "fan off",
    ("nespi-power", "start"): "power switch on", ("nespi-power", "restart"): "power switch restarted",
    ("nespi-power", "disable"): "power switch off from the next start of the box",
    ("spotify-dac-airplay", "stop"): "AirPlay off",
}


class Saved(NamedTuple):
    old: dict      # every setting before
    new: dict
    changed: set   # keys
    power: bool    # the program of the case was running before
    done: list     # texts for the user
    errors: list   # those of them that tell a failure
    stopped: set   # services that do not run with the new settings


def save(changes, api_key=None):
    try:
        if api_key is not None:
            settings.check_api_key(api_key)
        old, new, changed = settings.save(changes)
    except settings.SettingError as err:
        raise ApiError(400, str(err))
    if api_key is not None:
        settings.write_api_key(api_key)
        changed.add("SOLOIST_API_KEY")
    todo = services.follow(old, new, changed)
    power = ("nespi-power", "start") in todo and is_active("nespi-power")  # it goes on after "No case"
    return Saved(old, new, changed, power, *follow(todo))


def tell(*command):
    """systemctl, without an exception when it takes too long."""
    try:
        return systemctl(*command)
    except ApiError as err:
        return False, err.message


def is_active(name):
    return tell("is-active", "--quiet", f"{name}.service")[0]


def follow(todo):
    done, errors, stopped = [], [], set()
    for name, action in todo:
        ok, detail = tell("restart" if action == "start" else action, f"{name}.service")  # "restart" starts too
        if not ok:
            errors.append(f"{services.NAMES.get(name, name)}: {action} failed: {detail}")
            done.append(errors[-1])
            if action in ("start", "restart"):
                stopped.add(name)
        elif (name, action) in TOLD and (action == "restart" or (name, "restart") not in todo):
            done.append(TOLD[name, action])
    started = {name for name, action in todo if name in CASE_SERVICES and action in ("start", "restart")} - stopped
    end = time.monotonic() + CHECK_SECONDS * float(os.environ.get("SPOTIFY_DAC_SECONDS", "1"))
    while started and not stopped:
        stopped |= {name for name in started if not is_active(name)}
        if time.monotonic() >= end:
            break
        time.sleep(0.2)  # short: when the program of the case has stopped, nothing holds the pin that keeps it powered
    return done, errors, stopped


def undo(saved):
    """Puts the settings from before back, when a service does not work with the new ones."""
    with files.settings_lock():
        settings.write({key: saved.old[key] for key in saved.changed if key in settings.SETTINGS})
    todo = services.follow(saved.new, saved.old, saved.changed)
    if ("nespi-power", "disable") in todo:  # this change had turned the case on, and follow() lets its program go on
        tell("stop", "nespi-fan.service")   # each may hold a pin that the other one had
        # it is never stopped when it was running before: it holds the pin that keeps the case powered
        tell("restart" if saved.power else "stop", "nespi-power.service")
        if saved.old["FAN_ENABLED"] == "yes" and ("nespi-fan", "restart") not in todo:
            todo.append(("nespi-fan", "restart"))
    follow(todo)
    if "nespi-fan" in saved.stopped and saved.old["FAN_ENABLED"] == "no":
        tell("stop", "nespi-fan.service")  # systemd would try to start it again and again


def save_hardware(changes):
    """The case and its pins. When a program does not start with them, the settings from before come back."""
    saved = save(changes)
    if saved.stopped:
        undo(saved)
        names = " and the ".join(CASE_SERVICES[name] for name in sorted(saved.stopped))
        reason = "The pins of the case are free after the next start of the box." if saved.old["CASE"] != saved.new["CASE"] == "none" else "Is a pin used by something else?"
        raise ApiError(409, f"The {names} did not start with these pins, so the settings from before are back. {reason}")
    return saved
