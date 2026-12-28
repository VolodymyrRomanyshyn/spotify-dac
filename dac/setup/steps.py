"""The 11 steps of an installation or update. Nothing of the version in use is touched before the step "switch"."""
import json
import os
import shutil
import sys
import time

from .. import files, paths, settings, stations, updater
from ..api import auth
from . import record, services, source, versions
from .engine import SetupError, Step

# how the list of the backups calls what a run changes
PARTS = {"DEVICE_NAME": "name", "AUDIO_OUTPUT": "sound card", "AUDIO_HAT_OVERLAY": "sound card", "SPOTIFY_ENABLED": "sources",
         "RADIO_ENABLED": "sources", "AIRPLAY_ENABLED": "sources", "WEB_PASSWORD": "password", "ACCENT_COLOR": "colour",
         "HOTSPOT_ENABLED": "hotspot", "CASE": "case", "FAN_ENABLED": "fan", "POWER_PIN": "pins", "RESET_PIN": "pins", "LED_PIN": "pins",
         "POWER_EN_PIN": "pins", "FAN_PIN": "pins"}
FREE_MB = 700  # packages, Soloist and a backup need much less


def check_free_space():
    free = shutil.disk_usage(paths.ROOT).free // 1_000_000
    if free < FREE_MB:
        raise SetupError(f"There is not enough free space: {free} MB, needed are {FREE_MB} MB.", "Make room, then try again.")


class System(Step):
    id, name, always = "system", "Check the system", True

    def do(self, box):
        release = settings.parse_answers(files.read(paths.real("/etc/os-release")) or "")
        if release.get("VERSION_CODENAME") != "trixie":
            box.warn(f"This is {release.get('PRETTY_NAME', 'an unknown system')}. Tested is Raspberry Pi OS (Debian Trixie).")
        if box.commands.run("uname", "-m")[1] != "aarch64":
            box.warn("This is not a 64-bit system. Use Raspberry Pi OS Lite (64-bit).")
        if paths.boot_config() is None:
            raise SetupError("There is no config.txt in /boot/firmware.", "Is this a Raspberry Pi with Raspberry Pi OS?")
        check_free_space()
        there = box.commands.run("which", "curl")[0]  # it is one of the packages
        if there and box.needs_internet() and not box.commands.run("curl", "-sS", "--max-time", "20", "-o", "/dev/null", "http://deb.debian.org/")[0]:
            raise SetupError("There is no internet connection.", "Check the network, then try again.")


class Backup(Step):
    id, name = "backup", "Save a backup"

    def needed(self, box):
        return ["save the present state"] if box.was_installed and box.changes_something(without=self) else []

    def do(self, box):
        box.commands.must("The backup could not be made.", sys.executable, "-B", box.origin / "bin/dac-backup", "--auto", "--before", self.before(box),
                          timeout=900)

    @staticmethod
    def before(box):
        """What this run changes, for the list of the backups in the app. Never a value."""
        if versions.linked(paths.CURRENT) != box.version.id:
            return "update"
        if box.kind == "restore":
            return "going back"
        parts = {part for key, part in PARTS.items() if key in box.given}
        if not settings.pins_in_use(box.values):
            parts.discard("pins")
        if box.answers.get("SOLOIST_API_KEY", "") not in ("", box.old_key):
            parts.add("sources")
        if Settings.hotspot_text(box) not in (None, files.read(paths.HOTSPOT)):
            parts.add("hotspot")
        if Settings.password_text(box) is not None:
            parts.add("password")
        return ", ".join(part for part in dict.fromkeys(PARTS.values()) if part in parts) or "settings"


