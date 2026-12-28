"""PipeWire: the DAC as the output at 100%, and which streams play. PipeWire tells every change by itself."""
import re
import select
import subprocess
import threading
import time

from . import settings
from .system import ApiError, in_session, kill, run

SETTLE_SECONDS = 0.2  # several changes come together
MOST_SECONDS = 1      # they are not collected for longer
LEVEL = re.compile(r"^\s*volume:.*?(\d+)%", re.MULTILINE)  # in a description in small letters
EVENT = re.compile(r"Event '(\w+)' on ([\w-]+) #")


def streams(text):
    """[(number, whether it plays, its whole description)] from "pactl list sink-inputs"."""
    found = []
    for block in text.split("Sink Input #")[1:]:
        number = block.split("\n", 1)[0].strip()
        if number.isdigit():
            found.append((number, "Corked: no" in block, block.lower()))
    return found


def sink():
    """The name that PipeWire has for the DAC of the settings, or None when it is not there."""
    rc, out, _ = run(in_session("pactl", "list", "short", "sinks"))
    pattern = settings.current()["DAC_SINK_PATTERN"]
    names = [line.split("\t")[1] for line in out.splitlines() if "\t" in line] if rc == 0 else []
    return next((name for name in names if name.startswith(pattern)), None)


class Sound:
    def __init__(self, changed=lambda: None):
        """changed(): when a stream has started or stopped to play, or has another level."""
        self._changed = changed
        self._closed = threading.Event()
        self._reader = None  # the program that tells the events
        self._streams = None  # see streams(); None: not known

    def plays(self, name=""):
        """Whether a stream plays whose description has this name; without a name: any stream. None when PipeWire does not answer."""
        found = self._streams
        return None if found is None else any(plays and name in description for _, plays, description in found)

    def levels(self, name):
        """{number: percent} of the streams whose description has this name."""
        found = {number: LEVEL.search(description) for number, _, description in self._streams or () if name in description}
        return {number: int(level[1]) for number, level in found.items() if level}

    def set_volume(self, name, percent):
        rc, out, _ = run(in_session("pactl", "list", "sink-inputs"))
        for number, _, description in streams(out) if rc == 0 else []:
            if name in description:
                run(in_session("pactl", "set-sink-input-volume", number, f"{int(percent)}%"))

    def look(self):
        rc, out, _ = run(in_session("pactl", "list", "sink-inputs"))
        found = streams(out) if rc == 0 else None
        changed, self._streams = found != self._streams, found
        if changed:
            self._changed()

    def set_up_dac(self):
        """PipeWire starts a card at 40%. The level is for the sources to set, so the card itself stays at 100%."""
        name = sink()
        if name:
            run(in_session("pactl", "set-default-sink", name))
            run(in_session("pactl", "set-sink-volume", name, "100%"))
            print(f"sound: {name} is the output, at 100%", flush=True)

    def follow(self):
        """Until close(). Each error is printed once."""
        last_error = None
        while not self._closed.is_set():
            try:
                self.read_events()
                error = "PipeWire is gone"
            except (ApiError, OSError) as err:
                error = str(err)
            if error != last_error and not self._closed.is_set():
                last_error = error
                print(f"sound: {error}; trying again", flush=True)
            self._closed.wait(3)

    def close(self):
        self._closed.set()
        if self._reader:
            kill(self._reader)

    def read_events(self):
        """Until PipeWire ends."""
        self._reader = reader = subprocess.Popen(in_session("env", "LC_ALL=C", "pactl", "subscribe"), stdin=subprocess.DEVNULL,
                                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            time.sleep(SETTLE_SECONDS)  # it listens from now on: nothing is lost between the first look and the first event
            self.set_up_dac()
            self.look()
            while True:
                data = reader.stdout.read1(65536)
                if not data:
                    return
                end = time.monotonic() + MOST_SECONDS
                while time.monotonic() < end and select.select([reader.stdout], [], [], SETTLE_SECONDS)[0]:
                    more = reader.stdout.read1(65536)
                    if not more:
                        break
                    data += more
                events = set(EVENT.findall(data.decode("utf-8", "replace")))
                if ("new", "sink") in events:  # also a USB DAC that is switched on late
                    self.set_up_dac()
                if any(kind == "sink-input" for _, kind in events):
                    self.look()
        finally:
            self._streams = None
            kill(reader)
            reader.wait()
            reader.stdout.close()
