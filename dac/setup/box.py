"""One run of the setup: installing, updating, going back, or finishing a switch after a power cut."""
import os
import shutil
import signal
import socket
import sys
import time
import traceback

from .. import paths, settings
from . import files, record, services, source, versions
from .engine import Commands, Log, Screen, SetupError, Step, run_steps
from .steps import STEPS, BootConfig, Check, Packages, Soloist

TITLE = "Spotify DAC installer"


class Box:
    """What the steps know about this box and this run."""

    def __init__(self, origin=None, given=None, screen=None):
        """origin: the folder of the version to install. given: new settings and passwords; the others stay."""
        self.screen = screen or Screen()
        self.log = Log()
        self.commands = Commands(self.log)
        self.hostname = socket.gethostname()
        self.origin = origin
        self.version = source.identify(origin) if origin else None
        self.was_installed = files.is_installed()
        self.stored = files.read(paths.CONFIG) or ""
        self.old_key = settings.parse(files.read(paths.API_KEY) or "").get("SOLOIST_API_KEY", "")
        self.set_answers(given or {})
        self._uid = None
        self.active_before = set()
        # what the steps have done
        self.backup = self.new_soloist = self.old_boot = self.plan = None
        self.new_packages = self.new_session = self.new_version = self.reboot = self.switching = False
        self.changed_settings = set()
        self.changed, self.warnings = [], []

    def set_answers(self, given):
        self.answers = {key: value for key, value in given.items() if key in settings.ANSWERS}
        if self.answers.get("SOLOIST_API_KEY"):
            self.answers["SOLOIST_API_KEY"] = "".join(self.answers["SOLOIST_API_KEY"].split())
        self.values = settings.complete({**settings.parse(self.stored), **given}, self.hostname)
        if self.origin and (self.origin / ".git").exists():
            self.values["SOURCE_DIR"] = str(self.origin)

    def check_settings(self):
        """Raises SettingError before anything is done."""
        settings.check(self.values)
        password = self.answers.get("HOTSPOT_PASSWORD", "")
        if password or self.values["HOTSPOT_ENABLED"] == "yes" and not paths.HOTSPOT.exists():
            settings.check_hotspot_password(password)
        if settings.UNSAFE.search(self.answers.get("SOLOIST_API_KEY", "")):
            raise settings.SettingError("The API key has a character that cannot be right")
        use = self.answers.get("WEB_USE_PASSWORD", "yes")
        if use not in ("yes", "no"):
            raise settings.SettingError("WEB_USE_PASSWORD must be yes or no")
        if use == "yes" and not self.answers.get("WEB_PASSWORD") and not paths.PASSWORD.exists():
            raise settings.SettingError("The app needs a password: set WEB_PASSWORD, or WEB_USE_PASSWORD to no")

    def config_text(self):
        return settings.merge(self.stored, self.values)

    def settings_now(self):
        """The settings on the disk."""
        return settings.complete(settings.parse(files.read(paths.CONFIG) or ""), self.hostname)

    def uid(self):
        """The number of the user that plays the music, or None."""
        if self._uid is None:
            done, output = self.commands.run("id", "-u", paths.SOLOIST_USER)
            self._uid = int(output) if done and output.isdigit() else None
        return self._uid

    def warn(self, text):
        self.log.line("warning: " + text)
        if text not in self.warnings:
            self.warnings.append(text)

    @staticmethod
    def seconds(number):
        return number * float(os.environ.get("SPOTIFY_DAC_SECONDS", "1"))  # shorter in the tests

    def needs_internet(self):
        return bool(Packages().needed(self) or Soloist().needed(self))

    def to_do(self, without=()):
        """[(step, what it will do)] for the steps that are not fine."""
        found = [(step, step.needed(self)) for step in (kind() for kind in STEPS if kind not in without)]
        return [(step, todo) for step, todo in found if todo]

    def changes_something(self, without=None):
        return bool(self.to_do(without=(type(without),)))

    def note_active(self):
        self.active_before = set(services.working(self))

    def must_work(self):
        """The services whose failure means that this version is no good. One that did not run before is only told."""
        running = [name for name in services.wanted(self.settings_now())[1] if not (name == "soloist" and self.reboot)]
        if not self.was_installed:
            return running
        for name in running:
            if name not in self.active_before and name != "spotify-dac-web" and services.not_working(self, [name]):
                self.warn(f"{name} does not run, and it did not run before. See: sudo journalctl -b -u {name}")
        return [name for name in running if name in self.active_before or name == "spotify-dac-web"]

    def start_switch(self):
        """From here on a closed terminal or Ctrl-C would leave the box half switched."""
        self.switching = True
        signal.signal(signal.SIGINT, signal.SIG_IGN)


# ---------- the record for the app ----------

class Run:
    """Writes the record of this run."""

    def __init__(self, box, old, new, stage):
        self.data = {"state": "running", "stage": stage, "reason": None, "from": old, "to": new, "at": int(time.time())}
        self.box = box
        before = record.read()
        if record.needs_restart(before):
            self.data["restart_box"] = before["restart_box"]  # still needed, whatever this run changes
        record.write(self.data)

    def write(self, **changes):
        self.data.update(changes, at=int(time.time()))
        if self.box.reboot:
            self.data["restart_box"] = record.boot_id()
        try:
            record.write(self.data)
        except OSError as err:
            self.box.log.line(f"the record was not written: {err}")

    def step(self, step):
        self.write(stage=step.id)


