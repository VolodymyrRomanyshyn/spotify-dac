"""One run of the setup: installing, updating, going back, or finishing a switch after a power cut."""
import json
import os
import shutil
import signal
import socket
import sys
import time
import traceback

from .. import console, files, paths, settings, updater
from . import record, services, source, state, versions
from .engine import Commands, Log, Screen, SetupError, Step, run_steps
from .steps import STEPS, BootConfig, Check, Packages, Soloist, check_free_space

TITLE = "Spotify DAC installer"
APP = ("spotify-dac-web", "spotify-dac-helper")  # they must work with every version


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
        self.title = source.title(origin, self.version) if origin else None
        self.was_installed = files.is_installed()
        self.changed, self.warnings = [], []
        self.old_key = settings.api_key()
        self.set_answers(given or {})
        self._uid = None
        self.active_before = set()
        # what the steps have done
        self.undo = {}       # what the steps before the switch have changed, as it was before; see undo_settings()
        self.old_files = ()  # the system files that this version had until now
        self.new_packages = self.new_session = self.new_version = self.new_soloist = False
        self.reboot = self.switching = False
        self.by_hand = False  # the user goes back to the version before
        self.changed_settings = set()
        # "setup": the setup page of the app has started this. "restore": it goes back to saved settings. None: something else
        self.kind = None
        self.password_file = None  # the whole web.json, from a backup
        self.stations = None       # the whole list, from a downloaded backup
        self.typed = True          # False: the secrets come from a backup on the box, and who asks for that need not know them

    def set_answers(self, given):
        self.answers = {key: value for key, value in given.items() if key in settings.ANSWERS}
        if self.answers.get("SOLOIST_API_KEY"):
            self.answers["SOLOIST_API_KEY"] = "".join(self.answers["SOLOIST_API_KEY"].split())
        # only what is another value: a setting that the app changes while this runs must stay
        before = self.stored()
        self.given = {key: value for key, value in given.items() if key in settings.SETTINGS and value not in ("", before.get(key))}
        if self.origin and (self.origin / ".git").exists():
            self.given["SOURCE_DIR"] = str(self.origin)

    @property
    def values(self):
        """The settings on the disk, with those that were given for this run."""
        return settings.complete({**self.stored(), **self.given}, self.hostname)

    def stored(self):
        """The settings on the disk, without values that cannot work (from an editor): the default is used for them."""
        found, wrong = settings.usable(settings.stored())
        for key, value in wrong.items():
            self.warn(f'{key} was "{value}", which cannot be used. It has its default now.')
        return found

    def check_settings(self):
        """Raises SettingError before anything is done."""
        settings.check(self.values)
        password = self.answers.get("HOTSPOT_PASSWORD", "")
        turned_on = not self.was_installed or self.given.get("HOTSPOT_ENABLED") == "yes"
        if password or turned_on and self.values["HOTSPOT_ENABLED"] == "yes" and not paths.HOTSPOT.exists():
            settings.check_hotspot_password(password)
        if self.answers.get("SOLOIST_API_KEY", "") not in ("", self.old_key):
            settings.check_api_key(self.answers["SOLOIST_API_KEY"])
        use = self.answers.get("WEB_USE_PASSWORD", "" if self.was_installed else "yes")
        if not use:
            return  # it stays as it is; a box without web.json has no password
        if use not in ("yes", "no"):
            raise settings.SettingError("WEB_USE_PASSWORD must be yes or no")
        if use == "yes" and not self.answers.get("WEB_PASSWORD") and not paths.PASSWORD.exists():
            raise settings.SettingError("The app needs a password: set WEB_PASSWORD, or WEB_USE_PASSWORD to no")

    def config_text(self):
        return settings.merge(files.read(paths.CONFIG) or "", self.values)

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
        """Not for a newer Soloist: without it the present one stays."""
        return bool(Packages().needed(self) or Soloist().needed(self) and not paths.SOLOIST.exists())

    def to_do(self, without=()):
        """[(step, what it will do)] for the steps that are not fine."""
        found = [(step, step.needed(self)) for step in (kind() for kind in STEPS if kind not in without)]
        return [(step, todo) for step, todo in found if todo]

    def changes_something(self, without=None):
        return bool(self.to_do(without=(type(without),)))

    def note_active(self):
        self.active_before = set(services.working(self))

    def asked_for(self, undo):
        """The services that this run has turned on, or whose settings it has changed. undo: these settings as they were before."""
        now, changed = settings.current(), settings_in(undo)
        before = services.wanted(settings.complete({**settings.stored(), **undo.get("settings", {})}, self.hostname))[1]
        return {name for name in services.wanted(now)[1] if name not in before or changed & set(services.USES[name][1])}

    def must_work(self, undo=None):
        """The services whose failure means that this version is no good. One that did not run before is only told.
        undo: for a setup from the app, what it has changed; not on the way back."""
        # a service that is newer than the version the box went back to has no unit file any more
        running = [name for name in services.wanted(settings.current())[1]
                   if not (name == "soloist" and self.reboot) and (paths.UNITS / f"{name}.service").exists()]
        if not self.was_installed:
            return running
        needed = {name for name in running if name in self.active_before or name in APP}
        if self.kind and undo is not None:
            # in the app nobody reads a warning, and wrong pins must not stay. A wrong key must not stop the rest: the app tells it
            needed = (needed | self.asked_for(undo) & set(running)) - {"soloist"}
        for name in running:
            if name not in needed and services.not_working(self, [name]):
                self.warn(f"{services.NAMES[name]} does not run, and it did not run before. See: sudo journalctl -b -u {name}")
        return [name for name in running if name in needed]

    def remember(self, **before):
        """What was before a change, on the disk before the change: after a power cut the next start puts it back."""
        self.undo.update(before)
        files.write(paths.UNDO, json.dumps(self.undo), 0o600)
        os.sync()

    def start_switch(self, target, restart, previous, **options):
        """From here on Ctrl-C would leave the box half switched."""
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        plan = versions.prepare_switch(self, target, restart, previous, **options)
        self.switching = True
        return plan


