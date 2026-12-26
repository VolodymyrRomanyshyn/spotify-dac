"""Keeps Soloist and the system packages up to date. This is the program dac-update; it runs as root.

  sudo dac-update                  what is due by now: Soloist after SOLOIST_UPDATE_AFTER_DAYS, the packages after APT_UPGRADE_AFTER_DAYS
  sudo dac-update --force          both, now
  --only soloist|apt               one of them
  --check                          only look whether there is a newer Soloist

At power off nespi-power runs it, at a start of the box spotify-dac-boot-update and spotify-dac-boot-apt, and from the app dac/soloist.py.
soloist.service runs it when there is no Soloist (--if-missing), and after an end of Soloist that may need another build (--expired-hook).

A build of Soloist works for 90 days. Spotify's server tells the mark of its file (the ETag) in one small request: only a file
with another mark is downloaded. A new build is on trial until it has run for a minute. When it does not start, the build before
comes back, and the new one is not installed by itself again.
"""
import argparse
import errno
import fcntl
import hashlib
import http.client
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

from . import files, paths, settings

CDN = "https://soloist-builds.spotifycdn.com/soloist_release_{}.tar.gz"
BUILDS = {"aarch64": "arm64", "armv7l": "arm32", "x86_64": "x86_64"}
EXPIRY_DAYS = 90
DAY = 86400
TRIES, RETRY_SECONDS, ANSWER_SECONDS = 4, 5, 20
LOCK_SECONDS = 900
START_SECONDS = 5     # a build that cannot run stops again right after its start
TRIAL_SECONDS = 60    # one that has run for so long works
TRIAL_FAILURES = 3    # systemd starts it again after 30 seconds
EXPIRED = "10"        # the exit code of a build that is too old

PREVIOUS = paths.SOLOIST.with_name("soloist.prev")
LOG = paths.real("/var/log/spotify-dac-update.log")
LOCK = paths.RUN / "spotify-dac-update.lock"
CHECK = paths.STATE / "soloist.check"            # for the app: "up-to-date", or "newer", its version and its mark
RESULT = paths.STATE / "soloist.update"          # for the app: what the last installation did
SHA = paths.STATE / "soloist.sha256"             # of the archive of the installed build
MARK = paths.STATE / "soloist.mark"              # "<sha256> <mark on the server>" of the installed build
REFUSED = paths.STATE / "soloist.refused"        # the same of the build that did not start here
INSTALLED = paths.STATE / "soloist.installed"    # when
ASKED = paths.STATE / "soloist.last-check"       # when the server was asked, also in vain
TRIAL = paths.STATE / "soloist.trial"            # there while the new build has to show that it runs: what belongs to the one before
APT_DONE = paths.STATE / "apt.last"
BOOT_ID = paths.real("/proc/sys/kernel/random/boot_id")

trigger = "manual"


class Failure(Exception):
    """In the words of the log, and of the app."""

    def __init__(self, text, page):
        super().__init__(text)
        self.page = page


def log(text):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} [dac-update:{trigger}] {text}\n"
    sys.stderr.write(line)
    try:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass  # a full disk: the update may still work


def read(path):
    return (files.read(path) or "").strip()


def read_number(path):
    text = read(path)
    return int(text) if text.isdigit() else 0


def run(*command, **options):
    return subprocess.run([str(part) for part in command], stdin=subprocess.DEVNULL, check=False, **options)


# ---------- the installed build ----------

