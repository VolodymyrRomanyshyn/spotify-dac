"""The command of the box.

  sudo dac update       install the newest version from GitHub
  sudo dac rollback     go back to the version before
  sudo dac settings     change the settings of the installation
  sudo dac status       show how the box is doing
  sudo dac uninstall    remove everything but the settings (--purge: those too)

The installer is the same program: sudo bash install.sh [--config my.conf]
"""
import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path

from . import files, paths, server, settings, stations  # noqa: F401  (server: a version whose web interface cannot be loaded must not start here either)
from .setup import box as setup
from .setup import questions, record, source, state, versions
from .setup.engine import SetupError

HERE = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(prog="dac", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True, metavar="")
    add = commands.add_parser("install")
    add.add_argument("--config", metavar="FILE", help="take the answers from a file and ask nothing, see config.example")
    add.add_argument("--update", action="store_true", help=argparse.SUPPRESS)
    commands.add_parser("update")
    commands.add_parser("rollback").add_argument("--yes", action="store_true", help="do not ask")
    commands.add_parser("settings")
    commands.add_parser("status")
    commands.add_parser("uninstall").add_argument("--purge", action="store_true", help="the settings and the Spotify login too")
    commands.add_parser("finish")
    commands.add_parser("setup")  # from the setup page of the app, see wizard.py
    args = parser.parse_args()
    if str(paths.ROOT) == "/" and os.geteuid() != 0:
        sys.exit(f"Run it with sudo: sudo {'bash install.sh' if args.command == 'install' else 'dac ' + args.command}")
    os.umask(0o022)  # of an admin who has another one: the web interface is not root, and must be able to read its files
    if args.command == "status":
        os.execv(HERE / "bin/dac-status", ["dac-status"])
    if args.command == "finish" and not unfinished():
        return
    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # a closed terminal does not stop it
    try:
        done = run(args)
    except (SetupError, settings.SettingError, record.Busy) as err:
        sys.exit(f"{err}\n{getattr(err, 'hint', '')}".strip())
    except (questions.Cancelled, KeyboardInterrupt):
        sys.exit("\nCancelled. Nothing was changed.")
    if not done:
        sys.exit(1)


def run(args):
    """The lock is taken after the questions: the power switch waits for it."""
    asked = take_answers() if args.command == "setup" else None  # first of all: they must not stay, whatever comes
    if unfinished():  # from a power cut, and the start of the box did not finish it
        with record.take():
            box = setup.Box()
            done = setup.finish(box)
        if args.command == "finish" and box.kind and record.needs_restart(record.read()):
            box.commands.run("systemctl", "reboot")  # the boot settings from before are back, and the box runs with the others
        if args.command == "finish" or not done:
            return done
    if args.command == "update":
        with record.take() as lock:
            return setup.update(setup.Box(), lock)
    if args.command == "rollback":
        return rollback(args)
    if args.command == "setup":
        return set_up(asked)
    if args.command == "uninstall":
        if input("Uninstall Spotify DAC" + (", with its settings and the Spotify login" if args.purge else "") + "? Type yes: ").strip() != "yes":
            sys.exit("Nothing was changed.")
        with record.take():
            setup.uninstall(setup.Box(), args.purge)
        return True
    return install(args)


def not_started(err):
    """Nobody reads the terminal: the app has to tell it."""
    record.write({"from": None, "to": None, **(record.read() or {}), "state": "failed", "stage": None,
                  "reason": f"{err}.".replace("..", "."), "at": int(time.time())})


def take_answers():
    text = files.read(paths.ANSWERS)
    files.remove(paths.ANSWERS)
    return json.loads(text) if text else None


def install_with(items, box):
    """items: the stations of a downloaded backup. They come first, so that a power cut does not lose them, and go again when the rest fails."""
    if items is None:
        return setup.install(box)
    before, done = files.read(paths.STATIONS), False
    try:
        stations.save(items)
        done = setup.install(box)
    finally:
        if not done and before is None:
            files.remove(paths.STATIONS)
        elif not done:
            files.write(paths.STATIONS, before)
    return done


