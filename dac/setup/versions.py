"""The versions on the box, their system files, and the switch from one to another.

    /opt/spotify-dac/versions/<id>/    a complete version; version.json is written last, system.json has its system files
    /opt/spotify-dac/current           the version in use
    /opt/spotify-dac/previous          the one before

The programs in /usr/local/sbin are links into "current". Updating, going back and finishing after a power cut are the
same operation: switch().
"""
import json
import os
import shutil

from .. import console, files, paths, settings
from . import services, source
from .engine import SetupError

PROGRAMS = ("dac", "dac-update", "dac-status", "dac-helper", "dac-backup", "nespi-power", "nespi-fan")
SYSTEM_FILE = "system.json"
SERVICES_FILE = "services.json"  # see note_services()
FINISHER = "spotify-dac-setup"


def folder(version_id):
    return paths.VERSIONS / version_id


def linked(link):
    """The id of the version that "current" or "previous" points to, or None."""
    return link.resolve().name if link.is_symlink() and source.read_version(link) else None


# ---------- a new version ----------

def copy(origin, version):
    """Copies a version from the clone. It gets its name only when it is complete."""
    new = paths.VERSIONS / f".new-{version.id}"
    shutil.rmtree(new, ignore_errors=True)
    for name in source.tracked(origin):
        target = new / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(origin / name, target)
        target.chmod(0o755 if os.access(origin / name, os.X_OK) or name.startswith("bin/") else 0o644)
    return new


def complete(new, version):
    files.write(new / source.VERSION_FILE, json.dumps(version._asdict()))
    os.sync()  # its files are on the disk before it has its name
    shutil.rmtree(folder(version.id), ignore_errors=True)  # one that was cut off
    new.rename(folder(version.id))
    os.sync()


def clean_up():
    """After a success: keeps the version in use and the one before it."""
    keep = {linked(paths.CURRENT), linked(paths.PREVIOUS)}
    for path in paths.VERSIONS.iterdir():
        if path.name not in keep:
            shutil.rmtree(path, ignore_errors=True)


# ---------- its system files ----------

def system_files(origin, uid, values):
    """{path: {"text", "mode"} or {"link"}} of everything outside /opt that belongs to this version."""
    found = {f"/usr/local/sbin/{name}": {"link": str(paths.CURRENT / "bin" / name)} for name in PROGRAMS}
    templates = {f"/etc/systemd/system/{path.name}": path for path in sorted((origin / "files/systemd").glob("*.service"))}
    templates["/etc/pipewire/pipewire.conf.d/50-spotify-dac.conf"] = origin / "files/pipewire/50-spotify-dac.conf"
    templates["/etc/wireplumber/wireplumber.conf.d/50-spotify-dac.conf"] = origin / "files/wireplumber/50-spotify-dac.conf"
    if values["WIFI_POWERSAVE_OFF"] == "yes":
        templates["/etc/NetworkManager/conf.d/99-spotify-dac-wifi.conf"] = origin / "files/networkmanager/99-spotify-dac-wifi.conf"
    for path, template in templates.items():
        found[path] = {"text": template.read_text(encoding="utf-8").replace("@UID@", str(uid)), "mode": 0o644}
    program = (origin / "files/networkmanager/dispatcher").read_text(encoding="utf-8")
    found["/etc/NetworkManager/dispatcher.d/90-spotify-dac"] = {"text": program, "mode": 0o755}
    return found


def save_system_files(version_id, wanted):
    files.write(folder(version_id) / SYSTEM_FILE, json.dumps(wanted, indent=1))


def saved_system_files(version_id):
    text = files.read(folder(version_id) / SYSTEM_FILE) if version_id else None
    return json.loads(text) if text else {}


def units(paths_of_files):
    return [path.rpartition("/")[2].removesuffix(".service") for path in sorted(paths_of_files) if path.startswith("/etc/systemd/system/")]


