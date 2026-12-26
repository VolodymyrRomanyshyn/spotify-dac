"""Which services run on this box, when they are restarted, and whether they work."""
import time

from .. import paths, settings, takeover
from . import source
from .engine import SetupError

ALL = "."  # reads files of its version while it runs: it must never stay with a version that is removed later
# service: (its files in a version, its settings). It is restarted when one of them changed, or its own unit file.
USES = {
    "soloist": ((), ("DEVICE_NAME", "SOLOIST_WS_PORT", "SOLOIST_API_KEY")),
    "nespi-fan": (("bin/nespi-fan",), ("GPIO_CHIP", "FAN_PIN", "FAN_TEMP_ON", "FAN_TEMP_OFF", "FAN_STARTUP_SECONDS", "FAN_POLL_SECONDS")),
    "nespi-power": (("bin/nespi-power",), ("GPIO_CHIP", "POWER_PIN", "RESET_PIN", "LED_PIN", "POWER_EN_PIN", "HOLD_SECONDS", "SYNC_SECONDS",
                                          "UPDATE_TIMEOUT_MINUTES", "ENABLE_RESET", "UPDATE_TRIGGER", "SAFE_SHUTDOWN", "SOLOIST_WS_PORT")),
    "spotify-dac-helper": ((ALL,), ("HOTSPOT_FALLBACK_SECONDS",)),
    "spotify-dac-netwatch": ((), ()),  # only of a version from before the helper
    "spotify-dac-web": ((ALL,), ("WEB_PORT",)),
    # Nothing of its own version, so a station goes on during an update. After the web interface: one from before this service
    # existed has its own mpv at the same socket, and would take the level of this one (100%) for a change by the user.
    "spotify-dac-radio": ((), ()),
}
# how the messages call them
NAMES = {"soloist": "Soloist (Spotify)", "nespi-fan": "The fan of the case", "nespi-power": "The power switch of the case",
         "spotify-dac-radio": "The internet radio", "spotify-dac-netwatch": "The network watcher", "spotify-dac-helper": "The helper of the app", "spotify-dac-web": "The app"}
VOLUME = "spotify-dac-volume"
AIRPLAY = "spotify-dac-airplay"  # runs only when the user turned it on: then it is restarted too
AIRPLAY_FILES = ("files/airplay",)
SOUND_FILES = ("/etc/pipewire/", "/etc/wireplumber/")
SOUND = "sound"  # PipeWire and WirePlumber in the session of the user "soloist"
CHECK_SECONDS = 60
STABLE_ROUNDS = 3  # a program that stops right after its start is running for a moment too


def has_helper():
    """The version to go back to may be one from before the helper."""
    return (paths.UNITS / "spotify-dac-helper.service").exists()


def wanted(values):
    """({service: starts with the box}, the services that run now)"""
    def yes(key):
        return values[key] == "yes"

    at_boot = values["UPDATE_TRIGGER"] == "boot"
    helper = has_helper()
    enabled = {
        "soloist": yes("SPOTIFY_ENABLED"),
        # a version from before this service may be the one to go back to
        "spotify-dac-radio": yes("RADIO_ENABLED") and (paths.UNITS / "spotify-dac-radio.service").exists(),
        VOLUME: True,
        "spotify-dac-web": True,
        "spotify-dac-setup": True,
        "spotify-dac-helper": helper,
        "spotify-dac-netwatch": yes("HOTSPOT_ENABLED") and not helper,
        "nespi-power": values["CASE"] == "nespi",
        "nespi-fan": yes("FAN_ENABLED"),
        "spotify-dac-boot-update": at_boot and yes("SPOTIFY_ENABLED"),
        "spotify-dac-boot-apt": at_boot and yes("APT_UPGRADE"),
        "spotify-dac-airplay": False,   # started in the app, never with the box
        "shairport-sync": False,        # the receiver of the package; ours is spotify-dac-airplay
    }
    running = [name for name in USES if enabled[name] and (name != "soloist" or settings.api_key())]
    return enabled, running


def state(box, name, question):
    return box.commands.run("systemctl", question, f"{name}.service", timeout=30)[1].strip().rpartition("\n")[2]


def problems(box, values):
    """What is not as wanted, as {service: "enable", "disable", "start" or "stop"}. A service may be missing here with both."""
    enabled, running = wanted(values)
    found = []
    for name, on in enabled.items():
        now = state(box, name, "is-enabled")
        if on and now != "enabled":
            found.append((name, "enable"))
        if not on and now == "enabled":
            found.append((name, "disable"))
    for name in USES:
        now = state(box, name, "is-active")
        if name in running and now not in ("active", "activating", "reloading"):
            found.append((name, "start"))
        # nespi-power holds the pin that keeps the case powered: it goes on until the box is switched off
        if not enabled[name] and name != "nespi-power" and now in ("active", "activating", "reloading"):
            found.append((name, "stop"))
    for name in ("shairport-sync", *(["spotify-dac-airplay"] if values["AIRPLAY_ENABLED"] == "no" else [])):
        if state(box, name, "is-active") == "active":
            found.append((name, "stop"))
    return found