def version(program=paths.SOLOIST):
    """Its first line, "soloist 2.1.1.8 build 1798027372 (20261223) ...", or "" when it does not run."""
    try:
        done = run(program, "--version", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.decode("utf-8", "replace").strip().partition("\n")[0] if done.returncode == 0 else ""


def age_days(program=paths.SOLOIST):
    """Since it was built. When it does not tell that: since it was installed."""
    built = re.search(r"\bbuild (\d{9,11})\b", version(program))
    since = int(built.group(1)) if built else read_number(INSTALLED) or time.time()
    return int((time.time() - since) // DAY)


# ---------- the server ----------

def address():
    name = BUILDS.get(platform.machine())
    if not name:
        raise Failure(f"Unsupported architecture {platform.machine()}", "There is no Soloist build for this device.")
    return CDN.format(name)


def fetch(target=None, tries=TRIES):
    """The mark of the newest build on the server, or "". With a target its archive is saved there."""
    url = address()
    for left in reversed(range(tries)):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="GET" if target else "HEAD"), timeout=ANSWER_SECONDS) as answer:
                if target:
                    save(answer, target)
                return (answer.headers.get("ETag") or answer.headers.get("Last-Modified") or "").strip()
        except (OSError, http.client.HTTPException) as err:
            if getattr(err, "errno", None) == errno.ENOSPC:
                raise Failure("The disk is full", "The new version could not be saved. Check the free disk space.")
            refused = isinstance(err, urllib.error.HTTPError) and err.code < 500 and err.code not in (408, 429)
            if refused or not left:
                raise Failure(f"Download failed ({url}: {err}); keeping current build", "The download failed. Check the internet connection.")
            time.sleep(RETRY_SECONDS)


def save(answer, target):
    with open(target, "wb") as handle:
        shutil.copyfileobj(answer, handle, 1 << 20)
        size = answer.headers.get("Content-Length")
        if size and handle.tell() != int(size):
            raise OSError("the connection was cut off")


def unpack(archive, target):
    """The program in the archive."""
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                if member.isfile() and Path(member.name).name == "soloist":
                    with tar.extractfile(member) as source, open(target, "wb") as handle:
                        shutil.copyfileobj(source, handle, 1 << 20)
                        handle.flush()
                        os.fsync(handle.fileno())
                    target.chmod(0o755)
                    return
    except (tarfile.TarError, EOFError, zlib.error) as err:
        raise Failure(f"Archive extract failed: {err}", "The downloaded file is damaged.")
    except OSError as err:
        if err.errno:
            raise Failure(f"Could not write {target}: {err}; keeping current build", "The new version could not be saved. Check the free disk space.")
        raise Failure(f"Archive extract failed: {err}", "The downloaded file is damaged.")  # not a gzip file
    raise Failure("No 'soloist' executable in archive", "The downloaded file has no Soloist in it.")


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for part in iter(lambda: handle.read(1 << 20), b""):
            digest.update(part)
    return digest.hexdigest()


# ---------- an update of Soloist ----------

