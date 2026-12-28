"""Starts the real web server on a fake box: python3 launch.py <folder> [new]. Prints the port, serves until it is stopped.

With "new" it is a box from the image that nobody has set up. Its setup only looks real: it takes a few seconds, and with a card on the
pins the box is away for a moment, as in a restart. With the name "Fail" it does not work. To look at the pages (web/static/setup.js).

This file is the only part of the route tests that knows how the backend is built inside. When the backend is
rebuilt, this file changes and tests/contract.py does not: the app must keep getting the same answers.
"""
import io
import json
import os
import pwd
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
BOX = Path(sys.argv[1]).resolve()

CONFIG = {"DEVICE_NAME": "Test box", "SPOTIFY_ENABLED": "yes", "RADIO_ENABLED": "yes", "AIRPLAY_ENABLED": "yes",
          "ACCENT_COLOR": "grey", "AUDIO_OUTPUT": "hat", "AUDIO_HAT_OVERLAY": "iqaudio-dacplus", "CASE": "nespi", "FAN_ENABLED": "no", "UPDATE_TRIGGER": "poweroff",
          "SOLOIST_UPDATE_AFTER_DAYS": "7", "APT_UPGRADE_AFTER_DAYS": "30", "DEFAULT_VOLUME": "25", "HOTSPOT_ENABLED": "yes",
          "POWER_PIN": "17", "RESET_PIN": "27", "LED_PIN": "14", "POWER_EN_PIN": "4", "FAN_PIN": "22",
          "SOURCE_DIR": str(BOX / "clone")}
FILES = {
    "etc/config": "".join(f'{key}="{value}"\n' for key, value in CONFIG.items()),
    "etc/soloist.env": 'SOLOIST_API_KEY="test-key-1"\n',
    "etc/hotspot.env": 'HOTSPOT_PASSWORD="hot-spot-pass"\n',
    "etc/web.json": json.dumps({"use_password": False}),
    "etc/radio.json": json.dumps([{"id": "rock", "name": "Rock", "url": "https://example.com/rock.mp3", "genre": "Rock",
                                   "logo": "/logos/rmf.png", "fallback": ["https://example.org/rock"]}]),
    "var/lib/spotify-dac/app/volume.json": '{"percent": 40}',
    "var/log/spotify-dac-update.log": "2026-12-23T23:31:21Z [dac-update:poweroff] Soloist build is 0d old -> skip\n",
    "proc/asound/cards": " 0 [IQaudIODAC     ]: IQaudIODAC - IQaudIODAC\n                      IQaudIODAC\n",
    "proc/asound/card0/pcm0p/sub0/status": "state: RUNNING\n",
    "proc/asound/card0/pcm0p/sub0/hw_params": "access: MMAP_INTERLEAVED\nformat: S32_LE\nsubformat: STD\nchannels: 2\nrate: 44100 (44100/1)\n",
    "proc/device-tree/hat/product": "Pi-DAC PRO\0",
    "proc/device-tree/hat/vendor": "IQaudIO Limited www.iqaudio.com\0",
    "proc/stat": "cpu  100 0 100 800 0 0 0 0 0 0\n",
    "proc/net/dev": "Inter-|\n face |\n wlan0: 1000 1 0 0 0 0 0 0 2000 1 0 0 0 0 0 0\n",
    "proc/uptime": "3600.5 7000.0\n",
}

NOTES = """# What is new

## Unreleased

## 1.2.0 (2027-01-10)

- The radio starts faster.
- Wi-Fi: a network with <b>odd</b> signs in its name
  can be saved.

## 1.1.0
- The first one.
"""


NEW = "new" in sys.argv[2:]
if NEW:
    CONFIG.update(DEVICE_NAME="music-box", SPOTIFY_ENABLED="no", AUDIO_OUTPUT="usb", AUDIO_HAT_OVERLAY="", CASE="none", UPDATE_TRIGGER="boot", HOTSPOT_ENABLED="no", ACCENT_COLOR="blue",
                  POWER_PIN="3", RESET_PIN="2", FAN_PIN="21")
    FILES.update({"etc/config": "".join(f'{key}="{value}"\n' for key, value in CONFIG.items()), "etc/soloist.env": 'SOLOIST_API_KEY=""\n',
                  "var/lib/spotify-dac-setup/wizard.json": '{"state": "new"}', "proc/sys/kernel/random/boot_id": "boot-1\n"})
    del FILES["etc/hotspot.env"]