def follow(old, new, changed):
    """What the services do after the app has changed settings: [(service, "enable", "disable", "start", "stop" or "restart")].
    old, new: every setting before and after; changed: the names of those that changed, with SOLOIST_API_KEY."""
    before, enabled, running = wanted(old)[0], *wanted(new)
    todo = [(name, "enable" if on else "disable") for name, on in enabled.items() if on != before[name]]
    # nespi-power holds the pin that keeps the case powered: it goes on until the box is switched off
    todo += [(name, "stop") for name in USES if before[name] and not enabled[name] and name != "nespi-power"]
    if old["AIRPLAY_ENABLED"] == "yes" and new["AIRPLAY_ENABLED"] == "no":
        todo.append(("spotify-dac-airplay", "stop"))
    again = [name for name in USES if name in running and before[name] and changed & set(USES[name][1])]
    if "nespi-fan" in again and ("nespi-power" in again or not before["nespi-power"] and "nespi-power" in running):
        # the power switch may get the pin that the fan leaves: it has to be free first
        todo.append(("nespi-fan", "stop"))
    for name in ("nespi-power", *(name for name in USES if name != "nespi-power")):
        if name in again:
            todo.append((name, "restart"))
        elif name in running and not before[name]:
            todo.append((name, "start"))
    return todo


def to_restart(old, new, changed_files, changed_settings):
    """The services that a change touches. old, new: folders of versions; old is None on a box without versions."""
    names = set()
    for name, (parts, keys) in USES.items():
        if (f"/etc/systemd/system/{name}.service" in changed_files or changed_settings & set(keys)
                or parts and (old is None or old != new and (ALL in parts or source.digest(old, parts) != source.digest(new, parts)))):
            names.add(name)
    if any(path.startswith(SOUND_FILES) for path in changed_files):
        names |= {SOUND, "soloist", "spotify-dac-radio"}
    if (SOUND in names or f"/etc/systemd/system/{VOLUME}.service" in changed_files or "DAC_SINK_PATTERN" in changed_settings):
        names.add(VOLUME)
    if f"/etc/systemd/system/{AIRPLAY}.service" in changed_files or old and source.digest(old, AIRPLAY_FILES) != source.digest(new, AIRPLAY_FILES):
        names.add(AIRPLAY)
    return names


def apply(box, restart):
    """Turns on, off and restarts what is needed, with the settings on the disk."""
    values = settings.current()
    run = box.commands.run
    run("systemctl", "daemon-reload")
    if SOUND in restart:
        restart_sound(box)
    todo = problems(box, values)
    for name, action in todo:
        if action in ("enable", "disable", "stop"):
            box.screen.doing(f"{action} {name}")
            run("systemctl", action, f"{name}.service")
            if action == "stop":  # one that did not end nicely is "failed" for systemd, until the box restarts
                run("systemctl", "reset-failed", f"{name}.service")
    if not has_helper() and takeover.MARK.exists():
        run("systemctl", "stop", "spotify-dac-web.service")
        takeover.give_back()
    running = wanted(values)[1]
    start = {name for name, action in todo if action == "start"}
    for name in USES:  # in this order
        if name in running and name in restart | start and not (name == "soloist" and box.reboot):
            box.screen.doing(f"starting {name}")
            run("systemctl", "restart", f"{name}.service")
    if AIRPLAY in restart:
        run("systemctl", "try-restart", f"{AIRPLAY}.service")
    if VOLUME in restart and not box.reboot:
        # a USB DAC that is switched off lets it wait for a minute: that is no reason to wait here
        run("systemctl", "restart", "--no-block", f"{VOLUME}.service")


def restart_sound(box):
    uid = box.uid()
    session = ("runuser", "-u", paths.SOLOIST_USER, "--", "env", f"XDG_RUNTIME_DIR=/run/user/{uid}", "systemctl", "--user")
    box.commands.run(*session, "enable", "pipewire.socket", "pipewire-pulse.socket", "wireplumber.service")
    box.commands.run(*session, "restart", "pipewire.service", "pipewire-pulse.service", "wireplumber.service")


# ---------- does it work? ----------

def working(box):
    return [name for name in USES if state(box, name, "is-active") == "active"]


def not_working(box, names):
    """(service, text for the user) for the first of these that does not work, or None."""
    for name in names:
        if state(box, name, "is-active") != "active":
            return name, f"{NAMES[name]} does not start."
    if "spotify-dac-web" in names:
        port = settings.current()["WEB_PORT"]
        for path, right in (("/", ("200",)), ("/api/device", ("200", "401"))):  # 401: it wants the password
            code = box.commands.run("curl", "-sk", "--max-time", "10", "-o", "/dev/null", "-w", "%{http_code}",
                                    f"https://127.0.0.1:{port}{path}", timeout=20)[1]
            if code not in right:
                return "spotify-dac-web", "The app does not answer."
    return None


def check(box, names, after_change=True):
    """Waits until these services work. SetupError when they do not after a minute."""
    end = time.monotonic() + box.seconds(CHECK_SECONDS)
    good = 0
    while True:
        wrong = not_working(box, names)
        good = 0 if wrong else good + 1
        if good >= (STABLE_ROUNDS if after_change else 1):
            return
        if wrong and time.monotonic() > end:
            raise SetupError(wrong[1], f"See why: sudo journalctl -b -n 50 -u {wrong[0]}")
        box.screen.doing(f"waiting for {wrong[0]}" if wrong else "watching")
        time.sleep(box.seconds(3))