class Update:
    def __init__(self, lock, restart=False):
        """restart: Soloist is restarted, and has to run then. Otherwise somebody else starts it later."""
        self.lock, self.restart = lock, restart
        self.before, self.after = version(), ""
        self.there = os.access(paths.SOLOIST, os.X_OK)

    def record(self, state, stage="", reason=""):
        """For the app: "running" with its stage, "installed", "unchanged" or "failed"."""
        values = {"state": state, "stage": stage, "reason": reason, "from": self.before, "to": self.after, "pid": os.getpid(), "at": int(time.time())}
        files.write(RESULT, "".join(f"{key}={value}\n" for key, value in values.items()))

    def is_installed(self, sha="", mark=""):
        """Whether the build on the server is the installed one, by the sum of its archive or by the mark of the server."""
        ours, _, known = read(MARK).partition(" ")
        return self.there and bool(sha and sha == read(SHA) or mark and mark == known and ours == read(SHA))

    def ask(self):
        """The mark on the server."""
        files.write(ASKED, f"{int(time.time())}\n")
        return fetch()

    def check(self):
        """Tells the app whether there is a newer build, and which one."""
        mark = self.ask()
        if self.is_installed(mark=mark):
            return self.up_to_date()
        offer = (files.read(CHECK) or "").split("\n")
        if mark and offer[0] == "newer" and offer[2:3] == [mark]:
            self.after = offer[1]
        else:
            with tempfile.TemporaryDirectory(prefix="dac-update-") as folder:
                archive, program = Path(folder) / "archive", Path(folder) / "soloist"
                mark = fetch(archive)
                sha = sha256(archive)
                if self.is_installed(sha):
                    files.write(MARK, f"{sha} {mark}\n")
                    return self.up_to_date()
                try:
                    unpack(archive, program)
                    self.after = version(program)
                except Failure as err:
                    log(str(err))  # the update will tell it too
        files.write(CHECK, f"newer\n{self.after}\n{mark}\n")
        log("A newer Soloist build is available" + (f": {self.after}" if self.after else ""))

    def up_to_date(self):
        files.write(CHECK, "up-to-date\n")
        log("Soloist is up to date")

    def install(self, refused_too):
        """refused_too: also the build that did not start here before."""
        self.record("running", "download")
        try:
            self._install(refused_too)
        except Failure as err:
            self.record("failed", reason=err.page)
            raise
        except OSError as err:
            self.record("failed", reason="The new version could not be saved. Check the free disk space.")
            raise Failure(f"{err}; keeping current build", "") from err

    def _install(self, refused_too):
        mark = self.ask()
        if self.is_installed(mark=mark):
            return self.unchanged()
        refused_sha, _, refused_mark = read(REFUSED).partition(" ")
        refused_too = refused_too or not self.there  # better than none
        if not refused_too and mark and mark == refused_mark:
            return self.unchanged("The newest Soloist build did not start here before; waiting for another one")
        with tempfile.TemporaryDirectory(prefix="dac-update-") as folder:
            archive = Path(folder) / "archive"
            mark = fetch(archive)
            sha = sha256(archive)
            if self.is_installed(sha):
                files.write(MARK, f"{sha} {mark}\n")
                return self.unchanged()
            if not refused_too and sha == refused_sha:
                files.write(REFUSED, f"{sha} {mark}\n")
                return self.unchanged("The newest Soloist build did not start here before; waiting for another one")
            self.record("running", "install")
            self.put(archive, sha, mark)
        log(f"Installed: {self.after}")
        if self.restart:
            self.start()
        self.record("installed")

    def unchanged(self, text=""):
        age = age_days()
        log(text or f"No newer build published yet (installed build {age}d old)")
        if not text:
            files.write(CHECK, "up-to-date\n")
        self.after = self.before
        self.record("unchanged")
        if age >= EXPIRY_DAYS - 10:
            log(f"WARNING: build expires in ~{EXPIRY_DAYS - age}d")

    def put(self, archive, sha, mark):
        """The new build in the place of the old one, which is kept."""
        new = paths.SOLOIST.with_name("soloist.new")
        new.parent.mkdir(parents=True, exist_ok=True)
        try:
            unpack(archive, new)
            self.after = version(new)
            if not self.after:
                raise Failure(f"New binary failed '--version' (missing libs? run: ldd {paths.SOLOIST}); keeping current build",
                              "The new version does not run on this device.")
            if self.there:
                self.keep_the_one_before(sha, mark)
            else:
                TRIAL.unlink(missing_ok=True)
            os.replace(new, paths.SOLOIST)
        finally:
            new.unlink(missing_ok=True)
        files.write(SHA, sha + "\n")
        files.write(MARK, f"{sha} {mark}\n")
        files.write(INSTALLED, f"{int(time.time())}\n")
        files.write(CHECK, "up-to-date\n")  # otherwise the app keeps offering this build

    def keep_the_one_before(self, sha, mark):
        """On the disk before the new build is."""
        trial = read_trial()
        if trial is None or (seconds_run(trial) or 0) >= TRIAL_SECONDS or not PREVIOUS.exists():
            trial = {path.name: read(path) for path in (SHA, MARK, INSTALLED)}
            same_file(paths.SOLOIST, PREVIOUS)
        # otherwise the present one has not shown yet that it runs: the one before it stays
        files.write(TRIAL, json.dumps({**trial, "failures": 0, "to": self.after, "new": f"{sha} {mark}",
                                       "boot": read(BOOT_ID), "since": uptime()}))

    def start(self):
        """Restarts Soloist. When the new build does not run, the one before comes back."""
        if not soloist_runs():
            return  # it is turned off, or did not run before either
        log("Restarting soloist.service")
        self.record("running", "restart")
        if self.runs_after_restart():
            return
        log("Soloist is not running after the update")
        self.lock.take()
        back = put_back()
        self.after = version()
        if back and self.runs_after_restart():
            raise Failure(f"Back to {self.after}", "The new version did not start on this device. The version before is back.")
        raise Failure("Soloist does not run", "The version before is back, but Soloist did not start with it either." if back else
                      "The new version was installed, but Soloist did not start.")

    def runs_after_restart(self):
        self.lock.release()  # the start of Soloist may run this program, which waits for the lock
        run("systemctl", "restart", "soloist.service")
        time.sleep(START_SECONDS)
        return soloist_runs()