# ---------- the record for the app ----------

class Run:
    """Writes the record of this run."""

    def __init__(self, box, old, new, stage):
        self.data = {"state": "running", "stage": stage, "reason": None, "from": old, "to": new, "at": int(time.time()),
                     "kind": box.kind}
        self.box = box
        before = record.read()
        self.restart = before["restart_box"] if record.needs_restart(before) else None  # still needed, whatever this run changes
        self.write()

    def write(self, **changes):
        self.data.update(changes, at=int(time.time()), restart_box=record.boot_id() if self.box.reboot else self.restart)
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
    box.screen.say(f"{TITLE:<58}log: {paths.LOG}")
    box.log.line(f"==== {box.title} {box.version.subject}")
    try:
        run_steps(box, [kind() for kind in STEPS], run.step)
    except (Exception, KeyboardInterrupt) as err:
        failed(box, run, err)
        return False
    versions.clean_up()
    is_set_up(box)
    run.write(state="installed", stage=None)
    versions.settled()
    box.log.line("==== done")
    return True


def is_set_up(box):
    """Before the switch counts as finished: after a power cut here, finish() comes back to it."""
    if state.read() == state.NEW and box.kind:  # on a box that was set up already, only the page that did it asks
        state.write(state.LISTEN)
        console.look_again()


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
        failed_early(box, run, reason)
        return
    plan = versions.read_plan()
    if plan["back"]:  # it was the way back already: there is nothing better than the version that ran before
        run.write(state="failed", reason=f"{plan['back']} Going back did not succeed completely either: {reason}")
        versions.switch_done()
        return
    run.write(stage="back")
    say("\nPutting back what was there before ...")
    try:
        back = go_back(box, plan, reason)
    except Exception as second:
        box.log.line("going back failed too: " + "".join(traceback.format_exception(type(second), second, second.__traceback__)))
        run.write(state="failed", reason=f"{reason} Going back did not succeed either: {reason_of(second)}")
        say(f"This did not succeed: {reason_of(second)}\nTry: sudo dac rollback, or a backup: sudo dac-backup --list")
    else:
        run.write(state="failed", works=back, reason=f"{reason} {after_going_back(plan)}" if back else reason)
        say(after_going_back(plan) if back else "There is nothing before it to go back to.")
    versions.switch_done()


