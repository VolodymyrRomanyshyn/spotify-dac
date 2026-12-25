"""The questions of the first installation and of "Change settings", as dialogs in the terminal (whiptail)."""
import re
import shutil
import subprocess

from .. import paths, settings
from . import files

TITLE = "Spotify DAC installer"
HATS = [("iqaudio-dacplus", "IQaudIO DAC+ / Raspberry Pi DAC+ (on the GPIO pins)"),
        ("hifiberry-dacplus", "HiFiBerry DAC+ / DAC2 Pro, PiFi DAC+ (on the GPIO pins)"),
        ("hifiberry-dac", "HiFiBerry DAC / MiniAmp (on the GPIO pins)"),
        ("hifiberry-digi", "HiFiBerry Digi+ / PiFi Digi+ (S/PDIF, on the GPIO pins)")]


class Cancelled(Exception):
    """Esc or Cancel."""


def dialog(*args):
    """(exit code, answer). whiptail draws on the terminal and writes the answer to its error output."""
    done = subprocess.run(["whiptail", "--title", TITLE, *map(str, args)], stderr=subprocess.PIPE, text=True, check=False)
    return done.returncode, done.stderr


def yes_no(text, default):
    code, _ = dialog(*(["--defaultno"] if default == "no" else []), "--yesno", text, 12, 74)
    if code not in (0, 1):
        raise Cancelled
    return "yes" if code == 0 else "no"


def ask(text, default="", kind="--inputbox"):
    code, answer = dialog(kind, text, 13, 74, *([default] if kind == "--inputbox" else []))
    if code:
        raise Cancelled
    return answer.strip() if kind == "--inputbox" else answer


def menu(text, default, options):
    code, answer = dialog("--default-item", default, "--menu", text, len(options) + 10, 76, len(options), *[part for option in options for part in option])
    if code:
        raise Cancelled
    return answer


def message(text):
    dialog("--msgbox", text, 12, 74)


def ask_setting(values, key, text):
    """Asks until the answer is allowed."""
    while True:
        answer = ask(text, values[key])
        wrong = settings.SETTINGS[key][1](answer) or ("has a character that cannot be stored" if settings.UNSAFE.search(answer) else None)
        if not wrong:
            values[key] = answer
            return
        message(f"That does not work: it {wrong}.")


def ask_pin(values, key, text):
    while True:
        ask_setting(values, key, f"{text}\n\nBCM number of the GPIO pin (0-27)."
                    + ("\nThis sound card uses the pins 2, 3 and 18 to 21." if values["AUDIO_OUTPUT"] == "hat" else ""))
        if values["AUDIO_OUTPUT"] != "hat" or int(values[key]) not in settings.HAT_PINS:
            return
        message(f"GPIO {values[key]} is used by the sound card.")


def usb_cards():
    names = [(files.read(card.parent / "id") or "").strip() for card in sorted(paths.real("/proc/asound").glob("card[0-9]*/usbid"))]
    return f" - found: {', '.join(names)}" if names else ""


def ask_all(box):
    """All answers, starting from the settings of the box."""
    values = dict(box.values)
    values["SPOTIFY_ENABLED"] = yes_no("Play from the Spotify app (Spotify Connect; needs Spotify Premium and a Soloist API key)?", values["SPOTIFY_ENABLED"])
    values["RADIO_ENABLED"] = yes_no("Play internet radio (the list of stations is in the app)?", values["RADIO_ENABLED"])
    values["AIRPLAY_ENABLED"] = yes_no("Play AirPlay from iPhone, iPad and Mac (the box is an AirPlay speaker)?", values["AIRPLAY_ENABLED"])
    ask_setting(values, "DEVICE_NAME", "The name of this box, in the Spotify app and in its own app:")

    old = "usb" if values["AUDIO_OUTPUT"] == "usb" else values["AUDIO_HAT_OVERLAY"]
    card = menu("Sound card. The headphone jack and HDMI sound are turned off.", old, [("usb", "USB DAC (Topping E30 ...)" + usb_cards()), *HATS])
    values["AUDIO_OUTPUT"], values["AUDIO_HAT_OVERLAY"] = ("usb", "") if card == "usb" else ("hat", card)
    if values["AUDIO_OUTPUT"] == "hat":
        free = settings.defaults(box.hostname, hat=True)
        for key in ("POWER_PIN", "RESET_PIN", "FAN_PIN"):
            if values[key].isdigit() and int(values[key]) in settings.HAT_PINS:
                values[key] = free[key]

    values["CASE"] = menu("Case:", values["CASE"], [("nespi", "RetroFlag NESPi Case+ (power switch, reset button, LED, fan)"), ("none", "Another case, or none")])
    if values["CASE"] == "nespi":
        values["SAFE_SHUTDOWN"] = yes_no("Use the power switch and the buttons of the case?\n(no: the case stays powered, and updates run when the box starts)", values["SAFE_SHUTDOWN"])
        if values["SAFE_SHUTDOWN"] == "yes":
            ask_pin(values, "POWER_PIN", "Power switch")
            ask_pin(values, "RESET_PIN", "Reset button")
            ask_pin(values, "LED_PIN", "LED of the case")
        ask_pin(values, "POWER_EN_PIN", "The pin that keeps the case powered")
    values["FAN_ENABLED"] = yes_no(f"Control a fan on a GPIO pin?\n(on at {values['FAN_TEMP_ON']} C, off at {values['FAN_TEMP_OFF']} C)", values["FAN_ENABLED"])
    if values["FAN_ENABLED"] == "yes":
        ask_pin(values, "FAN_PIN", "Fan")

    if values["CASE"] == "nespi" and values["SAFE_SHUTDOWN"] == "yes":
        values["UPDATE_TRIGGER"] = menu("When do the updates of Soloist and of the system packages run?", values["UPDATE_TRIGGER"] or "poweroff", [
            ("poweroff", "When the box is switched off"), ("boot", "When the box is switched on"), ("none", "Only when Soloist is too old to run")])
    else:
        values["UPDATE_TRIGGER"] = "boot"
    if values["UPDATE_TRIGGER"] != "none":
        if values["SPOTIFY_ENABLED"] == "yes":
            ask_setting(values, "SOLOIST_UPDATE_AFTER_DAYS", "Update Soloist when it is this many days old (1-89).\nIt stops working after 90 days.")
        values["APT_UPGRADE"] = yes_no("Update the system packages too?", values["APT_UPGRADE"])
        if values["APT_UPGRADE"] == "yes":
            ask_setting(values, "APT_UPGRADE_AFTER_DAYS", "Update the system packages at most every N days (0: each time):")

    ask_setting(values, "DEFAULT_VOLUME", "The volume until you change it for the first time (0-100):")
    ask_setting(values, "WEB_PORT", "Port of the app (HTTPS):")
    answers = dict(values)
    ask_passwords(box, answers)
    return answers


