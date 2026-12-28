"""What a screen at the box shows above the login line: the address of the app, and how the box is.

agetty, the program behind the login line, shows the file ISSUE. It is in memory (/run), so nothing here writes to the SD card, and
after a restart of the box it is written anew. The program dac-console looks how things are, and changes the text when it is not right:
- after each start of the app, also one that did not succeed (spotify-dac-console.service);
- when the network or the name of the box has changed (files/networkmanager/dispatcher).
Nothing starts it when an app that was ready ends later: the text is then from before, until one of these happens.
The first start of a box from the image (image/first-start) says itself how far it is.

Everybody in the room can read it: no passwords and no keys, and no text that may hold one.
"""
import fcntl
import socket
import subprocess
import textwrap

from . import files, network, paths, settings
from .setup import state

PRODUCT = "Spotify DAC"
UNIT = "/etc/systemd/system/spotify-dac-console.service"
ISSUE = paths.RUN / "issue.d/spotify-dac.issue"
STATE = paths.RUN / "spotify-dac-console"
SETUP = STATE / "setup"  # there while a box from the image is not set up. The content is the problem, or nothing
HOTSPOT_ADDRESS = "10.42.0.1"
WIDTH = 78
LINE = "-" * WIDTH  # the console of Raspberry Pi OS shows a new text below the old one: the lowest one is right
CERTIFICATE = "The browser warns about the certificate, because the box made it itself. Go on."


# ---------- what has happened ----------

def setting_up(problem=""):
    """The first start of a box from the image. A new try does not hide why the one before did not succeed."""
    _change(lambda: files.write(SETUP, problem) if problem or not SETUP.exists() else None)


def set_up():
    _change(lambda: files.remove(SETUP))


def look_again():
    _change(lambda: None)


def remove():
    """For uninstalling, and for a version without it."""
    try:
        for path in (ISSUE, STATE):
            files.remove(path)
    except OSError as err:  # dac-console may run at this moment
        print(f"the text for a connected screen was not removed: {err}", flush=True)
    _reload()


def _change(what):
    """One at a time: the network may change while the app starts. A screen that is not right must never stop anything else."""
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with files.open_lock(STATE / "lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            what()
            new = text()
            if files.read(ISSUE) != new:
                files.write(ISSUE, new)
                _reload()
    except (OSError, ValueError) as err:
        print(f"the text for a connected screen was not changed: {err}", flush=True)


def _reload():
    """Every login line that waits is shown once more, with the new text above it."""
    try:
        subprocess.run(["agetty", "--reload"], check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass  # the next login line shows it


# ---------- the text ----------

def numbers():
    """The IPv4 addresses of the box; the app has no others."""
    try:
        found = subprocess.run(["hostname", "-I"], capture_output=True, text=True, check=False, timeout=10).stdout.split()
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [number for number in found if "." in number]


def hotspot_name():
    return network.NmcliWifi().look().hotspot_on_air or network.hotspot_name()


def app_problem():
    """"" when the app answers, None when it has not been started yet."""
    try:
        output = subprocess.run(["systemctl", "show", "--property=ActiveState,Result,InactiveEnterTimestampMonotonic", "spotify-dac-web.service"],
                                capture_output=True, text=True, check=False, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if found.get("ActiveState") == "active":
        return ""
    if found.get("Result", "success") == "success":
        if found.get("ActiveState") != "inactive" or found.get("InactiveEnterTimestampMonotonic", "0") == "0":
            return None
        return "It was stopped by hand. To start it: sudo systemctl start spotify-dac-web"
    return f"It has stopped ({found['Result']}). It is started again and again.\nSee why: sudo journalctl -b -n 50 -u spotify-dac-web"


def text():
    setup, app, found = files.read(SETUP), app_problem(), numbers()
    if setup is not None:
        lines = ["not set up yet", *wrap(setup)] if setup else ["being set up", "This takes a few minutes. Please do not switch the box off."]
    elif app is None:
        lines = ["starting"]
    elif app:
        lines = ["the app does not run", *wrap(app)]
    elif state.read() == state.NEW:
        lines = ["waiting for you", "Open the app and answer a few questions. Then the box is ready."]
    else:
        lines = ["ready"]
    lines[0] = f"{PRODUCT}: {lines[0]}"
    return "\n" + "".join(plain(line) + "\n" for line in [LINE] + lines + where(found, ready=setup is None and app == "")) + "\n"


def where(found, ready):
    """How to get to the app."""
    at_home = [number for number in found if number != HOTSPOT_ADDRESS]
    if ready and not at_home:
        if HOTSPOT_ADDRESS not in found:
            return ["The box has no network. Check its cable or its Wi-Fi."]
        return wrap(f'The box has no network, so it has a Wi-Fi of its own: "{hotspot_name()}". Join it with a phone and open http://{HOTSPOT_ADDRESS}')
    port = settings.current()["WEB_PORT"]
    name = socket.gethostname().partition(".")[0]
    return ["Open this address on a phone or computer in the same network:" if ready else "The address of the app, when it runs:",
            f"    https://{name}.local:{port}",
            *(f"    https://{number}:{port}   (if that opens nothing, or another box)" for number in at_home[:1]),
            *([CERTIFICATE] if ready else [])]


def wrap(problem):
    return [part for line in problem.splitlines() for part in textwrap.wrap(line, WIDTH)]


def plain(line):
    """agetty has commands that begin with a backslash, and the screen has some that begin with an escape character."""
    return "".join(letter if letter.isprintable() else " " for letter in line).replace("\\", "\\\\")


def main():
    look_again()
