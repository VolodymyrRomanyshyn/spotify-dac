"""Everything that the web interface can have done as root. An action checks every value again: the web interface may be in the
hands of somebody else. So no value is ever a command, a path or the name of a service.
"""
import contextlib
import inspect
import threading
import time

from .. import apply, backup_file, network, settings, soloist, stations, updates, wizard
from ..system import ApiError, run, systemctl

SCREENS = {"save_settings": ("config",), "save_hardware": ("hardware",)}

store = network.FileStore()
wifi = network.WifiService(network.NmcliWifi(), store=store)
changing = threading.RLock()  # one change of the network at a time, and none while the watcher looks
_setup_page_used = None       # time.monotonic() of the last request from the setup page of the hotspot


def text(value, name="the value"):
    if not isinstance(value, str):
        raise ApiError(400, f"{name} must be a text")
    return value


def yes_no(value, name="the value"):
    if not isinstance(value, bool):
        raise ApiError(400, f"{name} must be true or false")
    return value


def _changes(action, changes):
    """Only settings of the app: the others say, for example, from which folder root installs updates."""
    if not isinstance(changes, dict):
        raise ApiError(400, "changes must be an object")
    for key, value in changes.items():
        if key not in settings.SETTINGS or settings.SETTINGS[key].screen not in SCREENS[action]:
            raise ApiError(400, f"{key} can't be changed here")
        text(value, key)
    return changes


# ---------- settings ----------

def save_settings(changes, api_key=None):
    return {"done": apply.save(_changes("save_settings", changes), None if api_key is None else text(api_key, "The API key")).done}


def save_hardware(changes):
    return {"done": apply.save_hardware(_changes("save_hardware", changes)).done}


def save_stations(items):
    return stations.save(items)


# ---------- services ----------

def airplay(on):
    """Only when it is allowed in the settings."""
    if yes_no(on, "on") and not settings.is_on("AIRPLAY_ENABLED"):
        raise ApiError(409, "AirPlay is not allowed: turn it on in Settings first")
    ok, detail = systemctl("start" if on else "stop", "spotify-dac-airplay.service", timeout=30)
    if not ok:
        raise ApiError(502, f"AirPlay did not {'start' if on else 'stop'}: {detail}")
    return {}


def throttled():
    """What the firmware says about power and heat; it answers only root."""
    rc, out, _ = run(["vcgencmd", "get_throttled"])
    return out.strip() if rc == 0 else ""


# ---------- the setup page ----------

def setup_start(answers, seen):
    return wizard.start(answers, text(seen, "mark"))


def setup_go_back(name):
    return wizard.go_back(text(name, "The name of the backup"))


def backup_save(title=""):
    return wizard.save(text(title, "The name"))


def backup_rename(name, title):
    return wizard.rename(text(name, "The backup"), text(title, "The name"))


def backup_look(name):
    return wizard.look_into(text(name, "The name of the backup"))


def file_make(password, app_password=""):
    return backup_file.make(text(password, "The password of the file"), text(app_password, "The password of the app"))


def file_look(file, password):
    return backup_file.look(text(file, "The file"), text(password, "The password of the file"))


def file_restore(file, password, seen):
    return backup_file.restore(text(file, "The file"), text(password, "The password of the file"), text(seen, "mark"))


def backup_delete(name):
    return wizard.delete(text(name, "The name of the backup"))


# ---------- the network ----------

def setup_page_used():
    return _setup_page_used


def _network(change, alone=True):
    """setup_page: the setup page of the hotspot asks. While somebody uses it, the box does not take the hotspot away from the
    phone to look for its own network."""
    def action(setup_page=False, **values):
        global _setup_page_used
        if yes_no(setup_page, "setup_page"):
            _setup_page_used = time.monotonic()
        _check_names(change, values)
        with changing if alone else contextlib.nullcontext():
            return change(**values)
    return action


def _check_names(function, values):
    try:
        inspect.signature(function).bind(**values)
    except TypeError as err:
        raise ApiError(400, f"wrong values: {err}")


ACTIONS = {
    "save_settings": save_settings,
    "save_hardware": save_hardware,
    "save_stations": save_stations,
    "airplay": airplay,
    "throttled": throttled,
    "network": _network(wifi.everything, alone=False),
    "network_scan": _network(lambda: {"nearby": wifi.nearby()}, alone=False),
    "network_save": _network(wifi.save),
    "network_forget": _network(wifi.forget),
    "network_move": _network(wifi.move),
    "network_switch": _network(wifi.switch),
    "hotspot": _network(lambda on: wifi.set_hotspot_on(yes_no(on, "on"))),
    "hotspot_allowed": _network(lambda allowed: wifi.set_hotspot_allowed(yes_no(allowed, "allowed"))),
    "hotspot_password": _network(wifi.set_hotspot_password),
    "update_state": updates.state,
    "update_look": updates.look,
    "update": updates.update,
    "rollback": updates.rollback,
    "setup_look": wizard.look,
    "setup_check": wizard.check_answers,
    "setup_start": setup_start,
    "setup_done": wizard.done,
    "setup_backups": wizard.backups,
    "setup_go_back": setup_go_back,
    "backup_save": backup_save,
    "backup_rename": backup_rename,
    "backup_look": backup_look,
    "backup_delete": backup_delete,
    "file_make": file_make,
    "file_look": file_look,
    "file_restore": file_restore,
    "soloist_check": soloist.check,
    "soloist_update": soloist.update,
}


def do(action, values):
    if not isinstance(action, str) or action not in ACTIONS or not isinstance(values, dict):
        raise ApiError(400, "no such action")
    _check_names(ACTIONS[action], values)
    return ACTIONS[action](**values)
