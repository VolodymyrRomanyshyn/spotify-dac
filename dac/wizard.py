"""The setup page of the app, on the side of the helper (root): checks the answers, starts the setup, and goes back to saved settings.

The work is done by dac/setup, in a service of its own, as for an update. The answers go to it in a file that only root can read, never
in a command: everybody on the box can see those. The page may be open on several phones: only one of them starts something.
"""
import hashlib
import json
import re
import socket
import sys
from pathlib import Path

from . import console, files, paths, settings, soundcard, updates
from .api import auth
from .setup import record, state
from .setup.box import Box
from .settings import SettingError
from .system import ApiError, run

# what the page may set. The others say, for example, from which folder root installs updates
KEYS = ("DEVICE_NAME", "SPOTIFY_ENABLED", "RADIO_ENABLED", "AIRPLAY_ENABLED", "ACCENT_COLOR", "AUDIO_OUTPUT", "AUDIO_HAT_OVERLAY",
        "HOTSPOT_ENABLED", "CASE", "POWER_PIN", "RESET_PIN", "LED_PIN", "POWER_EN_PIN", "FAN_ENABLED", "FAN_PIN")
SECRETS = {"SOLOIST_API_KEY": "Soloist key", "WEB_PASSWORD": "Password", "HOTSPOT_PASSWORD": "Password of the hotspot"}
PASSWORD_LENGTH = 8
NOT_FROM_A_BACKUP = {"SOURCE_DIR", "WEB_PORT", "DAC_SINK_PATTERN"}  # where updates come from, and the address of the open page
HASH = re.compile(r"scrypt\$[0-9a-f]{32}\$[0-9a-f]{64}")
BACKUP = Path(__file__).resolve().parents[1] / "bin/dac-backup"
BACKUP_SECONDS, SAVE_SECONDS = 120, 280  # the app waits 300 for the helper. A slow card, and another backup before it
TITLE_LETTERS, MOST_TITLES, REFUSED, LOST = 40, 20, 3, "name lost"  # as in bin/dac-backup


def has_password():
    found = auth.settings()
    return bool(found.get("use_password")) and not found.get("broken")


# ---------- the answers ----------

def _title(key):
    return settings.SETTINGS[key].title if key in KEYS and settings.SETTINGS[key].title else SECRETS.get(key, "The sound card" if key in KEYS else "This")


def check_each(answers):
    if not isinstance(answers, dict):
        raise SettingError("The answers must be an object")
    for key, value in answers.items():
        if key not in KEYS and key not in settings.ANSWERS:
            raise SettingError("There is an answer to a question that nobody has asked")
        if not isinstance(value, str) or not value.isprintable():  # that also refuses what is half of a letter
            raise SettingError(f"{_title(key)}: this must be a text")
        hint = settings.not_allowed(key, value) if key in KEYS and key != "AUDIO_HAT_OVERLAY" else None
        if hint:
            raise SettingError(f"{_title(key)}: {hint}")
    if answers.get("AUDIO_HAT_OVERLAY", "") not in ("", *(overlay for overlay, _ in soundcard.HATS)):
        raise SettingError("The box does not know this sound card")
    if answers.get("WEB_USE_PASSWORD", "no") not in ("yes", "no"):
        raise SettingError("The app needs a yes or a no for its password")


def check(answers):
    """The answers as the installer takes them, with what follows from them. They may be those of some pages only: for the others the box
    stays as it is. SettingError: the text is for the user, and never has a value."""
    check_each(answers)
    given = dict(answers)
    before = settings.current()
    if given.get("AUDIO_OUTPUT") == "hat" and not given.get("AUDIO_HAT_OVERLAY"):
        raise SettingError("Choose the sound card.")
    if given.get("AUDIO_OUTPUT") != "hat":
        given.pop("AUDIO_HAT_OVERLAY", None)
    values = {**before, **given}
    given.update({key: pin for key, pin in settings.moved_pins(values, socket.gethostname()).items() if key not in given})
    if given.get("CASE") == "nespi" and before["CASE"] != "nespi":
        given["UPDATE_TRIGGER"] = "poweroff"  # without a case it was always "boot"; now there is a power switch
    _check_secrets(given, values)
    Box(None, given).check_settings()
    return given


