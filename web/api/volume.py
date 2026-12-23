"""One shared volume level for both sources.

The level is the last value set by either source: the Spotify volume (phone slider or the page) or
the radio volume (radio page or mpv). The watcher in radio.py keeps the stored level in step with
both. Starting a source applies the stored level to it.
"""
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .common import SOLOIST_CTL, ApiError, feature_on, read_config, run

VOLUME_FILE = Path(os.environ.get("SPOTIFY_DAC_VOLUME", "/var/lib/spotify-dac/volume.json"))
FALLBACK_DEFAULT = 25  # used when DEFAULT_VOLUME is not set in the config


def default_level():
    """DEFAULT_VOLUME from the config page (0-100), or 25 when it is not set."""
    try:
        value = int(read_config().get("DEFAULT_VOLUME", FALLBACK_DEFAULT))
    except ValueError:
        return FALLBACK_DEFAULT
    return min(100, max(0, value))


def get_level():
    """The stored level, or None before the first sync (the watcher sets it at start)."""
    try:
        value = int(json.loads(VOLUME_FILE.read_text(encoding="utf-8"))["percent"])
        return min(100, max(0, value))
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        return None


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".volume-")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


# soloist.service reads this, so a Soloist that restarts begins at the level in use, not at its own 40.
# After a boot the file is missing, and it begins at DEFAULT_VOLUME from the config.
START_FILE = Path(os.environ.get("SPOTIFY_DAC_START_LEVEL", "/run/spotify-dac-level.env"))


def set_level(percent):
    _write(VOLUME_FILE, json.dumps({"percent": int(percent)}))
    try:
        _write(START_FILE, f"DEFAULT_VOLUME={int(percent)}\n")
    except OSError as err:  # the level itself is saved; only the start of Soloist would not know it
        print(f"volume: cannot write {START_FILE}: {err}", flush=True)


# /run is cleared at boot, so this marker is missing only on the first start of the web service after a boot.
BOOT_MARK = Path(os.environ.get("SPOTIFY_DAC_BOOT_MARK", "/run/spotify-dac-volume-started"))


def first_start_since_boot():
    """True the first time it is asked after a boot. A restart of the web service does not count."""
    if BOOT_MARK.exists():
        return False
    try:
        BOOT_MARK.parent.mkdir(parents=True, exist_ok=True)
        BOOT_MARK.touch()
    except OSError:
        pass  # no marker: the default is applied again on the next start, which is the safe side
    return True


def spotify_volume():
    """Soloist's current volume (what the phone slider sets), or None when Soloist doesn't answer."""
    rc, out, _ = run(SOLOIST_CTL + ["now", "--json"], timeout=5)
    if rc != 0:
        return None
    try:
        value = json.loads(out).get("volume")
    except json.JSONDecodeError:
        return None
    return int(round(value)) if isinstance(value, (int, float)) else None


def apply_to_spotify(percent):
    """Set Soloist's volume. Returns False when Soloist does not answer."""
    rc, _, _ = run(SOLOIST_CTL + ["volume", str(int(percent))], timeout=5)
    return rc == 0


def effective_level():
    """The stored shared level, or the default from the config page before any level is stored."""
    level = get_level()
    return level if level is not None else default_level()


def get_volume(req):
    return 200, {"percent": effective_level()}


def post_volume(req):
    value = req.json().get("percent")
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        raise ApiError(400, "percent must be a whole number from 0 to 100")
    set_level(value)
    applied = apply_to_spotify(value) if feature_on("spotify") else False
    from .radio import apply_to_radio  # local import: radio imports this module
    apply_to_radio(value)
    if feature_on("airplay"):
        from .airplay import set_volume as apply_to_airplay  # local import, same as radio
        apply_to_airplay(value)
    return 200, {"percent": value, "spotify_applied": applied}


# ---- keeping Soloist at the saved level ----
# The saved level is sent to Soloist when it starts answering. A level the phone or the page changes
# is accepted at once and kept. A refused saved level is sent again up to MAX_APPLY_TRIES times, then
# left alone until Soloist stops answering and comes back.
MAX_APPLY_TRIES = 5


