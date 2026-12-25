"""AirPlay receiver (shairport-sync, a systemd service running as the soloist user).

Settings decides whether AirPlay is allowed (AIRPLAY_ENABLED). The Playing screen starts and stops the
receiver. The receiver is never started at boot: the user turns it on in the app.

The volume of the Apple device and the level of the box are one. The receiver tells every change over D-Bus, and passes on
"volume up" and "volume down" to the device. An iPhone does not obey a command for a certain level (tried with AirPlay/1005.13).
"""
import json
import subprocess
import threading
import time

from .. import settings
from ..system import ApiError, in_session, kill, run, service_runs, systemctl
from . import feature_on, installed

UNIT = "spotify-dac-airplay"
STREAM = "shairport"  # how its stream is called in PipeWire
BUS_NAME, BUS_PATH = "org.gnome.ShairportSync", "/org/gnome/ShairportSync"
REMOTE = BUS_NAME + ".RemoteControl"
PROPERTIES = "org.freedesktop.DBus.Properties"

STEP = 100 / 16      # one "volume up" of an iPhone
START_SECONDS = 3    # a device that connects sends its own level: nobody chose that one now, so the box keeps its level
ARRIVE_SECONDS = 1   # until the device has done the steps; then they are counted again
ECHO_SECONDS = 3     # until then a level on the way to the wanted one is an answer, and not a choice of the user
MAX_TRIES = 3        # for one level: a device may not obey at all
STREAM_SECONDS = 1   # until PipeWire reports a level that it was given
STREAM_TRIES = 5


def percent_of(volume):
    """AirPlay's volume: -30 to 0, and -144 is silence."""
    return min(100.0, max(0.0, (volume + 30) / 30 * 100))