def _check_secrets(given, values):
    """Removes those that are not used."""
    key = "".join(given.pop("SOLOIST_API_KEY", "").split())
    if values["SPOTIFY_ENABLED"] == "yes" and key:
        settings.check_api_key(key)
        given["SOLOIST_API_KEY"] = key
    elif given.get("SPOTIFY_ENABLED") == "yes" and not settings.api_key():
        raise SettingError("Paste the key, or turn Spotify off. You can add it later.")
    if values["HOTSPOT_ENABLED"] != "yes" or not given.get("HOTSPOT_PASSWORD"):
        given.pop("HOTSPOT_PASSWORD", None)
        if given.get("HOTSPOT_ENABLED") == "yes" and not paths.HOTSPOT.exists():
            settings.check_hotspot_password("")
    password = given.pop("WEB_PASSWORD", "")
    if given.get("WEB_USE_PASSWORD") == "yes":
        if len(password) < PASSWORD_LENGTH and (password or not has_password()):
            raise SettingError(f"Use at least {PASSWORD_LENGTH} characters.")
        if password:
            given["WEB_PASSWORD"] = password


# ---------- what the helper does for the page ----------

def look():
    """How far the box is: whether it is set up, and the setup that runs or was the last one."""
    last, busy = record.read(), record.running()
    ours = last if last and last.get("kind") else {}
    return {"state": state.read(), "mark": mark(last), "busy": busy,
            "run": {"kind": ours["kind"], "state": "running" if busy else ours["state"], "stage": ours.get("stage"), "reason": ours.get("reason"),
                    "at": ours["at"], "restart": record.needs_restart(ours)} if ours else None}


def mark(last):
    """Another one after each setup, update and change of a setting: so a page can tell whether its answers are still about this box."""
    values = settings.current()
    seen = [state.read(), last and last["at"], has_password(), [values[key] for key in KEYS]]
    return hashlib.sha256(json.dumps(seen).encode()).hexdigest()[:16]


def check_answers(answers):
    try:
        check(answers)
    except SettingError as err:
        raise ApiError(400, str(err))
    return {}


def still_the_same(seen):
    if mark(record.read()) != seen:
        raise ApiError(409, "The settings of the box have changed meanwhile. Load the page again.")


def start(answers, seen):
    """seen: the mark of the box when the page asked for it. When somebody else was faster, this must not go over it."""
    still_the_same(seen)
    try:
        given = check(answers)
    except SettingError as err:
        raise ApiError(400, str(err))
    return begin("setup", {"answers": given}, lambda: still_the_same(seen))


def begin(kind, asked, check_first=lambda: None):
    def prepare():
        check_first()
        files.write(paths.ANSWERS, json.dumps({"kind": kind, **asked}), 0o600)
    try:
        return updates.begin("system", ["setup"], kind=kind, prepare=prepare)
    except ApiError:
        if not record.running():  # else they may be those of another one
            paths.ANSWERS.unlink(missing_ok=True)
        raise


def done():
    """The question whether the music can be heard has its answer."""
    if state.read() == state.LISTEN:
        state.write(None)
        console.look_again()
    return {}


# ---------- the backups ----------

def _backup(*args, failed="The backups cannot be read. See: sudo dac-backup --list", timeout=BACKUP_SECONDS):
    code, out, err = run([sys.executable, "-B", str(BACKUP), *args], timeout=timeout)
    if code == REFUSED:
        raise ApiError(409, err.strip().splitlines()[-1])
    if code != 0:
        print(f"setup: dac-backup: {err.strip()}", flush=True)  # what it prints may be a password: only its errors
        raise ApiError(502, failed)
    return out


def _saved():
    return json.loads(_backup("--list", "--json"))


