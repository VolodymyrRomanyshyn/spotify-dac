"""Which source has the DAC, and the one level of all sources.

    when this starts          this happens
    a station                 Spotify pauses, AirPlay is turned off, a queue jump ends
    Spotify (app or phone)    the radio stops for good, AirPlay is turned off
    AirPlay is turned on      the radio stops, Spotify pauses, a queue jump ends
    an Apple device plays     the radio stops

The newest choice wins. Every source tells its changes by itself (sources/, audio.py), so nothing here asks again and again.

Threads: one reads the events of each source and only notes what happened. Four act on it, see work(): one stops sources, the
others bring the level to Soloist, to the sound of AirPlay and to an Apple device. Soloist and the device may let them wait. The requests of the app come in threads of their own.
"""
import contextlib
import threading
import time
import traceback

from .audio import Sound
from .sources import feature_on
from .sources.airplay import AirPlay
from .sources.radio import FAILED, PLAYING, Radio, addresses_of
from .sources.spotify import ANSWER_SECONDS, Spotify
from .system import ApiError
from .volume import Level, StartGuard

PAUSE_SECONDS = 2     # until a source that was stopped also says so: until then it does not count as started again
ECHO_SECONDS = 2      # until Soloist reports a level that it has taken
MAX_APPLY_TRIES = 5   # a level that Soloist refuses is sent again, until Soloist comes back
APPLY_SECONDS = 2     # between two of them


