"""The settings of the box: every key of /etc/spotify-dac/config with its default, its rule and what it is for.

This module is the only one that reads and writes that file, for the app and for the installer. The file has one
KEY="value" on each line, because systemd and the shell scripts read it too. Which services follow a setting is in
setup/services.py.
"""
import hmac
import json
import os
import re
import secrets
import socket
from typing import Callable, NamedTuple

from . import files, paths

HEADER = ("# /etc/spotify-dac/config - written by the installer and by the app.\n"
          "# Read by the services and by systemd (EnvironmentFile). To change it: sudo dac settings\n")
LINE = re.compile(r'^([A-Z_][A-Z0-9_]*)="(.*)"$')
UNSAFE = re.compile(r'["\\$`\r\n]')  # the file is read by the shell
HAT_PINS = {2, 3, 18, 19, 20, 21}   # I2C and I2S, taken by a sound card on the GPIO pins
# button colours: name -> (light theme, dark theme)
ACCENTS = {
    "blue": ("#2f6fed", "#7aa7ff"),
    "green": ("#1f8f4e", "#3ddc84"),
    "amber": ("#b7791f", "#f5b041"),
    "red": ("#c53030", "#ff7b7b"),
    "violet": ("#6b46c1", "#b98cff"),
    "teal": ("#0f8a86", "#4fd1c5"),
    "grey": ("#5b6270", "#9aa1ad"),
}


class SettingError(Exception):
    """A value that cannot be used. The text is for the user."""


# ---------- the rules ----------

class Rule(NamedTuple):
    hint: str                     # what is allowed, for the user: "yes or no"
    allows: Callable[[str], bool]


def one_of(*values):
    return Rule(" or ".join((", ".join(values[:-1]), values[-1])), lambda value: value in values)


def number(low, high, meaning=""):
    return Rule(f"a whole number from {low} to {high}" + (f" ({meaning})" if meaning else ""),
                lambda value: bool(re.fullmatch(r"0|[1-9][0-9]{0,5}", value)) and low <= int(value) <= high)


def like(pattern, hint):
    return Rule(hint, lambda value: bool(re.fullmatch(pattern, value)) and value.strip() != "")


ANYTHING = Rule("text", lambda value: True)
YES_NO = one_of("yes", "no")
PIN = number(0, 27)
NAME_BYTES = 32  # of a Wi-Fi name, for the hotspot; the name in AirPlay may have a few more
NAME = Rule("1-32 characters (one with an accent counts as two), but no double quotes, backslashes, $ or backticks",
            lambda value: value.strip() != "" and len(value.encode("utf-8")) <= NAME_BYTES)


# ---------- the list ----------

class Setting(NamedTuple):
    default: str
    rule: Rule
    title: str = ""   # how the app calls it
    screen: str = ""  # the part of the app that changes it: "config", "hardware" or "hotspot"; "" is only the installer