def after_going_back(plan):
    return ("The box went back to the settings before, and everything works again." if plan["to"] == plan["from"]
            else "The box went back to the version before, and everything works again.")


def failed_early(box, run, reason):
    """Before the switch: only the settings can be new already. They go back, so that the next run sees that they are new."""
    for left in paths.VERSIONS.glob(".new-*"):
        shutil.rmtree(left, ignore_errors=True)
    if box.was_installed:
        try:
            paths.SWITCHING.unlink(missing_ok=True)
            undo_settings(box, box.undo)
            paths.UNDO.unlink(missing_ok=True)
            if box.old_files:
                versions.save_system_files(box.version.id, box.old_files)
        except OSError as err:
            box.log.line(f"not everything was put back: {err}")
    run.write(state="failed", works=box.was_installed, reason=reason)
    box.screen.say("\nThe box still runs the version it had." if box.was_installed
                   else "\nThe box is not installed yet. The next try goes on from here.")


def undo_settings(box, undo):
    """Puts back the settings, the secrets, the stations and the boot settings that this run has changed."""
    if undo.get("settings"):
        with files.settings_lock():
            settings.write(undo["settings"])
    box.given = {}
    with files.settings_lock():
        for name, text in undo.get("secrets", {}).items():
            settings.put_back_secret(paths.CONF / name, text)
    listed = undo.get("stations")
    if listed and files.read(paths.STATIONS) == listed["new"]:  # else somebody has changed the list since
        if listed["old"] is None:
            files.remove(paths.STATIONS)
        else:
            files.write(paths.STATIONS, listed["old"])
    if undo.get("boot") and files.read(paths.boot_config()) != undo["boot"]:
        BootConfig.write(undo["boot"])
        box.reboot = undo["boot_id"] != record.boot_id()  # after a power cut the box has started with the new ones


def settings_in(undo):
    return set(undo.get("settings", ())) | ({"SOLOIST_API_KEY"} if paths.API_KEY.name in undo.get("secrets", ()) else set())


def go_back(box, plan, reason):
    """After a switch that does not work: to the version and the settings before. False when there is nothing before."""
    bad, old, undo = plan["to"], plan["from"], plan["undo"]
    if old is None or old == bad and not undo:
        return False
    changed_settings = settings_in(undo)
    undo_settings(box, undo)
    if "CASE" in undo.get("settings", ()) and "nespi-power" not in box.active_before and settings.current()["CASE"] == "none":
        # systemd would try to start it again and again. It has never held the pin that keeps the case powered
        box.commands.run("systemctl", "stop", "nespi-power.service")
    old_files = versions.saved_system_files(old)
    if old == bad:
        versions.save_system_files(old, versions.system_files(versions.folder(old), box.uid(), settings.current()))
    restart = restarts_for(old, changed_settings)
    if undo.get("soloist"):
        fault = services.state(box, "soloist", "is-active") != "active"  # not when something else does not work
        updater.attempt(updater.with_lock, lambda lock: updater.put_back(refuse=fault))
        restart.add("soloist")
    # whatever does not run now gets a new try
    restart |= set(services.USES) - set(services.working(box))
    versions.switch(box, versions.prepare_switch(box, old, restart, plan["before"], back=reason, old_files=old_files))
    services.check(box, box.must_work())
    if old != bad and not box.by_hand:  # "the version before" stays: it worked once, and it is the only one
        shutil.rmtree(versions.folder(bad), ignore_errors=True)
    return True


def restarts_for(target, changed_settings=frozenset()):
    now = versions.linked(paths.CURRENT)
    return services.to_restart(versions.folder(now) if now else None, versions.folder(target),
                               versions.changed_files(versions.saved_system_files(target)), changed_settings)


# ---------- going back by hand ----------

class Back(Step):
    id, name, always = "back", "Go back to the version before", True

    def do(self, box):
        target = versions.linked(paths.PREVIOUS)
        versions.switch(box, box.start_switch(target, restarts_for(target), versions.linked(paths.CURRENT)))
        title = source.title(versions.folder(target), source.installed())
        box.changed.append(f"version {title}")
        return f"ok, {title}"


