"""What the app gets from every route it uses. The list of a promise: a new backend must answer the same.

An answer may have more than what is written here, never less, and never another type.
Also a check of a running box, which only reads:   python3 tests/contract.py https://<name>.local:8443
"""
import json
import ssl
import sys
import urllib.error
import urllib.request

NUMBER = (int, float)
TEXT_OR_NONE = (str, None)
INT_OR_NONE = (int, None)
YES_NO_UNKNOWN = (bool, None)


class OrNone:
    """None, or an answer of this form."""
    def __init__(self, shape):
        self.shape = shape


SONG = {"name": TEXT_OR_NONE, "artists": [str], "uri": TEXT_OR_NONE, "cover": TEXT_OR_NONE, "duration_ms": INT_OR_NONE}
AIRPLAY = {"installed": bool, "enabled": bool, "active": bool, "playing": bool}
STATION = {"id": str, "name": str, "url": str, "genre": str, "logo": str, "fallback": [str]}
HOTSPOT = {"allowed": bool, "has_password": bool, "on": bool, "name": str}
NEARBY = [{"name": str, "signal": int, "secure": bool, "saved": bool}]
SOURCES = {"spotify": bool, "radio": bool, "airplay": bool}
SETUP_PINS = {key: str for key in ("POWER_PIN", "RESET_PIN", "LED_PIN", "POWER_EN_PIN", "FAN_PIN")}
PINS = {"POWER_PIN": int, "RESET_PIN": int, "LED_PIN": int}
RESULT = OrNone({"state": str, "reason": TEXT_OR_NONE, "at": int, "from": TEXT_OR_NONE, "to": TEXT_OR_NONE})
SOLOIST = {"available": bool, "installed": str, "version": TEXT_OR_NONE, "check": TEXT_OR_NONE, "latest": TEXT_OR_NONE,
           "checked_at": INT_OR_NONE, "updating": bool, "stage": TEXT_OR_NONE, "last_update": RESULT}
NOTES = [{"number": TEXT_OR_NONE, "notes": [str]}]
CODE_RESULT = OrNone(dict(RESULT.shape, from_name=TEXT_OR_NONE, to_name=TEXT_OR_NONE, notes=NOTES))
CODE = {"updating": bool, "stage": TEXT_OR_NONE, "last_update": CODE_RESULT, "installer": bool, "branch": str, "current": str,
        "latest": TEXT_OR_NONE, "source": str, "update_available": bool, "count": int, "commits": [str], "checked_at": INT_OR_NONE,
        "subject": str, "repository": TEXT_OR_NONE, "name": str, "latest_name": TEXT_OR_NONE, "notes": NOTES,
        "previous": OrNone({"version": str, "subject": str, "name": str})}
STATUS = {
    "overall": str, "problems": [str], "warnings": [str], "last_update": [str],
    "services": [{"name": str, "enabled": str, "active": str}],
    "soloist": {"version": TEXT_OR_NONE, "api": {"reachable": bool, "websocket": TEXT_OR_NONE, "logged_in": YES_NO_UNKNOWN,
                                                 "active_device": YES_NO_UNKNOWN}},
    "dac": {"cards": [{"index": int, "name": str, "driver": str, "title": str}],
            "streams": [{"card": str, "state": TEXT_OR_NONE, "rate": INT_OR_NONE, "channels": INT_OR_NONE, "format": TEXT_OR_NONE}],
            "hat": {"product": TEXT_OR_NONE, "maker": TEXT_OR_NONE}},
    "power": {"flags": OrNone({"undervoltage_now": bool, "throttled_now": bool, "undervoltage_seen": bool, "throttled_seen": bool}),
              "temperature_c": (int, float, None)},
    "system": {"uptime_seconds": (int, float, None), "disk_used_percent": (int, float, None), "addresses": [str],
               "cpu_percent": (int, float, None), "load": [NUMBER], "network": (dict, None)},
    "airplay": AIRPLAY,
}

# GET /api/events does not end, so it is not in the lists below. It tells "now", "device" and "status" (the answers of these
# routes), and "card" and "soloist", two parts of the status. See test_events.py
EVENTS = "/api/events"
CARD, SOLOIST_API = STATUS["dac"], STATUS["soloist"]["api"]