# in the order of the file
SETTINGS = {
    "DEVICE_NAME": Setting("", NAME, "Device name", "config"),  # default: the computer's
    "SPOTIFY_ENABLED": Setting("yes", YES_NO, "Spotify", "config"),
    "RADIO_ENABLED": Setting("yes", YES_NO, "Internet radio", "config"),
    "AIRPLAY_ENABLED": Setting("no", YES_NO, "AirPlay", "config"),
    "ACCENT_COLOR": Setting("blue", one_of(*ACCENTS), "Accent colour", "config"),
    "SOURCE_DIR": Setting("", ANYTHING),              # the project folder that updates come from
    "AUDIO_OUTPUT": Setting("usb", one_of("usb", "hat")),
    "AUDIO_HAT_OVERLAY": Setting("", ANYTHING),
    "DAC_SINK_PATTERN": Setting("", ANYTHING),        # follows from AUDIO_OUTPUT
    "CASE": Setting("none", one_of("nespi", "none"), "Case", "hardware"),
    "FAN_ENABLED": Setting("no", YES_NO, "Fan", "hardware"),
    "UPDATE_TRIGGER": Setting("", one_of("poweroff", "boot", "none")),   # the default follows from CASE
    "SOLOIST_UPDATE_AFTER_DAYS": Setting("45", number(1, 89), "Days until a Soloist update", "config"),  # a build stops working after 90 days
    "APT_UPGRADE": Setting("yes", YES_NO),
    "APT_UPGRADE_AFTER_DAYS": Setting("7", number(0, 3650, "0: each time updates run"), "Days until an update of the system packages", "config"),
    "UPDATE_TIMEOUT_MINUTES": Setting("30", number(1, 600)),
    "SOLOIST_WS_PORT": Setting("9090", number(1, 65535)),
    "WIFI_POWERSAVE_OFF": Setting("yes", YES_NO),
    "GPIO_CHIP": Setting("/dev/gpiochip0", like(r"/dev/gpiochip[0-9]+", "/dev/gpiochip with a number")),
    "SAFE_SHUTDOWN": Setting("yes", YES_NO),
    "DEFAULT_VOLUME": Setting("25", number(0, 100), "Default volume", "config"),
    "HOTSPOT_ENABLED": Setting("no", YES_NO, "Hotspot", "hotspot"),
    "HOTSPOT_FALLBACK_SECONDS": Setting("60", number(60, 300)),
    "WEB_PORT": Setting("8443", number(1024, 65535)),
    "POWER_PIN": Setting("3", PIN, "Pin of the power switch", "hardware"),
    "RESET_PIN": Setting("2", PIN, "Pin of the reset button", "hardware"),
    "LED_PIN": Setting("14", PIN, "Pin of the case LED", "hardware"),
    "POWER_EN_PIN": Setting("4", PIN, "Pin that keeps the case powered"),
    "HOLD_SECONDS": Setting("1", number(0, 60)),
    "SYNC_SECONDS": Setting("3", number(0, 60)),
    "ENABLE_RESET": Setting("yes", YES_NO),
    "FAN_PIN": Setting("21", PIN, "Pin of the fan", "hardware"),
    "FAN_TEMP_ON": Setting("75", number(1, 100)),
    "FAN_TEMP_OFF": Setting("55", number(1, 100)),
    "FAN_STARTUP_SECONDS": Setting("5", number(0, 600)),
    "FAN_POLL_SECONDS": Setting("5", number(1, 600)),
}
FOLLOW = ("UPDATE_TRIGGER", "DAC_SINK_PATTERN")  # complete() may change these because of others
# only in an answers file or an answer; stored elsewhere, never in the config
ANSWERS = {"SOLOIST_API_KEY", "HOTSPOT_PASSWORD", "WEB_PASSWORD", "WEB_USE_PASSWORD"}


# ---------- the values ----------

def parse(content):
    """All KEY="value" lines."""
    found = (LINE.match(line.strip()) for line in content.splitlines())
    return {match.group(1): match.group(2) for match in found if match}


def parse_answers(content):
    """An answers file: like the config, with comments behind a value and other quotes allowed."""
    values = {}
    for number_, line in enumerate(content.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"""([A-Z_][A-Z0-9_]*)=(?:"([^"]*)"|'([^']*)'|([^\s"'#]*))\s*(?:#.*)?""", line)
        if not match:
            raise SettingError(f'line {number_} of the answers file is not KEY="value"')
        values[match.group(1)] = next((part for part in match.groups()[1:] if part is not None), "")
    return values


def defaults(hostname, hat=False):
    values = {key: setting.default for key, setting in SETTINGS.items()}
    values["DEVICE_NAME"] = re.sub(r"[^A-Za-z0-9 _+\-]", "-", hostname)[:32] or "DAC"
    if hat:  # the usual pins are taken by the sound card
        values.update(POWER_PIN="17", RESET_PIN="27", FAN_PIN="22")
    return values


def complete(values, hostname):
    """The values with a default for each missing one, and with those that follow from others."""
    given = {key: value for key, value in values.items() if key in SETTINGS and value != ""}
    result = {**defaults(hostname, given.get("AUDIO_OUTPUT") == "hat"), **given}
    result["DAC_SINK_PATTERN"] = "alsa_output.platform-soc_sound" if result["AUDIO_OUTPUT"] == "hat" else "alsa_output.usb-"
    if result["CASE"] != "nespi" or result["SAFE_SHUTDOWN"] == "no":
        result["UPDATE_TRIGGER"] = "boot"  # there is no power switch that could start the updates
    elif not result["UPDATE_TRIGGER"]:
        result["UPDATE_TRIGGER"] = "poweroff"
    return result


def not_allowed(key, value):
    """What is allowed, when this value is not."""
    rule = SETTINGS[key].rule
    if rule.allows(value) and not UNSAFE.search(value) and value.isprintable():
        return None
    return "text without double quotes, backslashes, $ or backticks" if rule is ANYTHING else rule.hint


def usable(found):
    """(the values that can be used, {key: value} of the others, from an editor: they get their default)."""
    if "DEVICE_NAME" in found:  # the installer did not count once: a long name is cut, not lost
        found = {**found, "DEVICE_NAME": found["DEVICE_NAME"].encode("utf-8")[:NAME_BYTES].decode("utf-8", "ignore")}
    wrong = {key: value for key, value in found.items() if key in SETTINGS and value and not_allowed(key, value)}
    return {key: value for key, value in found.items() if key not in wrong}, wrong


