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

from .. import files, paths
from . import services, source
from .engine import SetupError

PROGRAMS = ("dac", "dac-update", "dac-status", "dac-helper", "dac-backup", "nespi-power", "nespi-fan")
SYSTEM_FILE = "system.json"
# of the installation from before the versions, which has no list of its files; no version has these any more
FORMER = ("/etc/systemd/system/spotify-dac-netwatch.service", "/etc/systemd/system/spotify-dac-volume.service",
          "/usr/local/sbin/dac-netwatch", "/usr/local/sbin/dac-sink-volume")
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
    """After a success: keeps the version in use and the one before it, and removes what older installations left."""
    keep = {linked(paths.CURRENT), linked(paths.PREVIOUS)}
    if linked(paths.PREVIOUS):
        paths.PREVIOUS_BACKUP.unlink(missing_ok=True)
    for path in paths.VERSIONS.iterdir():
        if path.name not in keep:
            shutil.rmtree(path, ignore_errors=True)
    for name in ("web", "radio", "radio.new", "radio.old"):
        shutil.rmtree(paths.OPT / name, ignore_errors=True)
    # the web interface from before the versions would read them again after "dac rollback": an old level, and a station to start
    for path in (paths.STATE / "volume.json", *(paths.RUN / f"spotify-dac-{name}" for name in ("radio.json", "level.env", "volume-started"))):
        path.unlink(missing_ok=True)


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
    return found


def save_system_files(version_id, wanted):
    files.write(folder(version_id) / SYSTEM_FILE, json.dumps(wanted, indent=1))


def saved_system_files(version_id):
    text = files.read(folder(version_id) / SYSTEM_FILE) if version_id else None
    return json.loads(text) if text else {}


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

def prepare_switch(target, restart, previous, undo=None, back=None, old_files=()):
    """What switch() is to do, on the disk before it starts: after a power cut the next start of the box goes on with it.
    previous: the version to go back to from then on, or None. undo: what else this run has changed, as it was before.
    back: this is the way back already, because of this reason. old_files: system files that this version had until now."""
    wanted = saved_system_files(target)
    if not wanted or not source.read_version(folder(target)):
        raise SetupError(f"The version {target} is not complete.")
    now = linked(paths.CURRENT)
    former = [path for path in FORMER if os.path.lexists(paths.real(path))]
    plan = {"to": target, "from": now, "restart": sorted(restart), "before": linked(paths.PREVIOUS), "previous": previous,
            "undo": undo or {}, "back": back, "remove": sorted((set(saved_system_files(now)) | set(old_files) | set(former)) - set(wanted))}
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
    os.sync()
    services.apply(box, set(plan["restart"]))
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
