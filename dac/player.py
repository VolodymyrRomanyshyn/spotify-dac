"""Which source has the DAC, and the one level of all sources.

    when this starts          this happens
    a station                 Spotify pauses, AirPlay is turned off, a queue jump ends
    Spotify (app or phone)    the radio stops for good, AirPlay is turned off
    AirPlay is turned on      the radio stops, Spotify pauses, a queue jump ends
    an Apple device plays     the radio stops

The newest choice wins. Every source tells its changes by itself (sources/, audio.py), so nothing here asks again and again.

Threads: one reads the events of each source and only notes what happened. work() acts on it, one thing after the other. The
requests of the app come in threads of their own.
"""
import threading
import time
import traceback

from .audio import Sound
from .sources import feature_on
from .sources.airplay import AirPlay
from .sources.radio import FAILED, PLAYING, Radio, addresses_of
from .sources.spotify import Spotify
from .system import ApiError
from .volume import Level, StartGuard

PAUSE_SECONDS = 2     # until a source that was told to stop also says so: until then it does not count as started again
ECHO_SECONDS = 2      # until Soloist reports a level that it was told
MAX_APPLY_TRIES = 5   # a level that Soloist refuses is sent again, until Soloist comes back
APPLY_SECONDS = 2     # between two of them


class Player:
    def __init__(self):
        self.level = Level()
        self.guard = StartGuard()
        self.sound = Sound(self._wake)
        self.spotify = Spotify(self._spotify_event, self._spotify_gone)
        self.radio = Radio(self._radio_may_play)
        self.airplay = AirPlay(self.sound)
        self._lock = threading.RLock()   # around a decision, never around waiting
        self._work = threading.Event()
        self._threads, self._closed = [], False
        self._told_to_stop = 0.0         # when Spotify and AirPlay were told to stop, for a newer choice
        self._telling = threading.Lock() # Soloist gets the levels in the order of the changes
        self._sent = []                  # [(level, when)] that Soloist was told and has not reported yet
        self._in_step = False            # Soloist has the level
        self._tries, self._next_try = 0, 0.0

    def start(self):
        self.level.begin()  # before Soloist is followed: until now the file has the level from before the boot
        self.radio.restore()
        self._threads = [threading.Thread(target=job, name=job.__qualname__, daemon=True)
                         for job in (self.spotify.follow, self.radio.follow, self.sound.follow, self.work)]
        for thread in self._threads:
            thread.start()

    def close(self):
        """The end of the web interface. The music goes on."""
        self._closed = True
        for part in (self.spotify, self.radio, self.sound):
            part.close()
        self._wake()
        for thread in self._threads:
            thread.join(2)
        self.level.save()

    # ---------- what the app asks ----------

    def now(self):
        sources = {"spotify": self.spotify, "radio": self.radio, "airplay": self.airplay}
        features = {name: feature_on(name) for name in sources}
        shown = {"features": features, "volume": self.level.percent}
        for name, source in sources.items():
            try:
                shown[name] = source.now() if features[name] else None
            except ApiError:
                shown[name] = None  # it does not answer; the others are shown
        return shown

    def play_station(self, station):
        """Returns (the station that plays now, its address)."""
        addresses = addresses_of(station)
        self.spotify.end_jump()
        with self._lock:
            self._told_to_stop = time.monotonic()
            choice = self.radio.play(station["id"], addresses, self.level.percent)
        # the station needs a moment to start, so the others are silent before it plays
        self.spotify.pause()
        self._stop_airplay()
        result = self.radio.wait(choice)
        if result == FAILED:
            raise ApiError(502, "no address of this station answers; try again later")
        newest = choice if result == PLAYING else self.radio.choice
        return newest.station if newest else None, choice.url

    def stop_radio(self):
        with self._lock:
            return self.radio.stop()

    def turn_airplay(self, on):
        if not on:
            self.airplay.stop()
            return
        with self._lock:
            self._told_to_stop = time.monotonic()
            self.radio.stop()
        self.spotify.pause()
        self.airplay.start()

    def set_volume(self, percent):
        """The app changes the level. Returns whether Spotify has it."""
        with self._lock:
            self.level.set(percent)
            self.radio.set_volume(percent)
        done = self._tell_spotify() if feature_on("spotify") else False
        if feature_on("airplay"):
            self.airplay.set_volume(percent)
        self._wake()
        return done

    # ---------- the rules between the sources ----------

    def _wake(self):
        self._work.set()

    def work(self):
        """Until close()."""
        last_error = None
        while not self._closed:
            try:
                pause = self.step()
                last_error = None
            except Exception as err:  # it must go on, but its errors go to the journal
                pause, message = 2, f"{type(err).__name__}: {err}"
                if message == last_error:
                    print("player: same error again", flush=True)  # the full traceback was logged before
                else:
                    traceback.print_exc()
                    last_error = message
            self._work.wait(pause)
            self._work.clear()

    def step(self):
        """Does what is to be done now. Returns the seconds until the next time, unless something happens before."""
        return min(self._one_source(), self._same_level(), self.level.save_soon())

    def _one_source(self):
        with self._lock:
            waiting = self._told_to_stop + PAUSE_SECONDS - time.monotonic()
            spotify, airplay = self.spotify.playing, self.airplay.playing
            if waiting > 0:
                return waiting if spotify or airplay else 3600
            newer = "Spotify" if spotify else "AirPlay" if airplay else None
            if newer and self.radio.active:
                self.radio.stop()
                print(f"radio stopped: {newer} started playing", flush=True)
        if spotify:
            self._stop_airplay()
        return 3600

    def _stop_airplay(self):
        if self.airplay.active:
            try:
                self.airplay.stop()
            except ApiError as err:
                print(err.message, flush=True)

    def _radio_may_play(self):
        return feature_on("radio") and not self.spotify.playing and not self.airplay.playing

    # ---------- one level ----------

    def _spotify_event(self, event):
        """In the thread that reads Soloist's events: it must not wait for an answer."""
        answer = self.guard.event(event, lambda: self.level.percent)
        if answer is not None:
            print(f"volume: Spotify started with {event.get('volume')}%, back to {answer}%", flush=True)
            self._note_sent(answer)
            self.spotify.tell("set_volume", volume=answer)
        kind = event.get("type")
        if kind == "volume_changed" or kind == "playback_state":
            self._level_of_spotify(self.spotify.volume, changed=kind == "volume_changed")
        self._wake()

    def _spotify_gone(self):
        self.guard.lost()
        with self._lock:
            self._sent.clear()
            self._in_step, self._tries, self._next_try = False, 0, 0.0
        self._wake()

    def _note_sent(self, percent):
        with self._lock:
            before = self._sent[-1][0] if self._sent else self.spotify.volume
            if percent != before:  # otherwise nothing changes, and Soloist reports nothing
                self._sent.append((percent, time.monotonic()))

    def _level_of_spotify(self, percent, changed):
        """Soloist reports its level. changed: just now; otherwise it is a part of its whole state."""
        with self._lock:
            now = time.monotonic()
            self._sent = [(level, at) for level, at in self._sent if now - at < ECHO_SECONDS]
            if percent is None:
                return
            if self.guard.starting():
                self._in_step = False  # the guard answers; _same_level() looks at the result
                return
            told = [level for level, _ in self._sent]
            if changed and percent in told:
                del self._sent[:told.index(percent) + 1]  # what it was told
                self._in_step = percent == self.level.percent or bool(self._sent)
            elif percent == self.level.percent:
                self._in_step = True
            elif changed or self._in_step and not told:
                self._in_step, self._tries = True, 0
                self.level.set(percent)  # the phone changed the level: that one is kept
                self.radio.set_volume(percent)

    def _tell_spotify(self):
        """Soloist gets the level in use. Returns whether it took it."""
        with self._telling:
            percent = self.level.percent
            self._note_sent(percent)
            try:
                self.spotify.ask("set_volume", volume=percent)
                return True
            except ApiError:
                return False

    def _same_level(self):
        """Soloist gets the level when it starts to answer, and again after the first seconds of Spotify when it has another one."""
        percent, now = self.spotify.volume, time.monotonic()
        nothing = 0.5 if self.guard.starting() else 3600
        with self._lock:
            if percent is None or self._in_step or self._tries >= MAX_APPLY_TRIES:
                return nothing
            if percent == self.level.percent:
                self._in_step = True
                return nothing
            if now < self._next_try:
                return self._next_try - now
            self._tries, self._next_try = self._tries + 1, now + APPLY_SECONDS
        if self._tell_spotify():
            with self._lock:
                self._in_step, self._tries = True, 0
        return APPLY_SECONDS


player = Player()