def moved_pins(values, hostname):
    """{key: pin} for the pins that a sound card on the pins has taken: they get the free ones that are usual then."""
    if values["AUDIO_OUTPUT"] != "hat":
        return {}
    free = defaults(hostname, hat=True)
    return {key: free[key] for key in ("POWER_PIN", "RESET_PIN", "FAN_PIN") if values[key].isdigit() and int(values[key]) in HAT_PINS}


def pins_in_use(values):
    """[(what, GPIO number)]"""
    used = []
    if values["CASE"] == "nespi":
        used.append(("power enable", int(values["POWER_EN_PIN"])))
        if values["SAFE_SHUTDOWN"] == "yes":
            used += [("power switch", int(values["POWER_PIN"])), ("reset button", int(values["RESET_PIN"])),
                     ("case LED", int(values["LED_PIN"]))]
    if values["FAN_ENABLED"] == "yes":
        used.append(("fan", int(values["FAN_PIN"])))
    return used


def conflicts(values):
    """What does not go together, as texts. Each value itself is allowed."""
    found = []
    if values["AUDIO_OUTPUT"] == "hat" and not values["AUDIO_HAT_OVERLAY"]:
        found.append("AUDIO_HAT_OVERLAY is needed for a sound card on the GPIO pins")
    if "yes" not in (values["SPOTIFY_ENABLED"], values["RADIO_ENABLED"], values["AIRPLAY_ENABLED"]):
        found.append("Turn on Spotify, internet radio or AirPlay: at least one must stay on")
    seen = {}
    for what, pin in pins_in_use(values):
        if values["AUDIO_OUTPUT"] == "hat" and pin in HAT_PINS:
            found.append(f"GPIO {pin} is used by the sound card (the {what} needs another pin)")
        if pin in seen:
            found.append(f"GPIO {pin} is used for both the {seen[pin]} and the {what}")
        seen[pin] = what
    return found


def check(values):
    """Raises SettingError for the first value that cannot be used. For the installer: the texts name the keys."""
    for key in SETTINGS:
        hint = not_allowed(key, values[key])
        if hint:
            raise SettingError(f'{key} must be {hint} (it is "{values[key]}")')
    for text in conflicts(values):
        raise SettingError(text)


# ---------- the file ----------

def merge(content, values):
    """The text of the file with these values. Lines that are right already, and keys we do not know, stay as they are."""
    left = dict(values)
    lines = []
    for line in content.splitlines():
        match = LINE.match(line.strip())
        if match and match.group(1) in values:
            if match.group(1) not in left:
                continue  # a second line for the same key
            line = f'{match.group(1)}="{left.pop(match.group(1))}"'
        lines.append(line)
    head = "" if content.strip() else HEADER
    return head + "".join(line + "\n" for line in lines + [f'{key}="{value}"' for key, value in left.items()])


def stored():
    """What is in the file, as it is."""
    return parse(files.read(paths.CONFIG) or "")


def current():
    """Every setting as the box uses it."""
    return complete(usable(stored())[0], socket.gethostname())


def is_on(key):
    return current()[key] == "yes"


def write(values):
    """Only inside files.settings_lock()."""
    old = files.read(paths.CONFIG) or ""
    new = merge(old, values)
    if new != old:
        files.write(paths.CONFIG, new)


def save(changes):
    """Saves what the app changes. Returns every setting before and after, and the keys that changed. SettingError: nothing was saved."""
    wrong = [f"{SETTINGS[key].title or key}: {hint}" for key, hint in ((key, not_allowed(key, value)) for key, value in changes.items()) if hint]
    if wrong:
        raise SettingError("; ".join(wrong))
    with files.settings_lock():
        found = stored()
        good, broken = usable(found)
        old = complete(good, socket.gethostname())
        if changes.get("CASE") == "nespi" and old["CASE"] != "nespi":
            good.pop("UPDATE_TRIGGER", None)  # without a case it was always "boot"; now there is a power switch
        new = complete({**good, **changes}, socket.gethostname())
        # one that was there before does not stop the change of something else
        for text in conflicts(new):
            if text not in conflicts(old):
                raise SettingError(text)
        write({**changes, **{key: new[key] for key in FOLLOW if new[key] != found.get(key, old[key])}})
    # the services still have a value from an editor that could not be used, also when its default is saved now
    return old, new, {key for key in new if new[key] != old[key]} | (set(changes) & set(broken))


# ---------- the API key and the password of the hotspot: files of their own ----------