class Device:
    """What is known about the volume of the Apple device, and the steps that bring it to the level of the box."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.gone()

    def gone(self):
        self.level = None        # in percent; None: no device, or not known
        self._connected = self._remote = False
        self._start_until = 0.0
        self._forget_steps()
        self._wanted, self._tries = None, 0

    def _forget_steps(self):
        self._way = None         # (level now, level after the steps)
        self._way_until = self._next = 0.0

    def found(self, properties):
        """The state when the box begins to listen: nothing in it is a new choice."""
        self.gone()
        self._connected = bool(properties.get("Client") or properties.get("Active"))
        self._remote = bool(properties.get("Available"))
        if self._connected and "Volume" in properties:
            self.level = percent_of(properties["Volume"])

    def changed(self, properties):
        """Properties that the receiver reports. Returns the level that the user chose on the device, or None."""
        if properties.get("Client") == "":
            self.gone()
        if properties.get("Client") or properties.get("Active"):
            self._connected = True
            self._start_until, self._tries = self._clock() + START_SECONDS, 0
        if "Available" in properties:
            self._remote, self._tries = bool(properties["Available"]), 0
        if "Volume" not in properties or not self._connected:
            return None
        before, self.level = self.level, percent_of(properties["Volume"])
        if before is not None and abs(self.level - before) < 0.1:
            return None
        if self._on_the_way() or self._clock() < self._start_until:
            return None
        self._forget_steps()
        return round(self.level)

    def _on_the_way(self):
        """Whether the new level is the answer to a step."""
        if self._way is None or self._clock() >= self._way_until:
            return False
        last, end = self._way
        steps = (self.level - last) / STEP
        whole = abs(steps - round(steps)) < 0.1 or self.level in (0, 100)  # the last step ends at the end of the scale
        if not whole or not min(last, end) - 1 <= self.level <= max(last, end) + 1:
            return False
        self._way = self.level, end
        if abs(self.level - end) < 1:
            self._next = 0.0  # it is there: a newer level need not wait
        return True

    def steps(self, wanted):
        """(steps up, or down when negative, to be sent now; seconds until the next look)"""
        if self.level is None or not self._remote:
            return 0, 3600
        count = round((wanted - self.level) / STEP)
        if wanted != self._wanted:
            self._wanted, self._tries = wanted, 0
        now = self._clock()
        if count == 0:
            return 0, 3600
        if now < self._next:
            return 0, self._next - now
        if self._tries >= MAX_TRIES:
            return 0, 3600
        self._tries += 1
        self._way = self.level, min(100.0, max(0.0, self.level + count * STEP))
        self._next, self._way_until = now + ARRIVE_SECONDS, now + ECHO_SECONDS
        return count, ARRIVE_SECONDS


class AirPlay:
    def __init__(self, sound, chosen=lambda percent: None, wake=lambda: None):
        """chosen(percent): the user changed the volume on the Apple device. wake(): bring() has something to do."""
        self._sound, self._chosen, self._wake = sound, chosen, wake
        self._device = Device()
        self._lock = threading.Lock()  # around the device and the level that it follows; taken before the lock of the player
        self._closed = threading.Event()
        self._reader = None  # the program that tells the events
        self._stream, self._stream_tries, self._stream_next = None, 0, 0.0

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

    # ---------- one level ----------

    def bring(self, level):
        """Brings the level of the box to the sound and to the Apple device. level: a function that returns it.
        Returns the seconds until the next look."""
        if not self.active:
            with self._lock:
                self._device.gone()
            return 3600
        pause = self._bring_stream(level())
        with self._lock:  # a choice on the device changes both sides under this lock, so it is not taken back here
            count, look = self._device.steps(level())
        if count:
            self._send(count)
        return min(pause, look)

    def _bring_stream(self, percent):
        """A new stream starts at the level that PipeWire remembers. The receiver begins with silence, so nobody hears that."""
        levels = self._sound.levels(STREAM)
        if all(level == percent for level in levels.values()):
            self._stream = None
            return 3600
        target, now = (percent, sorted(levels)), time.monotonic()
        if target != self._stream:
            self._stream, self._stream_tries = target, 0
        elif now < self._stream_next:
            return self._stream_next - now
        if self._stream_tries >= STREAM_TRIES:
            return 3600
        self._stream_tries, self._stream_next = self._stream_tries + 1, now + STREAM_SECONDS
        self._sound.set_volume(STREAM, percent)
        return STREAM_SECONDS

    def _send(self, count):
        """Each call returns when the device has the command, so they stay in order."""
        call = f'busctl --user call {BUS_NAME} {BUS_PATH} {REMOTE} {"VolumeUp" if count > 0 else "VolumeDown"}'
        run(in_session("sh", "-c", f'i=0; while [ $i -lt {abs(count)} ]; do {call} || exit 1; i=$((i+1)); done'))

    def heard(self, properties):
        with self._lock:
            percent = self._device.changed(properties)
            if percent is not None:
                self._chosen(percent)
        self._wake()

    def follow(self):
        """Until close(). Each error is printed once."""
        last_error = None
        while not self._closed.is_set():
            error = last_error
            if feature_on("airplay"):
                try:
                    self.read_events()
                    error = "the session bus is gone"
                except (ApiError, OSError) as err:
                    error = str(err)
            if error != last_error and not self._closed.is_set():
                last_error = error
                print(f"airplay: {error}; trying again", flush=True)
            self._closed.wait(3)

    def close(self):
        self._closed.set()
        if self._reader:
            kill(self._reader)

    def read_events(self):
        """Until the session bus ends."""
        match = f"--match=type='signal',interface='{PROPERTIES}',path='{BUS_PATH}'"
        self._reader = reader = subprocess.Popen(in_session("busctl", "--user", "--json=short", match, "monitor"),
                                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                                 start_new_session=True)
        try:
            time.sleep(0.5)  # it listens from now on: nothing is lost between the first look and the first event
            self.look()
            for line in reader.stdout:
                properties = changes(line)
                if properties:
                    self.heard(properties)
        finally:
            kill(reader)
            reader.wait()
            reader.stdout.close()

    def look(self):
        """The state of a receiver that runs already, after a restart of the web interface."""
        properties = {}
        for interface in (BUS_NAME, REMOTE) if self.active else ():
            rc, out, _ = run(in_session("busctl", "--user", "--json=short", "call", BUS_NAME, BUS_PATH, PROPERTIES, "GetAll", "s", interface))
            if rc == 0:
                properties.update(values(interface, json.loads(out)["data"][0]))
        with self._lock:
            self._device.found(properties)
        self._wake()


def values(interface, found):
    """The properties that are used here. Each interface has a "Volume" of its own."""
    names = {BUS_NAME: ("Active", "Volume"), REMOTE: ("Available", "Client")}.get(interface, ())
    return {name: found[name]["data"] for name in names if name in found}


def changes(line):
    """The properties in one line of "busctl monitor"."""
    try:
        interface, found = json.loads(line)["payload"]["data"][:2]
        return values(interface, found)
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}