class Packages(Step):
    id, name = "packages", "Packages"

    @staticmethod
    def list(values):
        names = ["curl", "ca-certificates", "git", "openssl", "alsa-utils", "pipewire", "pipewire-pulse", "wireplumber",
                 "dbus-user-session", "pulseaudio-utils", "libpulse0", "python3-libgpiod"]
        return names + ["mpv"] * (values["RADIO_ENABLED"] == "yes") + ["shairport-sync", "avahi-daemon"] * (values["AIRPLAY_ENABLED"] == "yes")

    def missing(self, box):
        names = self.list(box.values)
        output = box.commands.run("dpkg-query", "-W", "-f=${Package} ${db:Status-Status}\n", *names)[1]
        there = {line.split()[0] for line in output.splitlines() if line.endswith(" installed")}
        return [name for name in names if name not in there]

    def needed(self, box):
        missing = self.missing(box)
        return ["install " + ", ".join(missing)] if missing else []

    def do(self, box):
        missing = self.missing(box)
        quiet = {"DEBIAN_FRONTEND": "noninteractive"}
        wait = ("-o", "DPkg::Lock::Timeout=600")
        ready = []

        def show(line):
            words = line.split()
            if line.startswith("Get:"):
                box.screen.doing("downloading")
            elif len(words) > 2 and words[:2] == ["Setting", "up"]:
                name = words[2].partition(":")[0]
                if name in missing:
                    ready.append(name)
                box.screen.doing(f"installing {name} ({len(ready)} of {len(missing)})")

        box.screen.doing("reading the list of packages")
        box.commands.run("dpkg", "--configure", "-a", env=quiet, timeout=900)  # after an installation that was cut off
        box.commands.must("The list of packages could not be read.", "apt-get", *wait, "update", "-q", env=quiet, timeout=900,
                          hint="Check the internet connection, then try again.")
        box.commands.must("The packages could not be installed.", "apt-get", *wait, "install", "-y", "-q", *missing, env=quiet,
                          timeout=3600, line=show, hint="Try again. If it stays: sudo apt-get -f install")
        still = self.missing(box)
        if still:
            raise SetupError("These packages are not there: " + ", ".join(still))
        box.new_packages = True
        box.changed.append("new packages: " + ", ".join(missing))
        return f"ok, {len(missing)} installed"


class User(Step):
    id, name = "user", "User and sound session"

    def needed(self, box):
        if box.uid() is None:
            return [f"create the user {paths.SOLOIST_USER}"]
        todo = []
        if "audio" not in box.commands.run("id", "-nG", paths.SOLOIST_USER)[1].split():
            todo.append("allow the user to play sound")
        if not paths.real(f"/var/lib/systemd/linger/{paths.SOLOIST_USER}").exists():
            todo.append("start the sound session with the box")
        return todo

    def do(self, box):
        name, run = paths.SOLOIST_USER, box.commands.must
        if box.uid() is None:
            run("The user could not be created.", "useradd", "--system", "--create-home", "--home-dir", f"/home/{name}",
                "--shell", "/usr/sbin/nologin", "--groups", "audio", name)
        run("The user could not be changed.", "usermod", "-aG", "audio", name)
        # a session without anyone signed in: PipeWire runs in it
        run("The sound session could not be set up.", "loginctl", "enable-linger", name)
        run("The sound session does not start.", "systemctl", "start", f"user@{box.uid()}.service")
        box.new_session = True