def check_api_key(key):
    if not re.fullmatch(r'[^\s"\\$`]{8,200}', key):
        raise SettingError("The API key must be 8-200 characters without spaces, quotes, backslashes, $ or backticks")


def check_hotspot_password(password):
    if not 8 <= len(password) <= 63:
        raise SettingError("The hotspot password must be 8 to 63 characters")
    if not re.fullmatch(r"[ !#-~]+", password):  # what Wi-Fi allows, without the quote that ends the line of the file
        raise SettingError("The hotspot password can have letters without accents, digits, spaces and signs, but no double quotes")


def api_key():
    """The stored key, or ""."""
    return parse(files.read(paths.API_KEY) or "").get("SOLOIST_API_KEY", "")


def hotspot_password():
    """The stored password, or ""."""
    return parse(files.read(paths.HOTSPOT) or "").get("HOTSPOT_PASSWORD", "")


def write_api_key(key):
    _write_typed(paths.API_KEY, "SOLOIST_API_KEY", key)


def write_hotspot_password(password):
    _write_typed(paths.HOTSPOT, "HOTSPOT_PASSWORD", password)


def _write_typed(path, key, value):
    with files.settings_lock():
        write_secret(path, f'{key}="{value}"\n')
        note_secrets(typed={key: value})


# ---------- the secrets that a downloaded backup leaves out ----------
# On a box without a password of the app anybody can set one, and must not find the secrets of the owner in a downloaded backup then. So the box
# notes each secret that was there before, and each that comes out of a backup on the box. It notes the value, as a hash: whatever is put back
# later, and in whatever order, is still noted. Only who types that same value takes it off the list, and knows it already.

def secrets_now():
    return {"SOLOIST_API_KEY": api_key(), "HOTSPOT_PASSWORD": hotspot_password()}


def _noted():
    """(salt, hashes), or None when the file is damaged: then nothing is known, and every secret is left out."""
    text = files.read(paths.NOT_FOR_A_FILE)
    if text is None:
        return secrets.token_hex(16), set()
    try:
        found = json.loads(text)
        bytes.fromhex(found["salt"])
        return found["salt"], {str(entry) for entry in found["hashes"]}
    except (ValueError, TypeError, KeyError):
        return None


def _hash(salt, key, value):
    return hmac.new(bytes.fromhex(salt), f"{key}={value}".encode("utf-8"), "sha256").hexdigest()


def for_a_file(key, value):
    """Whether a downloaded backup may have this secret. Read the secret first: the note is always there before the secret is."""
    noted = _noted()
    return noted is not None and _hash(noted[0], key, value) not in noted[1]


def _closes(text):
    """Whether this web.json asks for a password. A damaged one lets nobody in."""
    try:
        return text is not None and json.loads(text)["use_password"] is not False
    except (ValueError, TypeError, KeyError):
        return True


def put_back_secret(path, text):
    """After a run that failed. While the box was open somebody may have typed a secret: it must not be closed again without a note of that.
    Whoever calls this holds files.settings_lock()."""
    if path == paths.PASSWORD and _closes(text) and not _closes(files.read(path)):
        note_secrets(secrets_now())
        os.sync()
    write_secret(path, text)


def note_secrets(add=(), typed=()):
    """Both {key: value}. Whoever calls this holds files.settings_lock()."""
    noted = _noted()
    salt, before = noted or (secrets.token_hex(16), set())
    if noted is None:
        add = {**secrets_now(), **dict(add)}
    hashes = before | {_hash(salt, key, value) for key, value in dict(add).items() if value}
    hashes -= {_hash(salt, key, value) for key, value in dict(typed).items()}
    if noted is None or hashes != before:
        write_secret(paths.NOT_FOR_A_FILE, json.dumps({"salt": salt, "hashes": sorted(hashes)}) + "\n")


FOR_THE_APP = 0o640  # root writes, and the user that runs Soloist and the web interface can read


def closed_to_the_app():
    """Those of its files that it cannot read: a new key of the certificate is for root alone."""
    return [path for path in (paths.PASSWORD, paths.CERTIFICATE_KEY) if path.exists() and path.stat().st_mode & 0o777 != FOR_THE_APP]


def open_to_the_app():
    for path in closed_to_the_app():
        files.write(path, path.read_bytes(), FOR_THE_APP, group=paths.SOLOIST_USER)


def write_secret(path, text):
    """None removes the file. Only root can read it; the key and the password of the app also the user that needs them."""
    if text is None:
        files.remove(path)
    elif path in (paths.API_KEY, paths.PASSWORD):
        files.write(path, text, FOR_THE_APP, group=paths.SOLOIST_USER)
    else:
        files.write(path, text, 0o600)
