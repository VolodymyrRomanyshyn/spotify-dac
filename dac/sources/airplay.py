"""AirPlay receiver (shairport-sync, a systemd service running as the soloist user).

Settings decides whether AirPlay is allowed (AIRPLAY_ENABLED). The Playing screen starts and stops the
receiver. The receiver is never started at boot: the user turns it on in the app.

The volume of the Apple device and the level of the box are one. The receiver tells every change over D-Bus, and passes on
"volume up" and "volume down" to the device. An iPhone does not obey a command for a certain level (tried with AirPlay/1005.13).
"""
import contextlib
import json
import os
import select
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
# A device that connects sends its own level at once: nobody chose that one now, so the box keeps its level. The receiver does not
# tell a device that comes back from one that plays again after a pause: there a choice in the first second is taken back too.
START_SECONDS = 2
AGAIN_SECONDS = 1
ANSWER_SECONDS = 1   # until the device has reported a step; then it gets another one
ECHO_SECONDS = 3     # until then a step in that direction is a late answer, and not a choice of the user
MAX_MISSES = 3       # steps without an answer: a device may not obey at all
MAX_TURNS = 2        # changes of direction for one level: the steps of a device may be larger than STEP
STREAM_SECONDS = 1   # until PipeWire reports a level that it was given
STREAM_TRIES = 5
CALL_SECONDS = 5     # for one step, until the program that sends it is started again


def percent_of(volume):
    """AirPlay's volume: -30 to 0, and -144 is silence."""
    return min(100.0, max(0.0, (volume + 30) / 30 * 100))