class Settings(Step):
    id, name = "settings", "Settings and passwords"

    def needed(self, box):
        """The texts name what is stored, never the value."""
        todo = []
        if files.read(paths.CONFIG) != box.config_text():
            todo.append("write the settings")
        if not paths.API_KEY.exists() or box.answers.get("SOLOIST_API_KEY", "") not in ("", box.old_key):
            todo.append("write the API key")
        if self.hotspot_text(box) not in (None, files.read(paths.HOTSPOT)):
            todo.append("write the hotspot password")
        if self.password_text(box) is not None:
            todo.append("write the setting of the web password")
        if not all(settings.for_a_file(key, value) for key, value in self.typed(box).items()):
            todo.append("let a downloaded backup have the secrets that were typed")
        if self.stations_text(box) not in (None, files.read(paths.STATIONS)):
            todo.append("replace the list of stations")
        if not (paths.CERTIFICATE.exists() and paths.CERTIFICATE_KEY.exists()):
            todo.append("make a certificate")
        if settings.closed_to_the_app():
            todo.append("let the app read its password and certificate")
        if not paths.STATIONS.exists():
            todo.append("write the first list of stations")
        return todo

    @staticmethod
    def hotspot_text(box):
        """What hotspot.env is to be; None when it stays."""
        password = box.answers.get("HOTSPOT_PASSWORD")
        return f'HOTSPOT_PASSWORD="{password}"\n' if password else None

    @staticmethod
    def password_text(box):
        """What web.json is to be; None when it stays."""
        if box.password_file is not None:
            return None if box.password_file == files.read(paths.PASSWORD) else box.password_file
        use, password = box.answers.get("WEB_USE_PASSWORD"), box.answers.get("WEB_PASSWORD")
        stored = auth.settings() if paths.PASSWORD.exists() else {}
        if use == "yes" and not password and stored.get("broken"):
            raise settings.SettingError("The stored password of the app cannot be read: type a new one")
        if use == "yes" and not password and stored.get("use_password") is False:
            raise settings.SettingError("The app needs a password: set WEB_PASSWORD too")
        if use == "no":
            return None if stored.get("use_password") is False else '{"use_password": false}\n'
        if password and not (stored.get("use_password") and auth.check_password(password, stored.get("password", ""))):
            return json.dumps({"use_password": True, "password": auth.hash_password(password)}) + "\n"
        return None

    @staticmethod
    def typed(box):
        """The secrets that somebody has typed for this run, or has brought in a file."""
        return {key: box.answers[key] for key in settings.secrets_now() if box.answers.get(key)} if box.typed else {}

    @staticmethod
    def note_secrets(box, password):
        """Before the secrets and the password are written: see settings.note_secrets()."""
        now, add = settings.secrets_now(), {}
        if password and json.loads(password)["use_password"] and not auth.settings().get("use_password"):  # the box was open until now
            add = now
            settings.note_secrets(add)
        if not box.typed:
            add = {key: box.answers[key] for key, value in now.items() if box.answers.get(key) not in (None, "", value)}
        settings.note_secrets(add, Settings.typed(box))
        os.sync()

    @staticmethod
    def stations_text(box):
        """What the list of stations is to be; None when it stays."""
        return None if box.stations is None else stations.as_text(box.stations)

    def do(self, box):
        with files.settings_lock():  # the app may save a setting at any moment
            old, new = settings.stored(), box.values
            box.changed_settings = {key for key, value in new.items() if old.get(key) != value} if old else set(new)
            if old and box.changed_settings:
                before = settings.complete(old, box.hostname)
                box.remember(settings={key: before[key] for key in box.changed_settings})
            settings.write(new)
        with files.settings_lock():  # the app may save a key at any moment, too
            password = self.password_text(box)
            self.note_secrets(box, password)
            key = box.answers.get("SOLOIST_API_KEY") or box.old_key
            if not paths.API_KEY.exists() or key != box.old_key:
                self.write_secret(box, paths.API_KEY, f'SOLOIST_API_KEY="{key}"\n')
                box.changed_settings.add("SOLOIST_API_KEY")
            if self.hotspot_text(box) not in (None, files.read(paths.HOTSPOT)):
                self.write_secret(box, paths.HOTSPOT, self.hotspot_text(box))
            if password is not None:
                self.write_secret(box, paths.PASSWORD, password)
        if not (paths.CERTIFICATE.exists() and paths.CERTIFICATE_KEY.exists()):
            self.make_certificate(box)
        settings.open_to_the_app()
        text, old = self.stations_text(box), files.read(paths.STATIONS)
        if text not in (None, old):
            if box.was_installed:
                box.remember(stations={"old": old, "new": text})
            stations.save(box.stations)
        if not paths.STATIONS.exists():
            files.write(paths.STATIONS, (box.origin / "radio/stations.default.json").read_bytes())
        if box.was_installed and box.changed_settings - {"SOURCE_DIR"}:
            box.changed.append("settings: " + ", ".join(sorted(box.changed_settings - {"SOURCE_DIR"})))

    @classmethod
    def write_secret(cls, box, path, text):
        if box.was_installed:
            box.remember(secrets={**box.undo.get("secrets", {}), path.name: files.read(path)})
        settings.write_secret(path, text)

    @staticmethod
    def make_certificate(box):
        host = box.hostname
        paths.CERTIFICATE.parent.mkdir(parents=True, exist_ok=True)
        new = paths.CERTIFICATE.with_name("new.pem"), paths.CERTIFICATE_KEY.with_name("new.key")
        files.write(new[1], "", 0o600)  # openssl keeps the mode of a file that is there
        box.commands.must("The certificate could not be made.", "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                          "-subj", f"/CN={host}", "-addext", f"subjectAltName=DNS:{host},DNS:{host}.local,DNS:localhost,IP:127.0.0.1",
                          "-keyout", new[1], "-out", new[0])
        new[0].chmod(0o644)
        new[1].replace(paths.CERTIFICATE_KEY)
        new[0].replace(paths.CERTIFICATE)