def set_up(asked):
    """With the answers of the setup page, or the settings of a backup. The box restarts by itself when that is needed."""
    if asked is None:
        raise SetupError("There are no answers.", "This command is for the app. To change the settings here: sudo dac settings")
    try:
        box = setup.Box(HERE, asked["answers"])
        box.kind, box.password_file = asked["kind"], asked.get("password")
        box.check_settings()
    except (SetupError, settings.SettingError) as err:
        not_started(err)
        raise
    with record.take():
        done = install_with(asked.get("stations"), box)
    if done and record.needs_restart(record.read()):
        box.commands.run("systemctl", "reboot")
    return done


def unfinished():
    return paths.SWITCHING.exists() or paths.UNDO.exists()


def terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


def install(args):
    config = getattr(args, "config", None)
    given = {}
    if config:
        text = files.read(Path(config))
        if text is None:
            sys.exit(f"There is no such file: {config}")
        given = settings.parse_answers(text)
    try:
        box = setup.Box(HERE, given)
        if args.command == "install" and args.update:
            box.check_settings()
    except (SetupError, settings.SettingError) as err:
        if args.command == "install" and args.update:  # nobody reads the terminal: the app has to tell it
            not_started(err)
        raise
    for key in sorted(set(given) - set(settings.SETTINGS) - settings.ANSWERS):
        box.warn(f"The answers file has {key}, which is not a setting.")
    ask = terminal() and not config and not getattr(args, "update", False)
    if not ask and not box.was_installed and not given:
        sys.exit("The first installation asks some questions: run it in a terminal, or with --config FILE.")
    if ask:
        with_questions(box, always=args.command == "settings" or not box.was_installed)
    box.check_settings()
    with record.take():
        done = setup.install(box)
    if done and ask and (args.command == "settings" or not box.was_installed):
        state.write(None)  # somebody has answered the questions here: the app need not ask them
    report(box, done, ask)
    return done


def with_questions(box, always):
    """Shows what will be done. Asks the questions first when nothing is installed, or when the user wants to change something."""
    if not box.commands.run("which", "whiptail")[0]:
        box.commands.must("The dialogs (whiptail) could not be installed.", "apt-get", "install", "-y", "-q", "whiptail")
    while True:
        if always:
            box.set_answers(questions.ask_all(box))
        try:
            box.check_settings()
        except settings.SettingError as err:
            questions.message(str(err))
            always = True
            continue
        if questions.confirm(box, box.to_do()) == "install":
            return
        always = True


def report(box, done, ask):
    say = box.screen.say
    for text in box.warnings:
        say("\nNote: " + text)
    if not done:
        say(f"\nThe whole log: {paths.LOG}")
        return
    values = settings.current()
    say("\nDone. " + ("Changed:" if box.changed else "Nothing had to be changed."))
    for text in box.changed:
        say("  - " + text)
    say(f"\nThe app:  https://{box.hostname}.local:{values['WEB_PORT']}")
    if values["SPOTIFY_ENABLED"] == "yes":
        if settings.api_key():
            say(f"Spotify:  choose \"{values['DEVICE_NAME']}\" in the list of devices of the Spotify app.")
        else:
            say("Spotify:  needs its API key. Add it in the app: Settings > Sources.")
    if record.needs_restart(record.read()):
        say("\nThe boot settings were changed. They work after a restart: sudo reboot")
        if ask and questions.yes_no("The boot settings were changed. Restart the box now?", "yes") == "yes":
            box.commands.run("systemctl", "reboot")


def rollback(args):
    before = versions.linked(paths.PREVIOUS)
    if before is None:
        raise SetupError("There is no version to go back to.")
    print(f"Going back to {source.title(paths.PREVIOUS, source.read_version(paths.PREVIOUS))}. The settings stay.")
    if not args.yes and input("Type yes: ").strip() != "yes":
        sys.exit("Nothing was changed.")
    with record.take():
        box = setup.Box()
        done = setup.rollback(box)
    report(box, done, False)
    return done