def soloist_runs():
    return run("systemctl", "is-active", "--quiet", "soloist.service").returncode == 0


def same_file(path, other):
    """other becomes a second name of this file, without writing the 34 MB again."""
    new = other.with_name(other.name + ".new")
    new.unlink(missing_ok=True)
    os.link(path, new)
    os.replace(new, other)
    new.unlink(missing_ok=True)  # still there when both were the same file already


def can_go_back():
    """Not when there is none, or when it is too old to work."""
    return PREVIOUS.exists() and age_days(PREVIOUS) < EXPIRY_DAYS


def put_back(refuse=True):
    """The build before the one on trial comes back. refuse: the new one is not installed by itself again. The lock is held, and
    Soloist is started by the caller. False: nothing has changed. After a power cut it can be done again: the trial goes last."""
    trial = read_trial()
    if trial is None or not can_go_back():
        return False
    if refuse and seconds_run(trial) is not None:  # one that was not started has no fault
        files.write(REFUSED, trial["new"] + "\n")
    for path in (SHA, MARK, INSTALLED):
        if trial.get(path.name):
            files.write(path, trial[path.name] + "\n")
        else:
            path.unlink(missing_ok=True)
    CHECK.unlink(missing_ok=True)
    same_file(PREVIOUS, paths.SOLOIST)
    os.sync()
    TRIAL.unlink()
    log(f"Back to {version()}")
    return True


def read_trial():
    try:
        return json.loads(files.read(TRIAL) or "null")
    except ValueError:
        return None


def soloist_ended():
    """After an end of soloist.service: a build that is too old is replaced now, and a new one that does not run is taken back."""
    if os.environ.get("EXIT_STATUS") == EXPIRED:
        if time.time() - read_number(ASKED) < 3600:  # systemd starts Soloist again every 30 seconds
            log("Soloist build expired, but checked less than 1h ago; waiting")
            return
        log("Soloist exited with code 10 (build expired) -> fetching a new build")
        with Lock() as lock:
            Update(lock).install(refused_too=True)
        return
    with Lock():
        trial = read_trial()
        if trial is None:
            TRIAL.unlink(missing_ok=True)
            return
        seconds = seconds_run(trial)
        if seconds is None:
            return  # the one before has ended, to make room for the new one
        if seconds >= TRIAL_SECONDS:
            TRIAL.unlink()
            return
        if os.environ.get("SERVICE_RESULT", "success") == "success":
            return  # somebody has stopped it
        trial["failures"] += 1
        if trial["failures"] < TRIAL_FAILURES:
            files.write(TRIAL, json.dumps(trial))
            return
        if not can_go_back():
            TRIAL.unlink()
            return
        fetch(tries=1)  # it may be the internet that is missing: then a Failure ends this here
        if put_back():
            update = Update(None)
            update.before, update.after = trial["to"], version()
            update.record("failed", reason="The new version did not start on this device. The version before is back.")


def end_trial():
    """For the helper, once a minute: the build runs long enough. Its end may never be seen, because somebody pulls the plug."""
    if TRIAL.exists():
        attempt(with_lock, lambda lock: TRIAL.unlink(missing_ok=True) if (seconds_run(read_trial()) or 0) >= TRIAL_SECONDS else None)


def uptime():
    """On the clock of systemd's timestamps."""
    return time.clock_gettime(time.CLOCK_MONOTONIC)