SETUP_ANSWERS = {key: str for key in ("DEVICE_NAME", "SPOTIFY_ENABLED", "RADIO_ENABLED", "AIRPLAY_ENABLED", "ACCENT_COLOR", "AUDIO_OUTPUT",
                                   "AUDIO_HAT_OVERLAY", "HOTSPOT_ENABLED", "CASE", "FAN_ENABLED")}
SAVED = {"backups": [{"name": str, "at": int, "kind": str, "before": str, "title": str}]}

GET = {
    "/api/now": {"features": SOURCES, "volume": int, "airplay": OrNone(dict(AIRPLAY, name=str)),
                 "spotify": OrNone(dict(SONG, status=TEXT_OR_NONE, position_ms=INT_OR_NONE)),
                 "radio": OrNone({"playing": TEXT_OR_NONE, "title": TEXT_OR_NONE, "reconnecting": bool})},
    "/api/spotify/queue": {"songs": [dict(SONG, uid=str)]},
    "/api/radio/stations": {"stations": [{"id": str, "name": str, "url": str}], "playing": TEXT_OR_NONE},
    "/api/radio/catalog?q=rock": {"results": [{"id": str, "name": str, "description": str, "url": str, "logo": str,
                                               "fallback": [str], "source": str, "added": bool}]},
    "/api/status": STATUS,
    "/api/device": {"name": str, "accent_light": str, "accent_dark": str, "password": bool, "version": str, "setup": TEXT_OR_NONE},
    "/api/config": {"values": {"DEVICE_NAME": str, "DEFAULT_VOLUME": str}, "editable": {
        key: str for key in ("SPOTIFY_ENABLED", "RADIO_ENABLED", "AIRPLAY_ENABLED", "DEVICE_NAME", "SOLOIST_UPDATE_AFTER_DAYS",
                             "APT_UPGRADE_AFTER_DAYS", "DEFAULT_VOLUME", "ACCENT_COLOR")}, "api_key_set": bool},
    "/api/features": dict(SOURCES, installed=SOURCES),
    "/api/hardware": {"case": str, "pins": PINS, "power_enable_pin": int, "fan": {"enabled": bool, "pin": int},
                      "hat": bool, "hat_pins": [int]},
    "/api/soloist": SOLOIST,
    "/api/code/status": CODE,
    "/api/setup": {"state": TEXT_OR_NONE, "mark": str, "busy": bool, "run": OrNone({"kind": str, "state": str, "stage": TEXT_OR_NONE, "reason": TEXT_OR_NONE, "restart": bool}),
                   "answers": SETUP_ANSWERS,
                   "password": bool, "api_key_set": bool, "hotspot_password_set": bool, "card": str, "cards_found": [{"id": str, "title": str}],
                   "pins": {"usb": SETUP_PINS, "hat": SETUP_PINS}, "fan": {"on": int, "off": int}, "accents": dict, "stations": int,
                   "address": {"short": str, "full": str}, "works": {"card": bool, "spotify": YES_NO_UNKNOWN}},
    "/api/setup/backups": SAVED,
    "/api/network": {"mode": str, "current": TEXT_OR_NONE, "ethernet": bool, "hotspot": HOTSPOT, "saved": [str], "nearby": NEARBY},
}
# asks GitHub, so it is not part of the check of a running box
GET_SLOW = {"/api/code/update": CODE}

