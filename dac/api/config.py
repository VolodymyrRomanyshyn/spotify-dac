"""Settings API: read the settings and change them. The services follow, see apply.py.

The settings with the screen "config" can be changed here, plus the Spotify API key, which is never sent back. The case and
its pins are changed through /api/hardware, the hotspot through /api/network; the rest is for the installer.
"""
import hashlib
from pathlib import Path

from .. import settings
from . import apply, auth
from .common import FEATURE_KEYS, ApiError, feature_on, installed, systemctl

STATIC = Path(__file__).resolve().parents[2] / "web" / "static"
APPLY_SERVICES = {"soloist", "spotify-dac-volume"}


def editable():
    """{key: what is allowed}"""
    return {key: setting.rule.hint for key, setting in settings.SETTINGS.items() if setting.screen == "config"}


def get_config(req):
    return 200, {
        "values": settings.current(),
        "editable": editable(),
        "api_key_set": settings.api_key() != "",
        "accents": settings.ACCENTS,
    }


def _files_version():
    """Changes when the files of the page change. Read once: new files are served after a restart."""
    digest = hashlib.sha256()
    for path in sorted(STATIC.glob("*.*")):
        digest.update(path.name.encode("utf-8") + path.read_bytes())
    return digest.hexdigest()[:12]


FILES_VERSION = _files_version()


def get_device(req):
    """The name and the colours of the app, whether it uses a password, and the version of its files.
    An app that stays open for days reloads itself when the version changes."""
    values = settings.current()
    light, dark = settings.ACCENTS[values["ACCENT_COLOR"]]
    return 200, {"name": values["DEVICE_NAME"], "accent_light": light, "accent_dark": dark,
                 "password": bool(auth.settings().get("use_password")), "version": FILES_VERSION}


def post_config(req):
    body = req.json()
    if not body:
        raise ApiError(400, "nothing to save")
    key = body.pop("SOLOIST_API_KEY", "")
    if not isinstance(key, str):
        raise ApiError(400, "The API key must be a text")
    key = key.strip() or None  # an empty field keeps the stored key
    for name in body:
        if name not in editable():
            raise ApiError(400, f"{name} can't be changed here")
    changes = {name: apply.as_text(value) for name, value in body.items()}
    for source, name in FEATURE_KEYS.items():
        if changes.get(name) == "yes" and not installed(source):
            raise ApiError(409, f"{source} is not installed on this device: run sudo dac settings to add it")
    done = apply.save(changes, key).done
    if changes.get("RADIO_ENABLED") == "no":
        from .radio import stop_playback  # local import: radio is not needed for the other settings
        if stop_playback():
            done.insert(0, "radio stopped")
    if key:
        done.insert(0, "API key saved")
    if changes.get("AIRPLAY_ENABLED") == "yes":
        done.append("AirPlay allowed: turn it on on the Playing screen")
    if changes.get("SPOTIFY_ENABLED") == "yes" and not settings.api_key():
        done.append("Spotify on: add the API key to start it")
    return 200, {"saved": sorted(list(changes) + (["SOLOIST_API_KEY"] if key else [])), "applied": done}


def post_apply(req):
    services = req.json().get("services", [])
    if not isinstance(services, list) or not services:
        raise ApiError(400, "services must be a non-empty list")
    results = {}
    for name in services:
        if name not in APPLY_SERVICES:
            raise ApiError(400, f"{name} can't be restarted from the web UI")
        ok, detail = systemctl("restart", name)
        results[name] = "restarted" if ok else detail
    return 200, {"results": results}


def get_features(req):
    """Which sources this device has: Spotify, internet radio and AirPlay (on and installed), and what is installed."""
    return 200, {
        "spotify": feature_on("spotify"), "radio": feature_on("radio"), "airplay": feature_on("airplay"),
        "installed": {name: installed(name) for name in ("spotify", "radio", "airplay")},
    }