def reason_of(err):
    if isinstance(err, SetupError):
        return err.reason
    if isinstance(err, KeyboardInterrupt):
        return "It was stopped."
    if isinstance(err, OSError) and err.errno == 28:
        return "The disk is full."
    return f"Unexpected error: {type(err).__name__}: {err}"


# ---------- installing and updating ----------

def install(box):
    """All steps. True when the box runs the version, with the settings that were asked for."""
    old = source.installed()
    box.note_active()
    run = Run(box, old.commit if old else None, box.version.commit, STEPS[0].id)
    boot = paths.boot_config()
    box.old_boot = files.read(boot) if boot else None
    box.screen.say(f"{TITLE:<58}log: {paths.LOG}")
    box.log.line(f"==== {box.version.id} {box.version.subject}")
    try:
        run_steps(box, [kind() for kind in STEPS], run.step)
    except (Exception, KeyboardInterrupt) as err:
        failed(box, run, err)
        return False
    if box.switching:
        versions.switch_done()
    versions.clean_up()
    run.write(state="installed", stage=None)
    box.log.line("==== done")
    return True


def failed(box, run, err):
    number, name = getattr(err, "step", (0, "Start"))
    last = list(box.log.last)
    reason = reason_of(err)
    if not isinstance(err, (SetupError, KeyboardInterrupt)):
        box.log.line("".join(traceback.format_exception(type(err), err, err.__traceback__)))
    box.log.line(f"FAILED in step {number} ({name}): {reason}")
    say = box.screen.say
    say(f"\nStep {number} ({name}) did not succeed: {reason}")
    if last and not isinstance(err, KeyboardInterrupt):
        say("\nThe last lines of the log:\n" + "\n".join("   " + line for line in last))
    if getattr(err, "hint", ""):
        say("\nWhat to do: " + err.hint)
    if not box.switching:
        for left in paths.VERSIONS.glob(".new-*"):
            shutil.rmtree(left, ignore_errors=True)
        run.write(state="failed", reason=reason)
        say("\nThe box still runs the version it had." if box.was_installed else "\nThe box is not installed yet. The next try goes on from here.")
        return
    if box.was_installed:
        run.write(stage="back")
        say("\nGoing back to the version before ...")
    try:
        back = go_back(box, versions.read_plan())
    except Exception as second:
        box.log.line(f"going back failed too: {second!r}")
        run.write(state="failed", reason=f"{reason} Going back did not succeed either: {reason_of(second)}")
        say(f"Going back did not succeed: {reason_of(second)}\nTry: sudo dac rollback")
    else:
        run.write(state="failed", reason=f"{reason} The box runs the version before again." if back else reason)
        say("The box runs the version before again." if back else "There is no version before this one to go back to.")
    versions.switch_done()


def go_back(box, plan):
    """After a switch to a version that does not work. False when there is nothing to go back to."""
    bad = plan["to"]
    if box.old_boot and files.read(paths.boot_config()) != box.old_boot:
        BootConfig.write(box.old_boot)
        box.reboot = False
    if plan["from"] and plan["from"] != bad:
        restart = restarts_for(plan["from"], box.changed_settings)
        kept = paths.SOLOIST.with_name("soloist.prev")
        if box.new_soloist == "again" and kept.exists():
            files.write(paths.SOLOIST, kept.read_bytes(), 0o755)
            restart.add("soloist")
        # whatever did not start with the new version gets a new try
        restart |= set(services.USES) - set(services.working(box))
        versions.switch(box, versions.prepare_switch(plan["from"], restart, previous=plan["before"]))
        if not plan["before"]:
            paths.PREVIOUS.unlink(missing_ok=True)
        services.check(box, box.must_work())
        shutil.rmtree(versions.folder(bad), ignore_errors=True)
        return True
    saved = files.read(paths.PREVIOUS_BACKUP)
    if not plan["from"] and saved:
        restore_backup(box, saved.strip())
        return True
    return False


def restarts_for(target, changed_settings=frozenset()):
    now = versions.linked(paths.CURRENT)
    return services.to_restart(versions.folder(now) if now else None, versions.folder(target),
                               versions.changed_files(versions.saved_system_files(target)), changed_settings)


def restore_backup(box, name):
    """Back to the state before the box had versions: settings, programs and services from the backup."""
    program = versions.folder(versions.linked(paths.CURRENT)) / "bin/dac-backup"
    box.commands.must("The backup could not be put back.", sys.executable, "-B", program, "--restore", name, "--yes",
                      timeout=1800, env={"SPOTIFY_DAC_SETUP": "1"}, hint=f"Try: sudo dac-backup --restore {name}")


# ---------- going back by hand ----------