def new_sync():
    return {"synced": False, "tries": 0}


def next_sync(sync, spotify_now, last_spotify, saved, starting=False):
    """What to do about Soloist's level on this tick. Returns (action, new_sync).

    action: ("set", percent) when Soloist's level was changed by the phone or the page (that change wins),
    ("apply", percent) when the saved level should be sent to Soloist, or None for nothing to do.
    starting: playback has just come to this device, and the level belongs to StartGuard: no change is taken over."""
    if spotify_now is None:
        return None, new_sync()  # Soloist is not answering: start over when it is back
    if starting:
        return (None if spotify_now == saved else ("apply", saved)), new_sync()
    if last_spotify is not None and spotify_now != last_spotify:
        return ("set", spotify_now), {"synced": True, "tries": 0}
    if sync["synced"] or sync["tries"] >= MAX_APPLY_TRIES:
        return None, sync
    return ("apply", saved), sync


def record_apply(sync, ok):
    """The result of sending the saved level: accepted, or refused (which counts as one try)."""
    if ok:
        return {"synced": True, "tries": 0}
    return {"synced": False, "tries": sync["tries"] + 1}


# ---- the first seconds of Spotify on this device ----
# When playback comes to this device, Spotify sends a level of its own about 0.1 s later (56% was seen while 25% was
# in use). Nobody chose that level now, so for START_SECONDS every other level is answered with the saved one.
# Soloist does not say who changed the level: a change in the Spotify app in these seconds is undone too.
START_SECONDS = 3
START_TRIES = 10  # answers in one start, so two sides that disagree do not go on for ever


class StartGuard:
    """Follows Soloist's events, and knows whether playback has just come to this device."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._active = False
        self._until = None
        self._tries = 0

    def starting(self):
        until = self._until
        return until is not None and self._clock() < until

    def event(self, event, saved):
        """The level to send to Soloist after this event, or None. saved: a function that returns the saved level."""
        kind = event.get("type")
        if kind in ("auth_state", "device_changed"):
            active = event.get("is_active") is True
            if active and not self._active:
                self._until, self._tries = self._clock() + START_SECONDS, 0
            self._active = active
        elif kind == "volume_changed" and self.starting() and self._tries < START_TRIES:
            level = saved()
            if event.get("volume") != level:
                self._tries += 1
                return level
        return None

    def lost(self):
        """Soloist is gone (a restart): it is not the active device any more."""
        self._active = False


start_guard = StartGuard()
level_ready = threading.Event()  # radio.watch_sources has set the level: until then the file has the one from before the boot


def follow_soloist(guard=start_guard):
    """Read Soloist's events until it stops, and keep the saved level while Spotify starts."""
    proc = subprocess.Popen(SOLOIST_CTL + ["trace"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, errors="replace")
    try:
        for line in proc.stdout:  # "<milliseconds> <event as JSON>"
            try:
                event = json.loads(line.partition(" ")[2])
            except ValueError:
                continue
            level = guard.event(event, effective_level) if isinstance(event, dict) else None
            if level is not None:
                print(f"volume: Spotify started with {event.get('volume')}%, back to {level}%", flush=True)
                apply_to_spotify(level)
    finally:
        guard.lost()
        proc.kill()
        proc.wait()
        proc.stdout.close()


def watch_starts(pause=2):
    """Runs beside radio.watch_sources, which looks only every 2 seconds: too late for the start of a song."""
    level_ready.wait(30)
    last_error = None
    while True:
        try:
            if feature_on("spotify"):
                follow_soloist()
            last_error = None
        except Exception as err:  # the watcher must never stop, but its errors go to the journal, each one once
            message = f"{type(err).__name__}: {err}"
            if message != last_error:
                print(f"volume: cannot follow Soloist: {message}", flush=True)
                last_error = message
        time.sleep(pause)