def ask_passwords(box, answers):
    stored = '"use_password": true' in (files.read(paths.PASSWORD) or '"use_password": true')
    answers["WEB_USE_PASSWORD"] = yes_no("Ask for a password when the app is opened?\n(no: everyone in your network can change the settings)", "yes" if stored else "no")
    if answers["WEB_USE_PASSWORD"] == "yes":
        keep = '"password"' in (files.read(paths.PASSWORD) or "")
        answers["WEB_PASSWORD"] = ask_secret("Password of the app.", keep)

    answers["HOTSPOT_ENABLED"] = yes_no("Open a Wi-Fi hotspot when the box has no network?\n(join it with a phone and choose your Wi-Fi; holding the reset button for 5 seconds opens it too)", answers["HOTSPOT_ENABLED"])
    if answers["HOTSPOT_ENABLED"] == "yes":
        ask_setting(answers, "HOTSPOT_FALLBACK_SECONDS", "Seconds without a network until the hotspot opens (60-300):")
        while True:
            answers["HOTSPOT_PASSWORD"] = ask_secret("Password of the hotspot (8 to 63 characters).", paths.HOTSPOT.exists())
            try:
                if answers["HOTSPOT_PASSWORD"]:
                    settings.check_hotspot_password(answers["HOTSPOT_PASSWORD"])
                break
            except settings.SettingError as err:
                message(str(err))
    if answers["SPOTIFY_ENABLED"] == "yes":
        answers["SOLOIST_API_KEY"] = ask("Soloist API key, from developer.spotify.com.\n\n" + (
            "One is stored: leave this empty to keep it." if box.old_key else "Leave this empty to add it later in the app."), kind="--passwordbox")


def ask_secret(text, stored):
    while True:
        answer = ask(text + ("\n\nLeave this empty to keep the stored one." if stored else ""), kind="--passwordbox")
        if answer or stored:
            return answer
        message("It cannot be empty.")


def summary(box):
    """What the box will be, for the last question."""
    values = box.values

    def on(key):
        return "on" if values[key] == "yes" else "off"

    card = "USB DAC" if values["AUDIO_OUTPUT"] == "usb" else values["AUDIO_HAT_OVERLAY"]
    case = "NESPi Case+" if values["CASE"] == "nespi" else "none"
    if values["FAN_ENABLED"] == "yes":
        case += f", fan on GPIO {values['FAN_PIN']}"
    key = "stored" if box.answers.get("SOLOIST_API_KEY") or box.old_key else "NOT SET, add it later in the app"
    return "\n".join((
        f"Name:       {values['DEVICE_NAME']}",
        f"Plays:      Spotify {on('SPOTIFY_ENABLED')}, radio {on('RADIO_ENABLED')}, AirPlay {on('AIRPLAY_ENABLED')}",
        f"Sound card: {card}",
        f"Case:       {case}",
        "Updates:    " + {"poweroff": "when the box is switched off", "boot": "when the box starts", "none": "only when Soloist is too old"}[values["UPDATE_TRIGGER"]],
        f"App:        port {values['WEB_PORT']}",
        f"Hotspot:    {on('HOTSPOT_ENABLED')}",
        f"API key:    {key}"))


def confirm(box, todo):
    """"install", "settings", or Cancelled. todo: what the steps are going to do."""
    head = f"Version {box.version.id}: {box.version.subject}"[:70]
    work = "\n".join(f"- {step.name}" for step, _ in todo) or "- only a check that everything works: nothing has to be changed"
    text = f"{head}\n\n{summary(box)}\n\nTo do:\n{work}"
    height = 7 + sum(len(re.findall(r".{1,72}", line)) or 1 for line in text.splitlines())
    rows = shutil.get_terminal_size().lines
    code, _ = dialog("--yes-button", "Install" if todo else "Check", "--no-button", "Change settings", *(["--scrolltext"] if height > rows else []),
                     "--yesno", text, min(height, rows), 78)
    if code not in (0, 1):
        raise Cancelled
    return "install" if code == 0 else "settings"
