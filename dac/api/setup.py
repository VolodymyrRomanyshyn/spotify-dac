"""The routes of the setup page: what the box is now, the answers, the melody, and the saved settings. See dac/wizard.py, which the helper runs.

They need the sign-in as all others do. Until a new box is set up it has no password, unless there is one on its card.
"""
import socket

from .. import helper, paths, settings, soundcard, stations
from ..player import player
from ..setup import state
from ..system import service_runs
from ..wizard import KEYS, has_password
from .common import ApiError


def _pins(values, output):
    """The pins of the case and the fan as they are with a card on the pins, or with one on USB."""
    values = {**values, "AUDIO_OUTPUT": output}
    values.update(settings.moved_pins(values, socket.gethostname()))
    return {key: values[key] for key in KEYS if key.endswith("_PIN")}


def _chosen(values, found, new):
    """The card that the page has chosen already: the one in use. On a new box nobody has chosen one, unless it is on the pins."""
    if not new or values["AUDIO_OUTPUT"] == "hat":
        return soundcard.of(values)
    return found[0]["id"] if found else ""


def get_setup(req):
    values, look, found = settings.current(), helper.call("setup_look"), soundcard.found()
    host = socket.gethostname().partition(".")[0]
    spotify = values["SPOTIFY_ENABLED"] == "yes" and settings.api_key() != ""
    return 200, {
        **look,
        "answers": {key: values[key] for key in KEYS},
        "password": has_password(), "api_key_set": settings.api_key() != "", "hotspot_password_set": paths.HOTSPOT.exists(),
        "card": _chosen(values, found, look["state"] == state.NEW), "cards_found": found,
        "pins": {output: _pins(values, output) for output in ("usb", "hat")}, "hat_pins": sorted(settings.HAT_PINS),
        "fan": {"on": int(values["FAN_TEMP_ON"]), "off": int(values["FAN_TEMP_OFF"])},
        "accents": settings.ACCENTS, "stations": len(stations.load()),
        "address": {"short": f"http://{host}.local", "full": f"https://{host}.local:{values['WEB_PORT']}"},
        "works": {"card": soundcard.seen(), "spotify": service_runs("soloist") if spotify else None},
    }


def _answers(req):
    answers = req.json().get("answers")
    if not isinstance(answers, dict):
        raise ApiError(400, "answers must be an object")
    return answers


def post_check(req):
    """The answers so far, before the page goes on to the next question."""
    return 200, helper.call("setup_check", answers=_answers(req))


def post_start(req):
    return 202, helper.call("setup_start", answers=_answers(req), seen=req.json().get("mark"))


def post_sound(req):
    """Answers when the melody is over."""
    player.quiet()
    soundcard.play(player.level.percent)
    return 200, {}


def post_done(req):
    return 200, helper.call("setup_done")


def get_backups(req):
    return 200, helper.call("setup_backups")


def post_backup(req):
    if req.json().get("confirm") is not True:
        raise ApiError(400, "confirm must be true to go back")
    return 202, helper.call("setup_go_back", name=req.json().get("name"))


def post_backup_save(req):
    return 200, helper.call("backup_save", title=req.json().get("title", ""))


def post_backup_rename(req):
    return 200, helper.call("backup_rename", name=req.json().get("name"), title=req.json().get("title"))


def post_backup_look(req):
    """The settings in it, without the secrets."""
    return 200, helper.call("backup_look", name=req.json().get("name"))


def post_backup_delete(req):
    if req.json().get("confirm") is not True:
        raise ApiError(400, "confirm must be true to delete a backup")
    return 200, helper.call("backup_delete", name=req.json().get("name"))


def post_file(req):
    """The settings of now as a file that only its password opens. app_password: when the app has one."""
    return 200, helper.call("file_make", password=req.json().get("password"), app_password=req.json().get("app_password", ""))


def post_file_look(req):
    return 200, helper.call("file_look", file=req.json().get("file"), password=req.json().get("password"))


def post_file_restore(req):
    values = req.json()
    if values.get("confirm") is not True:
        raise ApiError(400, "confirm must be true to restore a backup")
    return 202, helper.call("file_restore", file=values.get("file"), password=values.get("password"), seen=values.get("mark"))


ROUTES = {
    ("GET", "/api/setup"): get_setup,
    ("POST", "/api/setup/check"): post_check,
    ("POST", "/api/setup/start"): post_start,
    ("POST", "/api/setup/sound"): post_sound,
    ("POST", "/api/setup/done"): post_done,
    ("GET", "/api/setup/backups"): get_backups,
    ("POST", "/api/setup/backups"): post_backup,
    ("POST", "/api/setup/backups/save"): post_backup_save,
    ("POST", "/api/setup/backups/look"): post_backup_look,
    ("POST", "/api/setup/backups/rename"): post_backup_rename,
    ("POST", "/api/setup/backups/delete"): post_backup_delete,
    ("POST", "/api/setup/file"): post_file,
    ("POST", "/api/setup/file/look"): post_file_look,
    ("POST", "/api/setup/file/restore"): post_file_restore,
}