def seconds_run(trial):
    """How long the build on trial runs, or has run until it ended. None: it has not been started yet."""
    done = run("systemctl", "show", "-p", "ExecMainStartTimestampMonotonic", "-p", "ExecMainExitTimestampMonotonic", "soloist.service",
               stdout=subprocess.PIPE)
    start, end = (int((re.search(rb"%sTimestampMonotonic=(\d+)" % part, done.stdout) or [0, 0])[1]) for part in (b"Start", b"Exit"))
    if not trial or not start or trial["boot"] == read(BOOT_ID) and start <= trial["since"] * 1e6:
        return None
    return ((end if end > start else uptime() * 1e6) - start) / 1e6


def update_soloist(lock, force):
    if not force and os.access(paths.SOLOIST, os.X_OK):
        age, limit = age_days(), int(settings.current()["SOLOIST_UPDATE_AFTER_DAYS"])
        if age < limit:
            log(f"Soloist build is {age}d old (update after {limit}d) -> skip")
            return
        log(f"Soloist build is {age}d old -> checking for a newer build")
    # at a start of the box Soloist starts after this, at power off it ends, and the installer restarts it by itself
    Update(lock, restart=trigger == "manual").install(refused_too=force)


# ---------- the system packages ----------

def update_packages(force):
    values = settings.current()
    if values["APT_UPGRADE"] != "yes":
        log("APT upgrade disabled")
        return
    days, every = int((time.time() - read_number(APT_DONE)) // DAY), int(values["APT_UPGRADE_AFTER_DAYS"])
    if not force and days < every:
        log(f"Last APT upgrade {days}d ago (every {every}d) -> skip")
        return
    log("APT upgrade starting")
    options = {"env": {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}}
    wait = ("-o", "DPkg::Lock::Timeout=600")
    run("dpkg", "--configure", "-a", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)  # after one that was cut off
    for command in (("update",), ("-y", "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold", "full-upgrade")):
        if run("apt-get", "-q", *wait, *command, **options).returncode:
            raise Failure("APT upgrade failed", "")
    files.write(APT_DONE, f"{int(time.time())}\n")
    log("APT upgrade finished")


# ---------- the program ----------

class Lock:
    """One update at a time; dac-backup takes it too."""

    def __init__(self):
        self.handle = None

    def take(self):
        self.handle = self.handle or files.open_lock(LOCK)
        end = time.monotonic() + LOCK_SECONDS
        while True:
            try:
                fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise Failure("Another update is running; giving up", "Another update is running.") from None
                time.sleep(1)

    def release(self):
        if self.handle:
            self.handle.close()
        self.handle = None

    def __enter__(self):
        self.take()
        return self

    def __exit__(self, *error):
        self.release()


def attempt(work, *values):
    """0, or 1 when it did not work."""
    try:
        work(*values)
    except (Failure, OSError) as err:
        log(str(err))
        return 1
    return 0


def main():
    global trigger
    parser = argparse.ArgumentParser(prog="dac-update", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--trigger", default="manual", metavar="NAME", help="who starts it: poweroff, boot, install or manual")
    parser.add_argument("--only", choices=("soloist", "apt", "all"), default="all")
    for name in ("--force", "--check", "--if-missing", "--expired-hook"):
        parser.add_argument(name, action="store_true")
    args = parser.parse_args()
    if str(paths.ROOT) == "/" and os.geteuid() != 0:
        sys.exit("Run it with sudo: sudo dac-update")
    trigger = args.trigger
    # in soloist.service systemd gives it the home folder of the user "soloist"
    os.environ["HOME"] = "/root"
    signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(1))  # so that the temporary folder goes
    if args.expired_hook:
        attempt(soloist_ended)
        return  # a network hiccup is no reason for systemd to call the service failed
    if args.if_missing:
        if not os.access(paths.SOLOIST, os.X_OK):
            log("Soloist binary missing -> downloading")
            attempt(with_lock, lambda lock: os.access(paths.SOLOIST, os.X_OK) or Update(lock).install(refused_too=True))
        return
    failed = 0
    if args.check:
        failed = attempt(with_lock, lambda lock: Update(lock).check())
    elif args.only != "apt":
        failed = attempt(with_lock, update_soloist, args.force)
    if args.only != "soloist" and not args.check:
        failed |= attempt(with_lock, lambda lock: update_packages(args.force))
    sys.exit(failed)


def with_lock(work, *values):
    with Lock() as lock:
        work(lock, *values)