def note_services(box, version_id, leaves):
    """Before the switch away from a version. leaves: the services that only this one has. The program that comes back to it one day
    may be of a version that does not know them, so what they did is written down here."""
    if leaves:
        states = {name: [services.state(box, name, "is-enabled") == "enabled", services.state(box, name, "is-active") == "active"] for name in leaves}
        files.write(folder(version_id) / SERVICES_FILE, json.dumps(states))


def start_noted(box, version_id):
    known = services.wanted(settings.current())[0]
    for name, (enabled, active) in json.loads(files.read(folder(version_id) / SERVICES_FILE) or "{}").items():
        if name not in known:
            for action in ["enable"] * enabled + ["start"] * active:
                box.commands.run("systemctl", action, f"{name}.service")


def differs(path, entry):
    place = paths.real(path)
    if "link" in entry:
        return not place.is_symlink() or os.readlink(place) != entry["link"]
    return place.is_symlink() or files.read(place) != entry["text"]


def changed_files(wanted):
    return [path for path, entry in wanted.items() if differs(path, entry)]


def _put(path, entry):
    if "link" in entry:
        files.link(paths.real(path), entry["link"])
    else:
        files.write(paths.real(path), entry["text"], entry["mode"])


# ---------- the switch ----------

def prepare_switch(box, target, restart, previous, undo=None, back=None, old_files=()):
    """What switch() is to do, on the disk before it starts: after a power cut the next start of the box goes on with it.
    previous: the version to go back to from then on, or None. undo: what else this run has changed, as it was before.
    back: this is the way back already, because of this reason. old_files: system files that this version had until now."""
    wanted = saved_system_files(target)
    if not wanted or not source.read_version(folder(target)):
        raise SetupError(f"The version {target} is not complete.")
    now = linked(paths.CURRENT)
    plan = {"to": target, "from": now, "restart": sorted(restart), "before": linked(paths.PREVIOUS), "previous": previous,
            "undo": undo or {}, "back": back, "remove": sorted((set(saved_system_files(now)) | set(old_files)) - set(wanted))}
    if now and now != target:
        note_services(box, now, units(plan["remove"]))
    os.sync()  # the version itself first
    files.write(paths.SWITCHING, json.dumps(plan), 0o600)
    paths.UNDO.unlink(missing_ok=True)  # it is in the plan now
    os.sync()
    return plan


def switch(box, plan):
    """Can be repeated from its start after a power cut."""
    target, wanted = plan["to"], saved_system_files(plan["to"])
    if plan["previous"]:
        files.link(paths.PREVIOUS, f"versions/{plan['previous']}")
    else:
        paths.PREVIOUS.unlink(missing_ok=True)
    files.link(paths.CURRENT, f"versions/{target}")
    # the service that finishes a switch comes first, and before it the program that it starts
    order = sorted(changed_files(wanted), key=lambda path: 0 if path.endswith("sbin/dac") else 1 if FINISHER in path else 2)
    for path in order:
        _put(path, wanted[path])
        if FINISHER in path:
            box.commands.run("systemctl", "daemon-reload")
            box.commands.run("systemctl", "enable", f"{FINISHER}.service")
            os.sync()
    for path in plan["remove"]:
        if path.startswith("/etc/systemd/system/"):
            box.commands.run("systemctl", "disable", "--now", path.rpartition("/")[2])
        files.remove(paths.real(path))
    if console.UNIT in plan["remove"]:  # this version does not have it, so nobody would change the text any more
        console.remove()
    os.sync()
    services.apply(box, set(plan["restart"]))
    start_noted(box, target)
    os.sync()


def switch_done():
    paths.SWITCHING.unlink(missing_ok=True)
    os.sync()


def settled():
    """After a success: nothing that was cut off earlier is to be finished or undone any more."""
    for path in (paths.UNDO, paths.RESTORING, paths.SWITCHING):
        path.unlink(missing_ok=True)
    os.sync()


def read_plan():
    """The switch that is not finished yet, or None."""
    text = files.read(paths.SWITCHING)
    return json.loads(text) if text else None