class Back(Step):
    id, name, always = "back", "Go back to the version before", True

    def do(self, box):
        target = versions.linked(paths.PREVIOUS)
        box.start_switch()
        if target:
            versions.switch(box, versions.prepare_switch(target, restarts_for(target)))
            return f"ok, {target}"
        restore_backup(box, files.read(paths.PREVIOUS_BACKUP).strip())
        return "ok, the installation from before the versions"


def can_go_back():
    """"version", "backup" (the box had no versions before), or None."""
    if versions.linked(paths.PREVIOUS):
        return "version"
    saved = files.read(paths.PREVIOUS_BACKUP)
    return "backup" if saved and paths.real("/var/backups/spotify-dac").joinpath(saved.strip()).exists() else None


def rollback(box):
    old, new = source.installed(), source.read_version(paths.PREVIOUS)
    box.note_active()
    to_version = can_go_back() == "version"
    run = Run(box, old.commit if old else None, new.commit if new else None, "back")
    try:
        run_steps(box, [Back(), Check()] if to_version else [Back()], run.step)
    except (Exception, KeyboardInterrupt) as err:
        failed(box, run, err)
        return False
    versions.switch_done()
    run.write(state="installed", stage=None)
    return True


# ---------- after a power cut ----------

def finish(box):
    """Goes on with a switch that was cut off. Runs when the box starts."""
    plan = versions.read_plan()
    before = record.read() or {}
    new, old = source.read_version(versions.folder(plan["to"])), source.read_version(versions.folder(plan["from"] or "-"))
    run = Run(box, before.get("from") or (old.commit if old else None), new.commit if new else None, "switch")
    box.switching = True
    box.active_before = set(services.wanted(box.settings_now())[1])
    box.log.line(f"==== finishing the switch to {plan['to']}")
    try:
        versions.switch(box, plan)
        services.check(box, box.must_work())
    except Exception as err:
        err.step = (10, "Finish the switch after a power cut")
        failed(box, run, err)
        return False
    versions.switch_done()
    versions.clean_up()
    run.write(state="installed", stage=None)
    return True


# ---------- the update from GitHub ----------

def update(box, lock):
    """Downloads the newest version. Its own setup does the rest: this program becomes that one and keeps the lock."""
    old = source.installed()
    run = Run(box, old.commit if old else None, None, "download")
    try:
        folder = source.clone_folder()
        box.screen.say("Downloading the newest version ...")
        source.download(folder)
        program = folder / "bin/dac"
        box.commands.must("The new version does not start on this device, so it was not installed.", sys.executable, "-B", program, "--help")
    except (Exception, KeyboardInterrupt) as err:
        run.write(state="failed", reason=reason_of(err))
        box.log.line("FAILED while downloading: " + reason_of(err))
        raise
    os.execve(sys.executable, [sys.executable, "-B", str(program), "install", "--update"], {**os.environ, **record.pass_on(lock)})


# ---------- uninstalling ----------

def uninstall(box, purge):
    run, say = box.commands.run, box.screen.say
    units = sorted(path.name for path in paths.UNITS.glob("*.service") if path.stem in services.wanted(box.settings_now())[0])
    for name in units:
        # nespi-power holds the pin that keeps the case powered: it goes on until the box is switched off
        run("systemctl", "disable", *([] if name == "nespi-power.service" else ["--now"]), name)
    written = set(versions.saved_system_files(versions.linked(paths.CURRENT)))
    for path in written | {f"/usr/local/sbin/{name}" for name in versions.PROGRAMS} | {f"/etc/systemd/system/{name}" for name in units}:
        files.remove(paths.real(path))
    run("systemctl", "daemon-reload")
    run("nmcli", "connection", "delete", "device-hotspot")
    for path in (paths.HOTSPOT, paths.real("/etc/NetworkManager/dnsmasq-shared.d/dac-captive.conf"), paths.SOLOIST,
                 paths.SOLOIST.with_name("soloist.prev"), paths.OPT, paths.SWITCHING, paths.RECORD):
        files.remove(path)
    boot = paths.boot_config()
    if boot and files.read(boot) != BootConfig.with_block(files.read(boot), []):
        BootConfig.write(BootConfig.with_block(files.read(boot), []))
        say("The boot settings are as before. They work after a restart.")
    if purge:
        run("loginctl", "disable-linger", paths.SOLOIST_USER)
        run("userdel", "-r", paths.SOLOIST_USER)
        for path in (paths.CONF, paths.STATE, paths.real("/var/lib/soloist"), paths.real("/var/cache/soloist"),
                     paths.real("/var/log/spotify-dac-update.log")):
            files.remove(path)
        say("Settings, API key, Spotify login and the user are removed.")
    else:
        say(f"Kept: {paths.CONF}, the Spotify login and the user {paths.SOLOIST_USER}. Remove them too: --purge")
    if paths.real("/var/backups/spotify-dac").exists():
        say("Your backups are still in /var/backups/spotify-dac. They hold the API key and Wi-Fi passwords.")
    if "nespi-power.service" in units:
        say("The case stays powered until you switch the box off. After that its switch does nothing until something controls the pins.")
    say("Uninstalled. The packages (pipewire, mpv, ...) are still there.")
