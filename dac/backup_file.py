"""The backup that somebody downloads, and brings to a new card: the settings, the secrets and the stations, locked with a password.

A file comes from outside, whoever has made it. So nothing in it is believed: every value has to pass the checks that the pages have too,
only the settings in SAVED are taken, and it can never say where updates come from. Runs in the helper, as wizard.py does.
"""
import base64
import binascii
import json
import re
import threading
import time

from . import files, paths, sealed, settings, soundcard, stations, wizard
from .api import auth
from .setup.box import Box
from .settings import SettingError
from .system import ApiError

# besides those of the pages: what somebody may have changed in the app or in the terminal, and what cannot harm
SAVED = (*wizard.KEYS, "UPDATE_TRIGGER", "DEFAULT_VOLUME", "SOLOIST_UPDATE_AFTER_DAYS", "APT_UPGRADE_AFTER_DAYS", "FAN_TEMP_ON", "FAN_TEMP_OFF")
PASSWORD_LENGTHS = range(8, 201)
VERSION = 1
FOREIGN = "This file cannot be used"
_guesses = threading.Lock()
_opens = threading.Lock()  # one at a time: each takes the box half a second and 32 MB


def _password(value):
    if len(value) not in PASSWORD_LENGTHS:
        raise ApiError(400, f"The password of the file has {PASSWORD_LENGTHS[0]} to {PASSWORD_LENGTHS[-1]} characters.")
    return value


def _owner(password):
    """The secrets go into the file, so the password of the app is asked for once more: a phone that is signed in may be a borrowed one.
    Returns what is stored about it."""
    with _guesses:
        stored = auth.settings()
        if stored.get("use_password") and not auth.check_password(password, stored.get("password", "")):
            time.sleep(1)  # slows down guessing
            raise ApiError(403, "This is not the password of the app.")
    return stored


def make(password, app_password=""):
    """{name, file, without}: the settings of now. file: base64. without: the secrets that the box has and the file has not. Without a password
    of the app that is all of them: everybody in the network can ask for this file, with a password that they choose. The app never shows
    them, and this must not be a way to them. For the same reason some are left out later too: see settings.note_secrets()."""
    _password(password)
    stored = _owner(app_password)  # first of all: it may take long, and what is read before it would be old
    wizard.not_while_it_works()
    values, now, own = settings.current(), time.time(), settings.secrets_now()
    text = files.read(paths.PASSWORD)
    if auth.settings() != stored:
        raise ApiError(409, "The password of the app has changed meanwhile. Try again.")
    given = {key: value if stored.get("use_password") and settings.for_a_file(key, value) else "" for key, value in own.items()}
    content = {"version": VERSION, "at": int(now), "settings": {key: values[key] for key in SAVED}, "api_key": given["SOLOIST_API_KEY"],
               "hotspot_password": given["HOTSPOT_PASSWORD"], "password": text, "stations": stations.load()}
    wizard.not_while_it_works()  # half of the settings may be those of a run that has begun meanwhile
    try:
        _checked(content)  # else the owner finds out on the new card that no box takes the file
    except ApiError as err:
        raise ApiError(409, err.message.replace(FOREIGN, "The box cannot make a file that works"))
    try:
        with _opens:
            locked = sealed.seal(json.dumps(content).encode("utf-8"), password)
    except sealed.SealedError as err:
        raise ApiError(502, str(err))
    name = re.sub(r"[^a-z0-9]+", "-", values["DEVICE_NAME"].lower()).strip("-") or "music-box"
    return {"name": f"{name}-{time.strftime('%Y-%m-%d', time.localtime(now))}.backup", "file": base64.b64encode(locked).decode("ascii"),
            "without": sorted(key for key in own if own[key] != given[key])}


def _open(file, password):
    try:
        locked = base64.b64decode(file, validate=True)
    except (binascii.Error, ValueError):
        raise ApiError(400, "This is not a backup of a music box")
    try:
        with _opens:
            content = json.loads(sealed.unseal(locked, _password(password)))
    except sealed.SealedError as err:
        raise ApiError(400, str(err))
    except (ValueError, RecursionError):  # the password was right, so somebody has made it with another program
        raise ApiError(400, FOREIGN)
    if not isinstance(content, dict) or not isinstance(content.get("settings"), dict):
        raise ApiError(400, FOREIGN)
    if content.get("version") != VERSION:
        raise ApiError(400, "This file is from a newer version of the app. Update this box first.")
    return content


def _text(content, key):
    value = content.get(key) or ""
    if not isinstance(value, str):
        raise ApiError(400, FOREIGN)
    return value


def _checked(content):
    """(what goes to the setup, the stations). Both have passed all checks."""
    found = {key: value for key, value in content["settings"].items() if key in SAVED}  # one of a later version is left out
    try:
        for key, value in found.items():
            if not isinstance(value, str) or key not in wizard.KEYS and settings.not_allowed(key, value):
                raise SettingError(settings.SETTINGS[key].title or key)
        given = {**found, **{key: value for key, value in (("SOLOIST_API_KEY", _text(content, "api_key")),
                                                          ("HOTSPOT_PASSWORD", _text(content, "hotspot_password"))) if value}}
        wizard.check_each({key: value for key, value in given.items() if key in wizard.KEYS or key in settings.ANSWERS})
        if given.get("HOTSPOT_ENABLED") == "yes" and "HOTSPOT_PASSWORD" not in given and not paths.HOTSPOT.exists():
            given["HOTSPOT_ENABLED"] = "no"  # it cannot be there without one
        if found.get("AUDIO_OUTPUT") == "hat" and not found.get("AUDIO_HAT_OVERLAY"):
            raise SettingError("the sound card is missing")
        Box(None, given).check_settings()
    except SettingError as err:
        raise ApiError(400, f"{FOREIGN}: {err}")
    asked, password = {"answers": given}, _text(content, "password")
    try:
        if password:
            asked["password"] = wizard.password_of(password)
        asked["stations"] = stations.checked(content.get("stations"))
    except ApiError as err:
        raise ApiError(400, f"{FOREIGN}: {err.message}")
    except (TypeError, AttributeError, ValueError):
        raise ApiError(400, f"{FOREIGN}: the stations are damaged")
    return asked


def look(file, password):
    """What is in it, as wizard.look_into() tells it of a backup on the box: no secret, only whether there is one."""
    content = _open(file, password)
    asked = _checked(content)
    given = asked["answers"]
    values = {**settings.current(), **given}  # what is not in it stays as it is
    # what is asked for in the file, and is neither in it nor here
    missing = [key for key, there in (("SOLOIST_API_KEY", values["SPOTIFY_ENABLED"] != "yes" or settings.api_key() or "SOLOIST_API_KEY" in given),
                                      ("HOTSPOT_PASSWORD", content["settings"].get("HOTSPOT_ENABLED") == values["HOTSPOT_ENABLED"])) if not there]
    at = content.get("at")
    return {"at": at if isinstance(at, int) and 0 < at < 2 ** 33 else 0, "answers": {key: values[key] for key in wizard.KEYS}, "card": soundcard.of(values),
            "password": json.loads(asked["password"])["use_password"] if "password" in asked else None,
            "api_key_set": "SOLOIST_API_KEY" in given, "hotspot_password_set": "HOTSPOT_PASSWORD" in given, "stations": len(asked["stations"]),
            "missing": missing}


def restore(file, password, seen):
    """Starts the setup with it. seen: see wizard.start()."""
    wizard.still_the_same(seen)
    asked = _checked(_open(file, password))
    return wizard.begin("restore", asked, lambda: wizard.still_the_same(seen))
