"""The sound cards: which ones are in the box, which one the setup page offers, and a short melody to hear whether it works."""
import array
import math
import re
import subprocess
import threading

from . import audio, paths, settings
from .system import ApiError, in_english, in_session

USB = "usb"
# the cards on the GPIO pins that a box can use: (overlay of the Raspberry Pi, name for people)
HATS = [("iqaudio-dacplus", "IQaudIO DAC+ / Raspberry Pi DAC+"),
        ("hifiberry-dacplus", "HiFiBerry DAC+ / DAC2 Pro, PiFi DAC+"),
        ("hifiberry-dac", "HiFiBerry DAC / MiniAmp"),
        ("hifiberry-digi", "HiFiBerry Digi+ / PiFi Digi+")]
# what such a card says about itself -> its overlay. Only those that are sure: for every other one the user chooses
KNOWN = [(r"iqaudio", r"pi-dac(\+| ?pro| ?zero)", "iqaudio-dacplus"),
         (r"raspberry pi", r"(raspberry pi )?dac(\+| ?pro)", "iqaudio-dacplus"),
         (r"hifiberry", r"(hifiberry )?dac(\+|\+ pro|2 pro)", "hifiberry-dacplus"),
         (r"hifiberry", r"(hifiberry )?digi\+", "hifiberry-digi")]


# ---------- what is there ----------

def hat():
    """What a sound card on the pins says about itself: (product, maker). Not every one has the chip for that."""
    def read(name):
        try:
            return paths.real(f"/proc/device-tree/hat/{name}").read_text(encoding="utf-8", errors="replace").strip("\0 \n") or None
        except OSError:
            return None
    return read("product"), read("vendor")


def cards():
    """[{index, name, driver, title: the name for people}] of all sound cards, with those of the Pi itself."""
    found = []
    try:
        lines = paths.real("/proc/asound/cards").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return found
    for line in lines:
        match = re.match(r"^\s*(\d+) \[(.*?)\s*\]: (\S+)", line)
        if match:
            found.append({"index": int(match.group(1)), "name": match.group(2), "driver": match.group(3), "title": match.group(2)})
        elif found and line.strip():  # the second line of a card: "Topping E30 at usb-0000:01:00.0-1.3, high speed"
            found[-1]["title"] = line.strip().partition(" at usb-")[0]
    return found


def overlay_of(product, maker):
    """The overlay for a card on the pins that says this about itself, or None when that is not sure."""
    name, maker = " ".join((product or "").lower().split()), (maker or "").lower()
    return next((overlay for by, pattern, overlay in KNOWN if by in maker and re.fullmatch(pattern, name)), None)


def found():
    """The cards that the setup page can offer: [{id: "usb" or the overlay, title}]. One on the pins is the first: nobody puts it there
    for nothing. A USB microphone is a sound card too, so only what can play counts."""
    product, maker = hat()
    overlay = overlay_of(product, maker)
    result = [{"id": overlay, "title": product if re.match(r"(?i)hifiberry|raspberry", product) else f"{maker.split()[0]} {product}"}] if overlay else []
    for card in cards():
        folder = paths.real(f"/proc/asound/card{card['index']}")
        if (folder / "usbid").exists() and any(folder.glob("pcm*p")):
            result.append({"id": USB, "title": card["title"]})
            break  # one is used
    return result


def of(values):
    """The id of the card that these settings are for."""
    return USB if values["AUDIO_OUTPUT"] == "usb" else values["AUDIO_HAT_OVERLAY"]


# ---------- the melody ----------

RATE = 44100
NOTES = [(523.25, 0.0), (659.26, 0.22), (783.99, 0.44), (1046.5, 0.66), (783.99, 0.98), (1046.5, 1.2)]  # Hz, start in seconds
SECONDS = 2.6
QUIETEST, LOUDEST = 15, 40  # percent: it must be heard, and nobody must jump. The amplifier may be turned up
_plays = threading.Lock()


def melody():
    """Soft bells, as raw samples: 16 bits, two channels."""
    wave = [0.0] * int(RATE * SECONDS)
    for tone, start in NOTES:
        first, step = int(start * RATE), 2 * math.pi * tone / RATE
        for place in range(first, len(wave)):
            after = place - first
            wave[place] += math.exp(-3.5 * after / RATE) * min(1.0, after / 200) * (math.sin(step * after) + 0.25 * math.sin(2 * step * after))
    top, end = max(map(abs, wave)), len(wave)
    samples = array.array("h")
    for place, value in enumerate(wave):
        sample = int(value / top * 26000 * min(1.0, (end - place) / 4000))  # ends without a click
        samples.extend((sample, sample))
    return samples.tobytes()


def play(percent):
    """Plays the melody until its end, near this level. ApiError when there is no card, or it cannot play."""
    if not _plays.acquire(blocking=False):
        raise ApiError(429, "The melody plays already.")
    try:
        sink = audio.sink()
        if sink is None:
            raise ApiError(409, "The box does not see the sound card. Is it connected and switched on?")
        level = min(LOUDEST, max(QUIETEST, percent))
        command = in_session("pacat", "--playback", f"--device={sink}", "--format=s16le", f"--rate={RATE}", "--channels=2",
                             f"--volume={65536 * level // 100}", "--client-name=dac-melody", "--stream-name=dac-melody")
        try:
            done = subprocess.run(command, input=melody(), capture_output=True, timeout=20, check=False, env=in_english())
        except (OSError, subprocess.TimeoutExpired) as err:
            print(f"melody: {type(err).__name__}", flush=True)
            raise ApiError(502, "The melody could not be played. Look at the sound card, then try again.")
        if done.returncode != 0:
            print(f"melody: {done.stderr.decode('utf-8', 'replace').strip()}", flush=True)
            raise ApiError(502, "The melody could not be played. Look at the sound card, then try again.")
    finally:
        _plays.release()


def seen():
    """Whether the sound system has the card of the settings."""
    try:
        return audio.sink() is not None
    except ApiError:
        return False


def current():
    return of(settings.current())