class Player:
    def __init__(self):
        self.changed = lambda: None  # called after each change that the app shows, also when it may be none: it must not wait
        self.level = Level()
        self.guard = StartGuard()
        self.sound = Sound(self._wake)
        self.spotify = Spotify(self._spotify_event, self._spotify_gone)
        self.radio = Radio(self._radio_may_play, changed=lambda: self.changed())
        self.airplay = AirPlay(self.sound, lambda: self.level.percent, self._level_of_airplay, self._wake)
        self._lock = threading.RLock()   # around a decision, never around waiting
        self._bells = [threading.Event() for _ in range(4)]  # one for each work()
        self._threads, self._closed = [], False
        self._switching = 0              # requests that are just stopping other sources, for a newer choice
        self._choices = 0                # their number: the newest choice wins
        self._switched = 0.0             # when the last one of them was done
        self._telling = threading.Lock() # Soloist gets the levels in the order of the changes
        self._sent = []                  # [[level, until]]: what Soloist was told and has not reported yet
        self._reported = None            # the last level that Soloist has reported
        self._in_step = False            # nothing is to be sent: Soloist has the level, or has taken it
        self._tries, self._next_try = 0, 0.0

    def start(self):
        self.level.begin()  # before Soloist is followed: until now the file has the level from before the boot
        self.radio.restore(self.level.percent)
        jobs = [(job, ()) for job in (self.spotify.follow, self.radio.follow, self.airplay.follow, self.sound.follow)]
        jobs += [(self.work, (step, bell)) for step, bell in zip((self.one_source, self.one_level, *self._airplay_steps()), self._bells)]
        self._threads = [threading.Thread(target=job, args=args, daemon=True) for job, args in jobs]
        for thread in self._threads:
            thread.start()

    def close(self):
        """The end of the web interface. The music goes on."""
        self._closed = True
        for part in (self.spotify, self.radio, self.airplay, self.sound):
            part.close()
        self._wake()
        end = time.monotonic() + 2
        for thread in self._threads:
            thread.join(max(0, end - time.monotonic()))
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
        with self._switch() as newest:
            with self._lock:
                choice = self.radio.play(station["id"], addresses, self.level.percent)
            # the station needs a moment to start, so the others are silent before it plays
            if newest():
                self._stop_airplay()
                self.spotify.pause()
        result = self.radio.wait(choice)
        if result == FAILED:
            raise ApiError(502, "no address of this station answers; try again later")
        newest = choice if result == PLAYING else self.radio.choice
        return newest.station if newest else None, choice.url

    def stop_radio(self):
        return self.radio.stop()

    def quiet(self):
        """Stops what plays, for the melody of the setup page."""
        with self._switch():
            self.radio.stop()
            self._stop_airplay()
            self.spotify.pause()

    def turn_airplay(self, on):
        if not on:
            self.airplay.stop()
            return
        with self._switch() as newest:
            self.radio.stop()
            self.spotify.pause()
            if newest():
                self.airplay.start()

    @contextlib.contextmanager
    def _switch(self):
        """While other sources are stopped for a newer choice, what they still play does not stop that one.
        Gives a function that says whether that choice is still the newest one."""
        with self._lock:
            self._switching += 1
            self._choices += 1
            number = self._choices
        try:
            yield lambda: self._choices == number
        finally:
            with self._lock:
                self._switching -= 1
                self._switched = time.monotonic()
            self._wake()

    def set_volume(self, percent):
        """The app changes the level. Returns whether Spotify has it."""
        with self._lock:
            self.level.set(percent)
            self.radio.set_volume(percent)
            self._in_step, self._tries = False, 0
        for bell in self._bells[2:]:
            bell.set()  # AirPlay need not wait for Soloist
        done = self._tell_spotify() if feature_on("spotify") else False
        self._wake()
        return done

    # ---------- acting on what happened ----------

    def _wake(self):
        for bell in self._bells:
            bell.set()
        self.changed()

    def work(self, step, bell):
        """Until close(). step() does what is to be done, and returns the seconds until its next time, unless the bell rings before."""
        last_error = None
        while not self._closed:
            try:
                pause = step()
                last_error = None
            except Exception as err:  # it must go on, but its errors go to the journal
                pause, message = 2, f"{type(err).__name__}: {err}"
                if message == last_error:
                    print("player: same error again", flush=True)  # the full traceback was logged before
                else:
                    traceback.print_exc()
                    last_error = message
            bell.wait(pause)
            bell.clear()

    def one_source(self):
        """The rules between the sources."""
        with self._lock:
            if self._switching:
                return 3600
            waiting = self._switched + PAUSE_SECONDS - time.monotonic()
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
        starts = self.guard.starts
        answer = self.guard.event(event, lambda: self.level.percent)
        if self.guard.starts != starts:
            with self._lock:  # Spotify starts here: one_level() looks at the level, also when Soloist does not report another one
                self._in_step, self._tries, self._next_try = False, 0, 0.0
        self._level_of_spotify(self.spotify.volume)
        if answer is not None:
            print(f"volume: Spotify started with {event.get('volume')}%, back to {answer}%", flush=True)
            self._note_sent(answer)[1] = time.monotonic() + ANSWER_SECONDS + ECHO_SECONDS
            self.spotify.tell("set_volume", volume=answer)
        self._wake()

    def _spotify_gone(self):
        self.guard.lost()
        with self._lock:
            self._sent.clear()
            self._reported = None
            self._in_step, self._tries, self._next_try = False, 0, 0.0
        self._wake()

    def _note_sent(self, percent):
        """Soloist is told this level. Returns the note: [level, until when its report is awaited]."""
        with self._lock:
            self._sent = [note for note in self._sent if time.monotonic() < note[1]]
            last = self._sent[-1] if self._sent else [self._reported, 0]
            if percent != last[0]:  # otherwise nothing changes, and Soloist reports nothing
                last = [percent, 0]
                self._sent.append(last)
            last[1] = float("inf")
            return last

    def _level_of_spotify(self, percent):
        """What Soloist reports. Only a level that differs from its last one says something: with every other event it repeats what it
        has, which may be the level from before the last command."""
        with self._lock:
            if percent is None:  # nobody is signed in
                self._reported, self._in_step = None, False
            if percent == self._reported:
                return
            first, self._reported = self._reported is None, percent
            self._sent = [note for note in self._sent if time.monotonic() < note[1]]
            told = [level for level, _ in self._sent]
            if percent in told:
                del self._sent[:told.index(percent) + 1]
            if first or self.guard.starting():
                self._in_step = False  # the guard answers at once, and one_level() looks at the result
            elif percent in told:
                self._in_step = percent == self.level.percent
            else:  # the phone changed it: that level is kept
                self._in_step, self._tries = True, 0
                self.level.set(percent)
                self.radio.set_volume(percent)

    def _tell_spotify(self):
        """Soloist gets the level in use. Returns whether it took it."""
        with self._telling:
            with self._lock:
                percent = self.level.percent
                note = self._note_sent(percent)
            try:
                self.spotify.ask("set_volume", volume=percent)
                done = True
            except ApiError:
                done = False
            with self._lock:
                note[1] = time.monotonic() + ECHO_SECONDS
                if done and percent == self.level.percent:
                    self._in_step, self._tries = True, 0
            return done

    def one_level(self):
        """Soloist gets the level when it starts to answer, and again when it did not take it. A new level is saved."""
        now, pause = time.monotonic(), min(0.5 if self.guard.starting() else 3600, self.level.save_soon())
        with self._lock:
            percent = self.spotify.volume
            if percent is None or self._in_step or self._tries >= MAX_APPLY_TRIES:
                return pause
            if percent == self.level.percent:
                self._in_step = True
                return pause
            if now < self._next_try:
                return min(pause, self._next_try - now)
            self._tries, self._next_try = self._tries + 1, now + APPLY_SECONDS
        self._tell_spotify()
        return min(pause, APPLY_SECONDS)

    def _level_of_airplay(self, percent):
        """The user changed the volume on the Apple device: that level is kept."""
        with self._lock:
            self.level.set(percent)
            self.radio.set_volume(percent)
            self._in_step, self._tries = False, 0

    def _airplay_steps(self):
        """The sound of AirPlay and the Apple device get the level, each in its own time."""
        return [lambda bring=bring: bring() if feature_on("airplay") else 3600 for bring in (self.airplay.bring_sound, self.airplay.bring_device)]


player = Player()