def backups():
    """[{name, at, kind, before, title}], the newest first."""
    return {"backups": _saved()}


def not_while_it_works():
    """What is saved then is a mixture, and what is deleted may be the way back."""
    if record.running():
        raise ApiError(409, "The box is being set up or updated. Try again when it is done.")


def _known(name):
    saved = _saved()
    if name not in [entry["name"] for entry in saved]:
        raise ApiError(404, "There is no such backup")
    return saved


def _title_for(title, others):
    title = title.strip()
    if len(title) > TITLE_LETTERS or not title.isprintable():
        raise ApiError(400, f"A name has at most {TITLE_LETTERS} letters, in one line.")
    if title == LOST:
        raise ApiError(400, "Please choose another name.")
    if title and len([entry for entry in others if entry["title"] not in ("", LOST)]) >= MOST_TITLES:
        raise ApiError(409, f"You have {MOST_TITLES} backups with a name, and these always stay. Delete one first.")
    return title


def save(title):
    """A backup of a person, as "sudo dac-backup" makes it: of everything, not only of the settings. One with a title is never deleted
    by itself."""
    not_while_it_works()
    _backup("--title=" + _title_for(title, _saved()), timeout=SAVE_SECONDS,
            failed="The backup did not work. Check the free disk space of the box.")
    return backups()


def rename(name, title):
    title = _title_for(title, [entry for entry in _known(name) if entry["name"] != name])
    _backup("--rename", name, "--title=" + title, failed="The name was not saved. Check the free disk space of the box.")
    return backups()


def delete(name):
    _known(name)
    not_while_it_works()
    _backup("--delete", name, failed="This backup was not deleted. Restart the box and try again.")
    return backups()


def password_of(text):
    """The web.json of a backup, when it is one."""
    try:
        found = json.loads(text)
        if found["use_password"] is False:
            return '{"use_password": false}\n'
        if found["use_password"] is True and HASH.fullmatch(found["password"]):
            return json.dumps({"use_password": True, "password": found["password"]}) + "\n"
    except (ValueError, KeyError, TypeError):
        pass
    raise ApiError(409, "The password in this backup cannot be used")


def _settings_in(name):
    """({name: text} of its files, the settings in it)"""
    _known(name)
    found = json.loads(_backup("--settings", name))
    if "config" not in found:  # else "Go back" would lead to the defaults
        raise ApiError(409, "There are no settings in this backup")
    return found, settings.complete(settings.usable(settings.parse(found.get("config", "")))[0], socket.gethostname())


def look_into(name):
    """What "Go back" would bring back. Of a key or a password only whether there is one; password: None when the one of today stays."""
    found, values = _settings_in(name)

    def has(file, key):
        return bool(settings.parse(found.get(file, "")).get(key))
    return {"answers": {key: values[key] for key in KEYS}, "card": soundcard.of(values),
            "password": json.loads(password_of(found["web.json"]))["use_password"] if "web.json" in found else None,
            "api_key_set": has("soloist.env", "SOLOIST_API_KEY"), "hotspot_password_set": has("hotspot.env", "HOTSPOT_PASSWORD")}


def go_back(name):
    """To the settings of a backup: name, sound card, sources and passwords. The programs, the stations and the Spotify login stay."""
    found, values = _settings_in(name)
    given = {key: value for key, value in values.items() if key not in NOT_FROM_A_BACKUP}
    for file, key in (("soloist.env", "SOLOIST_API_KEY"), ("hotspot.env", "HOTSPOT_PASSWORD")):
        value = settings.parse(found.get(file, "")).get(key)
        if value:  # one that came later stays
            given[key] = value
    asked = {"answers": given, "from_the_box": True}
    if "web.json" in found:
        asked["password"] = password_of(found["web.json"])
    try:
        Box(None, given).check_settings()
    except SettingError as err:
        raise ApiError(409, f"These settings cannot be used any more: {err}")
    return begin("restore", asked)
