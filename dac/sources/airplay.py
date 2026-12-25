"""AirPlay receiver (shairport-sync, a systemd service running as the soloist user).

Settings decides whether AirPlay is allowed (AIRPLAY_ENABLED). The Playing screen starts and stops the
receiver. The receiver is never started at boot: the user turns it on in the app.
"""
from .. import settings
from ..system import ApiError, service_runs, systemctl
from . import installed

UNIT = "spotify-dac-airplay"
STREAM = "shairport"  # how its stream is called in PipeWire


class AirPlay:
    def __init__(self, sound):
        self._sound = sound

    @property
    def active(self):
        return service_runs(UNIT)

    @property
    def playing(self):
        """True while an Apple device streams into the DAC."""
        return bool(self._sound.plays(STREAM)) and self.active

    def now(self):
        active = self.active
        return {"installed": installed("airplay"), "enabled": settings.is_on("AIRPLAY_ENABLED"), "active": active,
                "playing": active and bool(self._sound.plays(STREAM)), "name": settings.current()["DEVICE_NAME"] + " AirPlay"}

    def start(self):
        ok, detail = systemctl("start", f"{UNIT}.service")
        if not ok:
            raise ApiError(502, f"AirPlay did not start: {detail}")

    def stop(self):
        ok, detail = systemctl("stop", f"{UNIT}.service", timeout=30)  # the phone sees it as gone
        if not ok:
            raise ApiError(502, f"AirPlay did not stop: {detail}")

    def set_volume(self, percent):
        if self.active:
            self._sound.set_volume(STREAM, percent)