# method, address, what the app sends, the status and the form of the answer
CHANGES = [  # the mark "now" stands for the one of GET /api/setup
    ("POST", "/api/login", {"password": "anything"}, 200, {"password": bool}),
    ("POST", "/api/logout", None, 200, {}),
    ("POST", "/api/spotify/control", {"action": "pause"}, 200, {"action": str}),
    ("POST", "/api/spotify/control", {"action": "seek", "position_ms": 5000}, 200, {"action": str}),
    ("POST", "/api/spotify/jump", {"uid": "u2"}, 200, {"uid": str}),
    ("POST", "/api/radio/play", {"id": "rock"}, 200, {"playing": str, "address": str}),
    ("POST", "/api/radio/stop", None, 200, {"playing": None}),
    ("PUT", "/api/radio/stations", [{"id": "jazz", "name": "Jazz", "url": "https://example.com/jazz"}], 200, {"stations": [STATION]}),
    ("POST", "/api/airplay", {"on": True}, 200, {"active": bool}),
    ("POST", "/api/airplay", {"on": False}, 200, {"active": bool}),
    ("POST", "/api/volume", {"percent": 30}, 200, {"percent": int, "spotify_applied": bool}),
    ("POST", "/api/config", {"DEFAULT_VOLUME": "20"}, 200, {"saved": [str], "applied": [str]}),
    ("POST", "/api/config", {"SOLOIST_API_KEY": "another-key-2"}, 200, {"saved": [str], "applied": [str]}),
    ("POST", "/api/hardware", {"case": "nespi", "fan_enabled": True, "fan_pin": 23, "power_pin": 17, "reset_pin": 27, "led_pin": 14},
     200, {"saved": [str], "restarted": [str]}),
    ("POST", "/api/soloist/check", {}, 200, SOLOIST),
    ("POST", "/api/soloist/update", {}, 202, {"started": bool}),
    ("POST", "/api/network/scan", None, 200, {"nearby": NEARBY}),
    ("POST", "/api/network/move", {"name": "Office", "direction": "up"}, 200, {"saved": [str]}),
    ("POST", "/api/network/switch", {"name": "Office"}, 200, {"ok": bool, "current": str}),
    ("POST", "/api/network/save", {"name": "Cafe", "password": None}, 200, {"ok": bool, "current": str, "hotspot": bool}),
    ("POST", "/api/network/forget", {"name": "Office"}, 200, {"forgotten": str}),
    ("POST", "/api/network/hotspot", {"on": True}, 200, HOTSPOT),
    ("POST", "/api/network/hotspot-allowed", {"allowed": True}, 200, HOTSPOT),
    ("POST", "/api/network/hotspot-password", {"password": "new-hot-pass"}, 200, HOTSPOT),
    ("POST", "/api/setup/check", {"answers": {"DEVICE_NAME": "Kitchen"}}, 200, {}),
    ("POST", "/api/setup/start", {"answers": {"DEVICE_NAME": "Kitchen", "WEB_USE_PASSWORD": "no"}, "mark": "now"}, 202, {"started": bool}),
    ("POST", "/api/setup/sound", None, 200, {}),
    ("POST", "/api/setup/done", None, 200, {}),
    ("POST", "/api/setup/backups", {"name": "20270110-120000-auto.tar.gz", "confirm": True}, 202, {"started": bool}),
    ("POST", "/api/setup/backups/save", {"title": "sound card e30"}, 200, SAVED),
    ("POST", "/api/setup/backups/look", {"name": "20270110-120000-auto.tar.gz"}, 200,
     {"answers": SETUP_ANSWERS, "card": str, "password": (bool, None), "api_key_set": bool, "hotspot_password_set": bool}),
    ("POST", "/api/setup/backups/rename", {"name": "20270110-120000-auto.tar.gz", "title": "first"}, 200, SAVED),
    ("POST", "/api/setup/backups/delete", {"name": "20270110-120000-auto.tar.gz", "confirm": True}, 200, SAVED),
    # the file "now" stands for the one of POST /api/setup/file
    ("POST", "/api/setup/file", {"password": "long enough"}, 200, {"name": str, "file": str, "without": list}),
    ("POST", "/api/setup/file/look", {"file": "now", "password": "long enough"}, 200, {
        "at": int, "answers": SETUP_ANSWERS, "card": str, "password": (bool, None), "api_key_set": bool, "hotspot_password_set": bool, "stations": int, "missing": list}),
    ("POST", "/api/setup/file/restore", {"file": "now", "password": "long enough", "mark": "now", "confirm": True}, 202, {"started": bool}),
    ("POST", "/api/code/update", {"confirm": True}, 202, {"started": bool}),
    ("POST", "/api/code/rollback", {"confirm": True}, 202, {"started": bool}),
]
# refusals: the status decides what the app does, and the text is shown to the user
REFUSALS = [
    ("GET", "/api/nothing", None, 404), ("POST", "/api/spotify/control", {"action": "dance"}, 400),
    ("POST", "/api/spotify/jump", {"uid": "gone"}, 409), ("POST", "/api/radio/play", {"id": "gone"}, 404),
    ("PUT", "/api/radio/stations", [{"id": "x", "name": "X", "url": "file:///etc/passwd"}], 400),
    ("POST", "/api/volume", {"percent": 101}, 400), ("POST", "/api/config", {"DEVICE_NAME": 'a"b'}, 400),
    ("POST", "/api/config", {"SPOTIFY_ENABLED": "no", "RADIO_ENABLED": "no", "AIRPLAY_ENABLED": "no"}, 400),
    ("POST", "/api/config", {"AUDIO_OUTPUT": "usb"}, 400), ("POST", "/api/hardware", {"case": "nespi", "power_pin": 18}, 400),
    ("POST", "/api/hardware", {"power_pin": 14, "led_pin": 14}, 400), ("POST", "/api/network/save", {"name": "Home", "password": "short"}, 400),
    ("POST", "/api/network/save", {"name": "Far away", "password": "long-enough"}, 404),
    ("POST", "/api/network/hotspot-password", {"password": "short"}, 400), ("POST", "/api/code/update", {}, 400),
    ("POST", "/api/setup/check", {"answers": {"SOURCE_DIR": "/tmp"}}, 400), ("POST", "/api/setup/start", {"answers": {}, "mark": "old"}, 409),
    ("POST", "/api/setup/start", {"answers": {"WEB_USE_PASSWORD": "yes", "WEB_PASSWORD": "short"}, "mark": "now"}, 400),
    ("POST", "/api/setup/backups", {"name": "../config", "confirm": True}, 404), ("POST", "/api/setup/backups", {"name": "x"}, 400),
    ("POST", "/api/setup/file", {"password": "short"}, 400), ("POST", "/api/setup/file/look", {"file": "now", "password": "another one"}, 400),
    ("POST", "/api/setup/file/look", {"file": "bm8=", "password": "long enough"}, 400), ("POST", "/api/setup/file/look", {"file": "?", "password": "long enough"}, 400),
    ("POST", "/api/setup/file/restore", {"file": "now", "password": "long enough", "mark": "now"}, 400),
    ("POST", "/api/setup/file/restore", {"file": "now", "password": "long enough", "mark": "old", "confirm": True}, 409),
    ("POST", "/api/setup/backups/save", {"title": 1}, 400), ("POST", "/api/setup/backups/save", {"title": "x" * 41}, 400),
    ("POST", "/api/setup/backups/look", {"name": "../config"}, 404), ("POST", "/api/setup/backups/rename", {"name": "../config", "title": "x"}, 404),
    ("POST", "/api/setup/backups/delete", {"name": "../config", "confirm": True}, 404), ("POST", "/api/setup/backups/delete", {"name": "x"}, 400),
]