class NewVersion(Step):
    id, name = "version", "Copy and test the new version"

    def needed(self, box):
        return [] if source.read_version(versions.folder(box.version.id)) else [f"copy the version {box.title}"]

    def do(self, box):
        paths.VERSIONS.mkdir(parents=True, exist_ok=True)
        new = versions.copy(box.origin, box.version)
        box.screen.doing("testing that it starts")
        for command in (("dac/server.py", "--check"), ("bin/dac-helper", "--check"), ("bin/dac", "--help")):
            box.commands.must("The new version does not start on this device.", sys.executable, "-B", new / command[0], command[1],
                              hint="The version in use stays. Wait for a newer one.")
        versions.complete(new, box.version)
        box.new_version = True


class SystemFiles(Step):
    id, name = "files", "Prepare the system files"

    def needed(self, box):
        uid = box.uid()
        if uid is None:
            return ["prepare the services"]
        origin = versions.folder(box.version.id) if source.read_version(versions.folder(box.version.id)) else box.origin
        wanted = versions.system_files(origin, uid, box.values)
        if wanted == versions.saved_system_files(box.version.id):
            return []
        return ["change " + path for path in versions.changed_files(wanted)] or ["note the system files of this version"]

    def do(self, box):
        wanted = versions.system_files(versions.folder(box.version.id), box.uid(), box.values)
        box.old_files = versions.saved_system_files(box.version.id)
        versions.save_system_files(box.version.id, wanted)
        count = len(versions.changed_files(wanted))
        return f"ok, {count} to change" if count else None


class BootConfig(Step):
    id, name = "boot", "Boot settings"
    BEGIN, END = "# >>> spotify-dac (managed block, edit via install.sh) >>>", "# <<< spotify-dac <<<"

    @classmethod
    def with_block(cls, text, lines):
        """The boot settings with our block at the end, or without it when there are no lines."""
        kept, inside = [], False
        for line in text.splitlines():
            if line in (cls.BEGIN, cls.END):
                inside = line == cls.BEGIN
            elif not inside:
                kept.append(line)
        rest = "\n".join(kept).rstrip("\n") + "\n"
        return rest + "\n".join(["", cls.BEGIN, "[all]", *lines, cls.END, ""]) if lines else rest

    def wanted(self, box):
        lines = ["# onboard headphone audio off - the DAC is the only output", "dtparam=audio=off"]
        if box.values["AUDIO_OUTPUT"] == "hat":
            lines.append(f"dtoverlay={box.values['AUDIO_HAT_OVERLAY']}")
        return self.with_block(paths.boot_config().read_text(encoding="utf-8"), lines)

    def needed(self, box):
        place = paths.boot_config()
        return ["change " + str(place)] if place and place.read_text(encoding="utf-8") != self.wanted(box) else []

    def do(self, box):
        text = self.wanted(box)
        box.remember(boot=files.read(paths.boot_config()), boot_id=record.boot_id())
        self.write(text)
        box.reboot = True
        box.changed.append("boot settings")
        return "ok, needs a restart of the box"

    @staticmethod
    def write(text):
        place = paths.boot_config()
        first = place.with_name(place.name + ".spotify-dac.bak")
        if not first.exists():
            shutil.copyfile(place, first)
        files.write(place, text, 0o755)  # this disk has no rights of its own