def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                    "-C", str(folder), *args], check=True, capture_output=True)


def make_box():
    for name, text in FILES.items():
        path = BOX / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    # a clone that is one commit behind its "GitHub"
    github = BOX / "github"
    for name, text in {"web/server.py": "import sys; sys.exit(0)\n", "radio/list": "1", "VERSION": "1.1.0\n", "CHANGELOG.md": NOTES.partition("## 1.2.0")[0] + "## 1.1.0\n- The first one.\n"}.items():
        (github / name).parent.mkdir(parents=True, exist_ok=True)
        (github / name).write_text(text, encoding="utf-8")
    git(github, "init", "-q")
    git(github, "checkout", "-q", "-b", "main")
    git(github, "add", "-A")
    git(github, "commit", "-q", "-m", "first")
    git(BOX, "clone", "-q", str(github), str(BOX / "clone"))
    # the clone names an address on the internet, and git takes the folder for it
    git(BOX / "clone", "config", "remote.origin.url", "https://github.com/example/spotify-dac.git")
    git(BOX / "clone", "config", f"url.{github}.insteadOf", "https://github.com/example/spotify-dac.git")
    (github / "VERSION").write_text("1.2.0\n", encoding="utf-8")
    (github / "CHANGELOG.md").write_text(NOTES, encoding="utf-8")
    git(github, "commit", "-q", "-am", "a newer version")
    # two installed versions: the commit of the clone, and one before it
    commit = subprocess.run(["git", "-C", str(BOX / "clone"), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    (BOX / "etc/spotify-dac").symlink_to(".")
    for link, version in (("current", commit), ("previous", "0123456789abcdef")):
        folder = BOX / "opt/spotify-dac/versions" / version[:12]
        folder.mkdir(parents=True)
        (folder / "version.json").write_text(json.dumps({"id": version[:12], "commit": version, "subject": link}))
        if link == "current":  # the one before is from the time without numbers
            for name in ("VERSION", "CHANGELOG.md"):
                shutil.copy(BOX / "clone" / name, folder / name)
        (BOX / "opt/spotify-dac" / link).symlink_to(folder)


make_box()
session = BOX / "run/user" / str(os.getuid())  # where the user "soloist" has the socket of mpv
session.mkdir(parents=True)
saved = BOX / "var/backups/spotify-dac/20270110-120000-auto.tar.gz"
saved.parent.mkdir(parents=True)
with tarfile.open(saved, "w:gz") as tar:
    manifest = {"version": 1, "host": "box", "at": 1799582400, "before": "sound card, name", "absent": [], "units": {}}
    for name, text in {"manifest.json": json.dumps(manifest), "etc/spotify-dac/config": 'DEVICE_NAME="Old name"\nRADIO_ENABLED="yes"\n'}.items():
        info = tarfile.TarInfo(name)
        info.size = len(text)
        tar.addfile(info, io.BytesIO(text.encode()))
os.environ.update(FAKEBOX=str(BOX), SPOTIFY_DAC_ROOT=str(BOX), PATH=f"{HERE / 'bin'}{os.pathsep}{os.environ['PATH']}",
                  SPOTIFY_DAC_SECONDS="0.01")
(BOX / "run/spotify-dac").mkdir()
(BOX / "run/spotify-dac/started").touch()  # not the first start after a boot: the stored level is kept

sys.dont_write_bytecode = True
sys.path[:0] = [str(PROJECT), str(HERE.parent)]
import fakes  # noqa: E402
fakes.scrypt_for_a_mac()
from dac import server  # noqa: E402
from dac import network, paths, soloist, sources, updates  # noqa: E402
from dac.api import status  # noqa: E402
from dac.helper import server as helper  # noqa: E402
from dac.setup import state  # noqa: E402
from dac.setup.box import Box  # noqa: E402
from dac.setup.steps import Settings  # noqa: E402

port_line, sys.stdout = sys.stdout, sys.stderr  # the first line is the port, whatever the server says before
me = pwd.getpwuid(os.getuid())
pwd.getpwnam = lambda name: me  # the user "soloist" of the box
sources.INSTALLED_CHECKS.update(dict.fromkeys(sources.INSTALLED_CHECKS, lambda: True))
soloist.UPDATER = str(HERE / "bin/dac-update")
soloist.CHECK_FILE, soloist.RESULT_FILE = BOX / "state/soloist.check", BOX / "state/soloist.update"
soloist.installed_version = lambda: "soloist 2.1.1.8 build 1798027372 (20261223) (test)"
updates._start = lambda command: updates.record.write({"state": "installed", "at": 1, "reason": None, "from": None, "to": None})


def set_up():
    """What "dac setup" does, without a box."""
    asked = json.loads(paths.ANSWERS.read_text())
    paths.ANSWERS.unlink()
    given, last = asked["answers"], updates.record.read()

    def tell(**changes):
        updates.record.write({**last, **changes, "at": int(time.time())})
    for stage in ("system", "backup", "settings", "files", "boot", *(["soloist"] if given.get("SPOTIFY_ENABLED") == "yes" else []), "switch"):
        tell(stage=stage)
        time.sleep(0.8)
    if given.get("DEVICE_NAME") == "Fail":
        return tell(state="failed", stage=None, reason="The power switch of the case does not start. The box went back to the settings before, and everything works again.")
    config, before = server.config.settings, server.config.settings.current()
    config.write({key: value for key, value in given.items() if key in config.SETTINGS})
    config.write({"DAC_SINK_PATTERN": config.current()["DAC_SINK_PATTERN"]})
    if given.get("SOLOIST_API_KEY"):
        config.write_api_key(given["SOLOIST_API_KEY"])
    if given.get("HOTSPOT_PASSWORD"):
        config.write_hotspot_password(given["HOTSPOT_PASSWORD"])
    box = Box(None, given)
    box.password_file = asked.get("password")
    if asked.get("stations") is not None:
        server.setup.stations.save(asked["stations"])
    asking = Settings.password_text(box)
    if asking:
        paths.PASSWORD.write_text(asking)
    if state.read() == state.NEW:
        state.write(state.LISTEN)
    tell(state="installed", stage=None, restart_box="boot-1" if before["AUDIO_OUTPUT"] != given.get("AUDIO_OUTPUT") else None)
    if before["AUDIO_OUTPUT"] != given.get("AUDIO_OUTPUT"):
        time.sleep(2)
        answer, server.Handler._dispatch = server.Handler._dispatch, lambda handler, method: handler.connection.close()
        time.sleep(4)
        (BOX / "proc/sys/kernel/random/boot_id").write_text("boot-2\n")
        server.Handler._dispatch = answer


if NEW:
    updates._start = lambda command: threading.Thread(target=set_up, daemon=True).start()
    updates.record.locked = lambda: False
network.DNS_CAPTIVE_CONF = str(BOX / "etc/dns/captive.conf")
status.UPDATE_LOG = BOX / "var/log/spotify-dac-update.log"


class ProcPath(type(Path())):
    """A path of status.py: /proc is a folder of the fake box."""
    def __new__(cls, name):
        name = str(name)
        return Path(str(BOX) + name if name.startswith("/proc/") else name)


status.Path = ProcPath
(BOX / "state").mkdir()
phone = fakes.Soloist(status="playing", active=True)
mpv = fakes.Mpv(session)
mpv.plays = lambda url: True
settings = BOX / "etc/config"
settings.write_text(settings.read_text() + f'SOLOIST_WS_PORT="{phone.port}"\n')
asked = helper.Server(str(helper.paths.HELPER_SOCKET), helper.Handler)  # the helper runs here too, behind its real socket
threading.Thread(target=asked.serve_forever, daemon=True).start()
httpd = server.WebServer(("127.0.0.1", 0), server.Handler)
server.player.start()  # the first answers come from Soloist, not from a player that is still connecting
fakes.until(lambda: server.player.spotify.volume == server.player.level.percent and server.player.sound.plays() is not None)
server.player.start = lambda: None
print(httpd.server_address[1], file=port_line, flush=True)
try:
    server.serve(httpd)
finally:
    shutil.rmtree(BOX, ignore_errors=True)