def rollback(box):
    old, new = source.installed(), source.read_version(paths.PREVIOUS)
    box.note_active()
    box.by_hand = True
    run = Run(box, old.commit if old else None, new.commit if new else None, "back")
    try:
        run_steps(box, [Back(), Check()], run.step)
    except (Exception, KeyboardInterrupt) as err:
        failed(box, run, err)
        return False
    run.write(state="installed", stage=None)
    versions.settled()
    return True


# ---------- after a power cut ----------

def finish(box):
    """Goes on with a switch that was cut off, or puts back what was changed before one. Runs when the box starts."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    plan = versions.read_plan()
    if plan is None:
        undo_after_a_cut(box)
        return True
    before = record.read() or {}
    box.kind = before.get("kind")
    new, old = source.read_version(versions.folder(plan["to"])), source.read_version(versions.folder(plan["from"] or "-"))
    run = Run(box, before.get("from") or (old.commit if old else None), new.commit if new else None, "switch")
    box.switching = True
    box.active_before = set(services.working(box) if box.kind else services.wanted(settings.current())[1])
    box.log.line(f"==== finishing the switch to {plan['to']}")
    try:
        versions.switch(box, plan)
        services.check(box, box.must_work(None if plan["back"] else plan["undo"]))
    except Exception as err:
        err.step = (10, "Finish the switch after a power cut")
        failed(box, run, err)
        return False
    if plan["back"]:
        run.write(state="failed", works=True, stage=None, reason=f"{plan['back']} The box went back, and everything works again.")
    else:
        versions.clean_up()
        is_set_up(box)
        run.write(state="installed", stage=None)
    versions.switch_done()
    return True


def undo_after_a_cut(box):
    """The switch had not begun: only settings, passwords and boot settings can be new."""
    undo, now, old = json.loads(files.read(paths.UNDO)), versions.linked(paths.CURRENT), source.installed()
    box.kind = (record.read() or {}).get("kind")
    run = Run(box, old.commit if old else None, None, "settings")
    undo_settings(box, undo)
    if now:  # they are running already, with the new settings
        services.apply(box, restarts_for(now, settings_in(undo)))
    run.write(state="failed", works=True, reason="It was cut off in the middle. The box is as it was before.")
    paths.UNDO.unlink(missing_ok=True)
    os.sync()


# ---------- the update from GitHub ----------

def update(box, lock):
    """Downloads the newest version. Its own setup does the rest: this program becomes that one and keeps the lock."""
    old = source.installed()
    run = Run(box, old.commit if old else None, None, "download")
    try:
        check_free_space()
        folder = source.clone_folder()
        box.screen.say("Downloading the newest version ...")
        source.download(folder)
        program = folder / "bin/dac"
        box.commands.must("The new version does not start on this device, so it was not installed.", sys.executable, "-B", program, "--help")
    except (Exception, KeyboardInterrupt) as err:
        run.write(state="failed", works=True, reason=reason_of(err))
        box.log.line("FAILED while downloading: " + reason_of(err))
        raise
    os.execve(sys.executable, [sys.executable, "-B", str(program), "install", "--update"], {**os.environ, **record.pass_on(lock)})


# ---------- uninstalling ----------

def uninstall(box, purge):
    run, say = box.commands.run, box.screen.say
    units = sorted(path.name for path in paths.UNITS.glob("*.service") if path.stem in services.wanted(settings.current())[0])
    for name in units:
        # nespi-power holds the pin that keeps the case powered: it goes on until the box is switched off
        run("systemctl", "disable", *([] if name == "nespi-power.service" else ["--now"]), name)
    written = set(versions.saved_system_files(versions.linked(paths.CURRENT)))
    for path in written | {f"/usr/local/sbin/{name}" for name in versions.PROGRAMS} | {f"/etc/systemd/system/{name}" for name in units}:
        files.remove(paths.real(path))
    run("systemctl", "daemon-reload")
    run("nmcli", "connection", "delete", "device-hotspot")
    for path in (paths.HOTSPOT, paths.real("/etc/NetworkManager/dnsmasq-shared.d/dac-captive.conf"), paths.SOLOIST,
                 paths.SOLOIST.with_name("soloist.prev"), paths.OPT, paths.SWITCHING.parent, paths.RECORD):
        files.remove(path)
    console.remove()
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