class Device:
    """What is known about the volume of the Apple device, and the steps that bring it to the level of the box.

    Each step waits for the report of the one before, so a new level or a choice on the device is never behind a row of old steps."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.gone()

    def gone(self):
        """The receiver is another one, or does not run."""
        self.level = None        # in percent; None: not known
        self._connected = False  # since the receiver runs: it does not tell when a device leaves
        self._playing = self._remote = False
        self._start_until = 0.0
        self._owed = []          # [direction, until]: the steps that are not reported yet
        self._next = 0.0
        self._wanted = None
        self._try_again()

    def _try_again(self):
        self._misses = self._turns = self._direction = 0

    def found(self, properties):
        """The state when the box begins to listen: nothing in it is a new choice."""
        self.gone()
        self._connected = bool(properties.get("Client") or properties.get("Active"))
        self._playing, self._remote = bool(properties.get("Active")), bool(properties.get("Available"))
        if self._connected and "Volume" in properties:
            self.level = percent_of(properties["Volume"])

    def changed(self, properties, box, new=True):
        """Properties that the receiver reports. box: the level of the box. new: another device than before.
        Returns the level that the user chose on the device, or None."""
        if begins(properties):
            self._connected = True
            self._start_until = max(self._start_until, self._clock() + (START_SECONDS if new else AGAIN_SECONDS))
            self._try_again()
        if "Active" in properties:
            self._playing = bool(properties["Active"])
        if "Available" in properties:
            self._remote = bool(properties["Available"])
            self._try_again()
        if "Volume" not in properties or not self._connected:
            return None
        before, self.level = self.level, percent_of(properties["Volume"])
        if before is None or abs(self.level - before) < 0.1 or self._is_answer(self.level - before) or self._clock() < self._start_until:
            return None
        self._try_again()
        if before > box + STEP / 2 + 0.1 and self.level > box:
            # the device was louder than the box, and still is: "a bit less" there must not make the box louder
            return round(box * self.level / before if self.level < before else min(100, box + self.level - before))
        return round(self.level)

    def _is_answer(self, change):
        """Whether the device has done a step that it was told. The last step before the end of the scale is smaller."""
        self._forget_lost_steps()
        for step in self._owed:
            if 0 < change * step[0] < 1.5 * STEP:
                self._owed.remove(step)
                self._misses = 0
                if not self._owed:
                    self._next = 0.0
                return True
        return False

    def _forget_lost_steps(self):
        now = self._clock()
        self._owed = [step for step in self._owed if now < step[1]]

    def step(self, wanted):
        """(1: a step up is to be sent now, -1: down, 0: none; seconds until the next look). After a step comes sent()."""
        if wanted != self._wanted:
            self._wanted = wanted
            self._try_again()
        if self.level is None or not self._remote or not self._playing:  # one that has left may play somewhere else now
            return 0, 3600
        self._forget_lost_steps()
        now, count = self._clock(), round((wanted - self.level) / STEP)
        direction = (count > 0) - (count < 0)
        if (count - sum(way for way, _ in self._owed)) * direction <= 0:  # the steps under way are enough, or none is needed
            return 0, max(0.01, min((until for _, until in self._owed), default=now + 3600) - now)
        if now < self._next:
            return 0, self._next - now
        turn = self._direction == -direction
        if self._misses >= MAX_MISSES or turn and self._turns >= MAX_TURNS:
            return 0, 3600
        self._turns += turn
        self._misses, self._direction = self._misses + 1, direction
        self._owed.append([direction, float("inf")])  # its report may come before sent()
        return direction, 0

    def sent(self, done):
        """The device has the step, or (not done) could not get it."""
        now = self._clock()
        for step in self._owed:
            if step[1] == float("inf"):
                step[1] = now + ECHO_SECONDS
                self._next = now + ANSWER_SECONDS
        if not done:
            self._next = now + ANSWER_SECONDS


class Remote:
    """Sends the steps: one program that stays, because starting one as the user "soloist" for each step takes too long."""

    PROGRAM = (f'while read -r step; do busctl --user call {BUS_NAME} {BUS_PATH} {REMOTE} "$step" </dev/null >/dev/null 2>&1; '
               'echo $?; done')

    def __init__(self):
        self._process = None

    def send(self, direction):
        """Returns whether the device got it."""
        process = self._process
        try:
            if process is None or process.poll() is not None:
                self.close()
                self._process = process = subprocess.Popen(in_session("sh", "-c", self.PROGRAM), stdin=subprocess.PIPE,
                                                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
            process.stdin.write(b"VolumeUp\n" if direction > 0 else b"VolumeDown\n")
            process.stdin.flush()
            if select.select([process.stdout], [], [], CALL_SECONDS)[0]:
                answer = os.read(process.stdout.fileno(), 100)
                if answer:
                    return answer.strip() == b"0"
        except (OSError, ValueError):
            pass  # it was ended meanwhile
        self.close()
        return False

    def close(self):
        process, self._process = self._process, None
        if process is not None:
            kill(process)
            process.wait()
            for pipe in (process.stdin, process.stdout):
                with contextlib.suppress(OSError):
                    pipe.close()


class AirPlay:
    def __init__(self, sound, level, chosen=lambda percent: None, wake=lambda: None):
        """level(): the level of the box. chosen(percent): the user changed the volume on the Apple device.
        wake(): bring_sound() and bring_device() may have something to do."""
        self._sound, self._level, self._chosen, self._wake = sound, level, chosen, wake
        self._device = Device()
        self._lock = threading.Lock()  # around the device and the level that it follows; taken before the lock of the player
        self._remote = Remote()  # only bring_device() uses it
        self._closed = threading.Event()
        self._reader = None  # the program that tells the events
        self._receiver = None  # its address on the bus: another one is a receiver that has started again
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
        self._wake()
        if not ok:
            raise ApiError(502, f"AirPlay did not stop: {detail}")

    # ---------- one level ----------

    def bring_sound(self):
        """The stream gets the level of the box. Returns the seconds until the next look. The receiver opens its stream when it
        starts, long before a device plays, so nobody hears the level that PipeWire remembers."""
        percent, levels = self._level(), self._sound.levels(STREAM)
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

    def bring_device(self):
        """The Apple device gets the level of the box, step by step. Returns the seconds until the next look."""
        if not self.active:
            self._remote.close()
            with self._lock:
                self._device.gone()
            return 3600
        with self._lock:  # a choice on the device changes both sides under this lock, so it is not taken back here
            direction, look = self._device.step(self._level())
        if direction:
            done = self._remote.send(direction)
            with self._lock:
                self._device.sent(done)
        return look

    def heard(self, properties, receiver=None):
        """The receiver, by its address on the bus, reports these properties."""
        new = bool(properties.get("Client"))
        if begins(properties):
            # the receiver reports only changes: a device with the level that the receiver has already is not reported
            properties = {**properties, **self._ask()}
        with self._lock:
            if receiver != self._receiver:
                self._device.gone()  # it reports a level of its own when it starts
                self._receiver = receiver
            percent = self._device.changed(properties, self._level(), new)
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
                except Exception as err:  # it must go on, whatever the programs answer
                    error = f"{type(err).__name__}: {err}"
            if error != last_error and not self._closed.is_set():
                last_error = error
                print(f"airplay: {error}; trying again", flush=True)
            self._closed.wait(3)

    def close(self):
        self._closed.set()
        if self._reader:
            kill(self._reader)
        self._remote.close()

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
                properties, receiver = changes(line)
                if properties:
                    self.heard(properties, receiver)
        finally:
            kill(reader)
            reader.wait()
            reader.stdout.close()

    def look(self):
        """The state of a receiver that runs already, after a restart of the web interface."""
        receiver, found = self._owner(), self._ask()
        with self._lock:
            self._receiver = receiver
            self._device.found(found)
        self._wake()

    @staticmethod
    def _owner():
        """The address of the receiver on the bus, or None when it does not run."""
        rc, out, _ = run(in_session("busctl", "--user", "--json=short", "call", "org.freedesktop.DBus", "/org/freedesktop/DBus",
                                    "org.freedesktop.DBus", "GetNameOwner", "s", BUS_NAME))
        try:
            return json.loads(out)["data"][0] if rc == 0 else None
        except (ValueError, KeyError, IndexError, TypeError):
            return None

    def _ask(self):
        """The properties now; {} when the receiver does not answer."""
        found = {}
        for interface in (BUS_NAME, REMOTE):
            rc, out, _ = run(in_session("busctl", "--user", "--json=short", "call", BUS_NAME, BUS_PATH, PROPERTIES, "GetAll", "s", interface))
            if rc != 0:
                return {}
            try:
                found.update(values(interface, json.loads(out)["data"][0]))
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                return {}
        return found


def begins(properties):
    """Whether a device connects, or plays again. The receiver does not tell which, and says nothing when a device leaves."""
    return bool(properties.get("Client") or properties.get("Active"))


def values(interface, found):
    """The properties that are used here. Each interface has a "Volume" of its own."""
    names = {BUS_NAME: ("Active", "Volume"), REMOTE: ("Available", "Client")}.get(interface, ())
    return {name: found[name]["data"] for name in names if name in found}


def changes(line):
    """(properties, the address of the receiver) in one line of "busctl monitor"."""
    try:
        message = json.loads(line)
        interface, found = message["payload"]["data"][:2]
        return values(interface, found), message.get("sender")
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}, None
