"""Runs the steps of the setup: shows them, logs them, and stops with a clear text when one does not succeed."""
import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque

from .. import paths

LOG_LIMIT = 1_000_000  # bytes; then the log starts again, and the old one is kept as ".1"
ERROR_LINES = 12


class SetupError(Exception):
    """A step that did not succeed. reason: for the user. hint: what to do about it."""

    def __init__(self, reason, hint=""):
        super().__init__(reason)
        self.reason, self.hint = reason, hint


class Log:
    def __init__(self):
        paths.LOG.parent.mkdir(parents=True, exist_ok=True)
        if paths.LOG.exists() and paths.LOG.stat().st_size > LOG_LIMIT:
            paths.LOG.replace(paths.LOG.with_name(paths.LOG.name + ".1"))
        self.last = deque(maxlen=ERROR_LINES)  # the output of the last command
        self.handle = os.fdopen(os.open(paths.LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640), "a", encoding="utf-8")

    def line(self, text):
        with contextlib.suppress(OSError):  # a full disk must not stop the way back
            self.handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
            self.handle.flush()


class Screen:
    """The list of the steps. In a terminal the line of the step that runs shows what it does, and for how long."""
    NAME = 32

    def __init__(self, out=sys.stdout):
        self.out = out
        self.live = out.isatty()
        self._lock = threading.Lock()
        self._head = self._doing = None
        self._started = 0.0
        if self.live:
            threading.Thread(target=self._tick, daemon=True).start()

    def say(self, text=""):
        with self._lock:
            self._put(text + "\n")

    def _put(self, text):
        with contextlib.suppress(OSError, ValueError):  # the terminal is gone; the work goes on
            self.out.write(text)
            self.out.flush()

    def begin(self, number, count, name):
        with self._lock:
            self._head, self._doing, self._started = f" [{number:2}/{count}] {name:<{self.NAME}} ", "", time.monotonic()
        self._draw()

    def doing(self, text):
        self._doing = text
        self._draw()

    def end(self, result):
        with self._lock:
            self._put(("\r\033[K" if self.live else "") + self._head + result + "\n")
            self._head = None

    def _draw(self):
        with self._lock:
            if self.live and self._head is not None:
                seconds = int(time.monotonic() - self._started)
                text = f"{self._head}{self._doing or ''} ... {seconds // 60}:{seconds % 60:02}"
                width = self._width()
                self._put("\r\033[K" + (text if len(text) < width else text[:width - 9] + text[-8:]))

    def _width(self):
        try:
            return os.get_terminal_size(self.out.fileno()).columns or 80
        except (OSError, ValueError):
            return 80

    def _tick(self):
        while True:
            time.sleep(1)
            self._draw()


class Commands:
    """Starts programs. What they print goes to the log."""

    def __init__(self, log):
        self.log = log

    def run(self, *args, timeout=120, line=None, env=None):
        """(ended well, output). line: a function that gets each line while the program runs."""
        args = [str(arg) for arg in args]
        self.log.line("$ " + " ".join(args))
        self.log.last.clear()
        output = []
        try:
            process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True,
                                       errors="replace", env={**os.environ, "LC_ALL": "C.UTF-8", **(env or {})})
        except OSError as err:
            self._out(f"{args[0]}: {err.strerror}", output)
            return False, output[0]
        with process:
            def end(number=signal.SIGKILL):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, number)  # with the programs that it has started

            timer = threading.Timer(timeout, end)
            timer.start()
            try:
                for text in process.stdout:
                    self._out(text.rstrip("\n"), output)
                    if line:
                        line(text.strip())
                code = process.wait()
            except BaseException:
                end(signal.SIGTERM)
                raise
            finally:
                timer.cancel()
        if code:
            self.log.line(f"-> exit code {code}" + (f", stopped after {timeout} s" if code == -9 else ""))
        return code == 0, "\n".join(output)

    def _out(self, text, output):
        output.append(text)
        self.log.last.append(text)
        self.log.line("  " + text)

    def must(self, reason, *args, hint="", **options):
        """Like run(), for a program that has to succeed."""
        done, output = self.run(*args, **options)
        if not done:
            raise SetupError(reason, hint)
        return output


class Step:
    """One step. needed() only looks, and tells in short texts what there is to do: nothing means the step is fine."""
    id = ""      # for the app, which has its own text for it
    name = ""
    always = False

    def needed(self, box):
        return []

    def do(self, box):
        """Does it. Returns what to show behind the name, or None for "ok"."""


def run_steps(box, steps, on_step):
    """Every step in its order. A SetupError gets the step it came from."""
    for number, step in enumerate(steps, 1):
        box.screen.begin(number, len(steps), step.name)
        box.log.line(f"== {number}/{len(steps)} {step.name}")
        try:
            todo = step.needed(box)
            if not todo and not step.always:
                box.screen.end("ok, nothing to do")
                continue
            for text in todo:
                box.log.line("to do: " + text)
            on_step(step)
            box.screen.end(step.do(box) or "ok")
        except BaseException as err:
            box.screen.end("STOPPED" if isinstance(err, KeyboardInterrupt) else "FAILED")
            err.step = (number, step.name)
            raise