class Soloist(Step):
    id, name = "soloist", "Soloist (the Spotify player)"

    def needed(self, box):
        if box.values["SPOTIFY_ENABLED"] != "yes":
            return []
        if not paths.SOLOIST.exists():
            return ["download Soloist"]
        old = updater.age_days() >= int(box.values["SOLOIST_UPDATE_AFTER_DAYS"]) and time.time() - updater.read_number(updater.ASKED) > updater.DAY
        return ["look for a newer Soloist"] if old else []

    def do(self, box):
        before = paths.SOLOIST.read_bytes() if paths.SOLOIST.exists() else None
        box.screen.doing("downloading")
        done, _ = box.commands.run(versions.folder(box.version.id) / "bin/dac-update", "--trigger", "install", "--only", "soloist", timeout=1800)
        if not paths.SOLOIST.exists():
            raise SetupError("Soloist could not be downloaded.", "Check the internet connection, then try again.")
        if not done:
            box.warn("There may be a newer Soloist, but it could not be downloaded. The present one stays.")
        version = box.commands.must("Soloist does not run on this device.", paths.SOLOIST, "--version").splitlines()
        if paths.SOLOIST.read_bytes() == before:
            return "ok, no newer one"
        box.new_soloist = True
        box.undo["soloist"] = before is not None  # the updater keeps the one before
        box.changed.append("Soloist: " + (version or ["new"])[0])


class Switch(Step):
    id, name = "switch", "Switch to the new version"

    def needed(self, box):
        todo = []
        if versions.linked(paths.CURRENT) != box.version.id:
            todo.append(f"use the version {box.title}")
        wanted = versions.saved_system_files(box.version.id)
        todo += [f"write {path}" for path in versions.changed_files(wanted)]
        todo += [f"remove {path}" for path in box.old_files if path not in wanted]
        if box.uid() is not None:
            todo += [f"{action} {name}" for name, action in services.problems(box, box.values)]
        return todo + [f"restart {name}" for name in sorted(self.restart(box, []))]

    @staticmethod
    def restart(box, changed_files):
        old = versions.folder(versions.linked(paths.CURRENT)) if versions.linked(paths.CURRENT) else None
        names = services.to_restart(old, versions.folder(box.version.id), changed_files, box.changed_settings)
        if box.new_soloist:
            names.add("soloist")
        if box.new_session or box.new_packages:
            names |= {services.SOUND, "soloist", "spotify-dac-radio"}
        return names

    def do(self, box):
        before = versions.linked(paths.CURRENT)
        restart = self.restart(box, versions.changed_files(versions.saved_system_files(box.version.id)))
        previous = versions.linked(paths.PREVIOUS) if before == box.version.id else before
        plan = box.start_switch(box.version.id, restart, previous, undo=box.undo, old_files=box.old_files)
        versions.switch(box, plan)
        if before != box.version.id:
            box.changed.append(f"version {box.title}: {box.version.subject}")


class Check(Step):
    id, name, always = "check", "Check that everything works", True

    def do(self, box):
        names = box.must_work(box.undo)
        services.check(box, names, after_change=box.switching)
        if not box.reboot and not services.sees_the_dac(box):
            box.warn("The DAC was not found. Is it switched on? It is used as soon as it is there.")


STEPS = (System, Backup, Packages, User, Settings, NewVersion, SystemFiles, BootConfig, Soloist, Switch, Check)
