"""The settings of the box: every key of /etc/spotify-dac/config with its default and its rule.

The file has one KEY="value" on each line, because systemd and the shell scripts read it too. For now the installer
uses this list; the web interface follows.
"""
import re

HEADER = ("# /etc/spotify-dac/config - written by the installer and by the app.\n"
          "# Read by the services and by systemd (EnvironmentFile). To change it: sudo dac settings\n")
LINE = re.compile(r'^([A-Z_][A-Z0-9_]*)="(.*)"$')
UNSAFE = re.compile(r'["\\$`\r\n]')  # the file is read by the shell
HAT_PINS = {2, 3, 18, 19, 20, 21}   # I2C and I2S, taken by a sound card on the GPIO pins


class SettingError(Exception):
    """A value that cannot be used. The text is for the user."""


def one_of(*values):
    def check(value):
        return None if value in values else "must be " + " or ".join(values)
    return check


def number(low, high):
    def check(value):
        return None if re.fullmatch(r"\d{1,6}", value) and low <= int(value) <= high else f"must be a number from {low} to {high}"
    return check


def text(value):
    return None if value.strip() else "is empty"


def anything(value):
    return None


YES_NO = one_of("yes", "no")
PIN = number(0, 27)

# key: (default, rule). In the order of the file.
SETTINGS = {
    "DEVICE_NAME": ("", text),                       # the default is the name of the computer
    "SPOTIFY_ENABLED": ("yes", YES_NO),
    "RADIO_ENABLED": ("yes", YES_NO),
    "AIRPLAY_ENABLED": ("no", YES_NO),
    "ACCENT_COLOR": ("blue", text),
    "SOURCE_DIR": ("", anything),                    # the project folder that updates come from
    "AUDIO_OUTPUT": ("usb", one_of("usb", "hat")),
    "AUDIO_HAT_OVERLAY": ("", anything),
    "DAC_SINK_PATTERN": ("", anything),              # follows from AUDIO_OUTPUT
    "CASE": ("none", one_of("nespi", "none")),
    "FAN_ENABLED": ("no", YES_NO),
    "POWEROFF_MODE": ("hardcut", anything),
    "UPDATE_TRIGGER": ("", one_of("poweroff", "boot", "none")),   # the default follows from CASE
    "SOLOIST_UPDATE_AFTER_DAYS": ("45", number(1, 89)),           # a build stops working after 90 days
    "APT_UPGRADE": ("yes", YES_NO),
    "APT_UPGRADE_AFTER_DAYS": ("7", number(0, 3650)),
    "UPDATE_TIMEOUT_MINUTES": ("30", number(1, 600)),
    "SOLOIST_WS_PORT": ("9090", number(1, 65535)),
    "WIFI_POWERSAVE_OFF": ("yes", YES_NO),
    "GPIO_CHIP": ("/dev/gpiochip0", text),
    "SAFE_SHUTDOWN": ("yes", YES_NO),
    "DEFAULT_VOLUME": ("25", number(0, 100)),
    "HOTSPOT_ENABLED": ("no", YES_NO),
    "HOTSPOT_FALLBACK_SECONDS": ("60", number(60, 300)),
    "WEB_PORT": ("8443", number(1024, 65535)),
    "POWER_PIN": ("3", PIN),
    "RESET_PIN": ("2", PIN),
    "LED_PIN": ("14", PIN),
    "POWER_EN_PIN": ("4", PIN),
    "HOLD_SECONDS": ("1", number(0, 60)),
    "SYNC_SECONDS": ("3", number(0, 60)),
    "ENABLE_RESET": ("yes", YES_NO),
    "FAN_PIN": ("21", PIN),
    "FAN_TEMP_ON": ("75", number(1, 100)),
    "FAN_TEMP_OFF": ("55", number(1, 100)),
    "FAN_STARTUP_SECONDS": ("5", number(0, 600)),
    "FAN_POLL_SECONDS": ("5", number(1, 600)),
}
# only in an answers file or an answer; stored elsewhere, never in the config
ANSWERS = {"SOLOIST_API_KEY", "HOTSPOT_PASSWORD", "WEB_PASSWORD", "WEB_USE_PASSWORD"}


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
    values = {key: default for key, (default, _) in SETTINGS.items()}
    values["DEVICE_NAME"] = hostname
    if hat:  # the usual pins are taken by the sound card
        values.update(POWER_PIN="17", RESET_PIN="27", FAN_PIN="22")
    return values


def complete(values, hostname):
    """The values with a default for each missing one, and with those that follow from others."""
    given = {key: value for key, value in values.items() if key in SETTINGS and value != ""}
    result = {**defaults(hostname, given.get("AUDIO_OUTPUT") == "hat"), **given}
    result["POWEROFF_MODE"] = "hardcut"
    result["DAC_SINK_PATTERN"] = "alsa_output.platform-soc_sound" if result["AUDIO_OUTPUT"] == "hat" else "alsa_output.usb-"
    if result["CASE"] != "nespi" or result["SAFE_SHUTDOWN"] == "no":
        result["UPDATE_TRIGGER"] = "boot"  # there is no power switch that could start the updates
    elif not result["UPDATE_TRIGGER"]:
        result["UPDATE_TRIGGER"] = "poweroff"
    return result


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


def check(values):
    """Raises SettingError for the first value that cannot be used."""
    for key, (_, rule) in SETTINGS.items():
        if UNSAFE.search(values[key]):
            raise SettingError(f"{key} has a character that the settings file cannot hold")
        wrong = rule(values[key])
        if wrong:
            raise SettingError(f"{key} {wrong} (it is \"{values[key]}\")")
    if values["AUDIO_OUTPUT"] == "hat" and not values["AUDIO_HAT_OVERLAY"]:
        raise SettingError("AUDIO_HAT_OVERLAY is needed for a sound card on the GPIO pins")
    if "yes" not in (values["SPOTIFY_ENABLED"], values["RADIO_ENABLED"], values["AIRPLAY_ENABLED"]):
        raise SettingError("Turn on Spotify, internet radio or AirPlay: at least one must stay on")
    seen = {}
    for what, pin in pins_in_use(values):
        if values["AUDIO_OUTPUT"] == "hat" and pin in HAT_PINS:
            raise SettingError(f"GPIO {pin} is used by the sound card (the {what} needs another pin)")
        if pin in seen:
            raise SettingError(f"GPIO {pin} is used for both the {seen[pin]} and the {what}")
        seen[pin] = what


def check_hotspot_password(password):
    if not 8 <= len(password) <= 63:
        raise SettingError("The hotspot password must be 8 to 63 characters")
    if UNSAFE.search(password):
        raise SettingError("The hotspot password may not contain quotes, backslashes, $ or backticks")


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
