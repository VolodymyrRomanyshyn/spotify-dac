"""One level for all sources: the last one set, by the app or by the Spotify app. It is kept over a restart, not over a boot.

Also the first seconds of Spotify on this device: see StartGuard."""
import json
import threading
import time

from . import files, paths, settings

VOLUME_FILE = paths.APP_STATE / "volume.json"
# soloist.service reads this, so a Soloist that restarts begins at the level in use, not at its own 40.
# After a boot the file is missing, and it begins at DEFAULT_VOLUME from the config.
START_FILE = paths.APP_RUN / "level"
# /run is cleared at boot, so this marker is missing only on the first start of the web service after a boot.
BOOT_MARK = paths.APP_RUN / "started"
WRITE_SECONDS = 1  # a finger on the slider of the phone makes many changes: at most one write in this time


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


def stored():
    """The stored level, or None when there is none."""
    try:
        return min(100, max(0, int(json.loads(VOLUME_FILE.read_text(encoding="utf-8"))["percent"])))
    except (OSError, KeyError, ValueError, TypeError):
        return None


class Level:
    def __init__(self):
        self._lock = threading.Lock()
        self._percent = None
        self._written = self._at = None

    def begin(self):
        """Every boot begins at the default level (Settings: DEFAULT_VOLUME)."""
        level = None if first_start_since_boot() else stored()
        self._percent = int(settings.current()["DEFAULT_VOLUME"]) if level is None else level
        self.save()

    @property
    def percent(self):
        return int(settings.current()["DEFAULT_VOLUME"]) if self._percent is None else self._percent

    def set(self, percent):
        self._percent = int(percent)
        if self._at is None or time.monotonic() - self._at >= WRITE_SECONDS:
            self.save()

    def save_soon(self):
        """Writes what is not written yet, when it is time. Returns the seconds until then."""
        if self._percent == self._written:
            return 3600
        left = (self._at or 0) + WRITE_SECONDS - time.monotonic()
        if left <= 0:
            self.save()
        return left if left > 0 else 3600

    def save(self):
        with self._lock:
            percent, self._at = self._percent, time.monotonic()
            if percent is None or percent == self._written:
                return
            for path, text in ((VOLUME_FILE, json.dumps({"percent": percent})), (START_FILE, f"{percent}\n")):
                try:
                    files.write(path, text)
                except OSError as err:
                    print(f"volume: cannot write {path}: {err}", flush=True)
            self._written = percent


# When playback comes to this device, Spotify sends a level of its own about 0.1 s later (56% was seen while 25% was
# in use). When it comes paused, that level comes only with the first sound: 100% was seen 0.9 s after somebody pressed Play,
# and 8 s after playback had come here. So the first sound begins these seconds again. Nobody chose that level now, so for
# START_SECONDS every other level is answered with the saved one.
# Soloist does not say who changed the level: a change in the Spotify app in these seconds is undone too.
START_SECONDS = 3
START_TRIES = 10  # answers in one start, so two sides that disagree do not go on for ever


class StartGuard:
    """Follows Soloist's events, and knows whether playback has just come to this device, or is heard there for the first time since."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._active = self._playing = False
        self._heard = False  # since playback has come to this device
        self._until = None
        self._tries = 0
        self.starts = 0  # how often these seconds have begun

    def starting(self):
        until = self._until
        return until is not None and self._clock() < until

    def event(self, event, saved):
        """The level to send to Soloist after this event, or None. saved: a function that returns the saved level."""
        kind = event.get("type")
        if kind in ("auth_state", "device_changed"):
            active = event.get("is_active") is True
            if active and not self._active:
                self._heard = self._playing
                self._begin()
            self._active = active
        elif kind in ("playback_state", "playback_changed"):
            self._playing = event.get("status") == "playing"
            if not self._playing and self.starting():
                self._heard = False  # the "playing" before was of another device, or only for a moment: the first sound is still to come
            if self._playing and self._active and not self._heard:
                self._heard = True
                self._begin()
        elif kind == "volume_changed" and self.starting() and self._tries < START_TRIES:
            level = saved()
            if event.get("volume") != level:
                self._tries += 1
                return level
        return None

    def _begin(self):
        self._until, self._tries, self.starts = self._clock() + START_SECONDS, 0, self.starts + 1

    def lost(self):
        """Soloist is gone (a restart): it is not the active device any more."""
        self._active = self._playing = False