def differences(value, shape, where="data"):
    """What is missing or has another type, as text."""
    if isinstance(shape, OrNone):
        return [] if value is None else differences(value, shape.shape, where)
    if isinstance(shape, dict):
        if not isinstance(value, dict):
            return [f"{where} is {type(value).__name__}, not an object"]
        found = [f"{where}.{key} is missing" for key in shape if key not in value]
        return found + [text for key in shape if key in value for text in differences(value[key], shape[key], f"{where}.{key}")]
    if isinstance(shape, list):
        if not isinstance(value, list):
            return [f"{where} is {type(value).__name__}, not a list"]
        return [text for i, entry in enumerate(value) for text in differences(entry, shape[0], f"{where}[{i}]")]
    kinds = tuple(type(None) if kind is None else kind for kind in (shape if isinstance(shape, tuple) else (shape,)))
    # True is an int for Python, but not for the app
    right = isinstance(value, kinds) and (not isinstance(value, bool) or bool in kinds)
    return [] if right else [f"{where} is {type(value).__name__}, not {' or '.join(kind.__name__ for kind in kinds)}"]


def ask(address, method, path, body=None, cookie=None, timeout=60):
    """(status, the whole answer, its headers). The certificate of a box is its own, so it is not checked."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(address + path, data=data, method=method, headers={"Content-Type": "application/json"})
    if cookie:
        request.add_header("Cookie", cookie)
    context = ssl._create_unverified_context() if address.startswith("https") else None
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            return response.status, json.load(response), response.headers
    except urllib.error.HTTPError as err:
        with err:
            return err.code, json.load(err), err.headers


def main():
    if len(sys.argv) != 2 or not sys.argv[1].startswith("http"):
        sys.exit(__doc__)
    bad = 0
    for path, shape in GET.items():
        status, answer, _ = ask(sys.argv[1].rstrip("/"), "GET", path)
        found = differences(answer["data"], shape) if status == 200 else [f"status {status}: {answer.get('error')}"]
        print(("FAIL " if found else "ok   ") + path, *found, sep="\n       " if found else "")
        bad += bool(found)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
