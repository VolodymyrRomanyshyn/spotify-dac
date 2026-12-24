"""Starts the real web server on a fake box: python3 launch.py <folder>. Prints the port, serves until it is stopped.

This file is the only part of the route tests that knows how the backend is built inside. When the backend is
rebuilt, this file changes and tests/contract.py does not: the app must keep getting the same answers.
"""
import glob
import json
import os
import pwd
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
BOX = Path(sys.argv[1]).resolve()

CONFIG = {"DEVICE_NAME": "Test box", "SPOTIFY_ENABLED": "yes", "RADIO_ENABLED": "yes", "AIRPLAY_ENABLED": "yes",
          "ACCENT_COLOR": "grey", "AUDIO_OUTPUT": "hat", "CASE": "nespi", "FAN_ENABLED": "no", "UPDATE_TRIGGER": "poweroff",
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
    "state/volume.json": '{"percent": 40}',
    "state/update.log": "2026-12-23T23:31:21Z [dac-update:poweroff] Soloist build is 0d old -> skip\n",
    "proc/asound/cards": " 0 [IQaudIODAC     ]: IQaudIODAC - IQaudIODAC\n                      IQaudIODAC\n",
    "proc/asound/card0/pcm0p/sub0/status": "state: RUNNING\n",
    "proc/asound/card0/pcm0p/sub0/hw_params": "access: MMAP_INTERLEAVED\nrate: 44100 (44100/1)\n",
    "proc/stat": "cpu  100 0 100 800 0 0 0 0 0 0\n",
    "proc/net/dev": "Inter-|\n face |\n wlan0: 1000 1 0 0 0 0 0 0 2000 1 0 0 0 0 0 0\n",
    "proc/uptime": "3600.5 7000.0\n",
}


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
    for name, text in {"web/server.py": "import sys; sys.exit(0)\n", "radio/list": "1"}.items():
        (github / name).parent.mkdir(parents=True, exist_ok=True)
        (github / name).write_text(text, encoding="utf-8")
    git(github, "init", "-q")
    git(github, "checkout", "-q", "-b", "main")
    git(github, "add", "-A")
    git(github, "commit", "-q", "-m", "first")
    git(BOX, "clone", "-q", str(github), str(BOX / "clone"))
    git(github, "commit", "-q", "--allow-empty", "-m", "a newer version")
    # two installed versions: the commit of the clone, and one before it
    commit = subprocess.run(["git", "-C", str(BOX / "clone"), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    (BOX / "etc/spotify-dac").symlink_to(".")
    for link, version in (("current", commit), ("previous", "0123456789abcdef")):
        folder = BOX / "opt/spotify-dac/versions" / version[:12]
        folder.mkdir(parents=True)
        (folder / "version.json").write_text(json.dumps({"id": version[:12], "commit": version, "subject": link}))
        (BOX / "opt/spotify-dac" / link).symlink_to(folder)


make_box()
os.environ.update(FAKEBOX=str(BOX), SPOTIFY_DAC_ROOT=str(BOX), PATH=f"{HERE / 'bin'}{os.pathsep}{os.environ['PATH']}",
                  SPOTIFY_DAC_CONFIG=str(BOX / "etc/config"), SPOTIFY_DAC_SECRET=str(BOX / "etc/soloist.env"),
                  SPOTIFY_DAC_RADIO=str(BOX / "etc/radio.json"), SPOTIFY_DAC_RADIO_STATE=str(BOX / "run-radio.json"),
                  SPOTIFY_DAC_VOLUME=str(BOX / "state/volume.json"), SPOTIFY_DAC_START_LEVEL=str(BOX / "run-level.env"),
                  SPOTIFY_DAC_BOOT_MARK=str(BOX / "run-started"))
(BOX / "run-started").touch()  # not the first start after a boot: the stored level is kept

sys.dont_write_bytecode = True
sys.path.insert(0, str(PROJECT))
from dac import server  # noqa: E402
from dac.api import auth, common, radio, soloist, status, update, volume, wifi  # noqa: E402

me = pwd.getpwuid(os.getuid())
pwd.getpwnam = lambda name: me  # the user "soloist" of the box
common.INSTALLED_CHECKS.update(dict.fromkeys(common.INSTALLED_CHECKS, lambda: True))
auth.AUTH_FILE = BOX / "etc/web.json"
soloist.UPDATER = str(HERE / "bin/dac-update")
soloist.CHECK_FILE, soloist.RESULT_FILE = BOX / "state/soloist.check", BOX / "state/soloist.update"
soloist.installed_version = lambda: "soloist 2.1.1.8 build 1798027372 (20261223) (test)"
update._start = lambda command: update.record.write({"state": "installed", "at": 1, "reason": None, "from": None, "to": None})
wifi.HOTSPOT_PASSWORD_FILE = str(BOX / "etc/hotspot.env")
wifi.HOTSPOT_REQUEST_FILE = str(BOX / "run-hotspot")
wifi.DNS_CAPTIVE_CONF = str(BOX / "etc/dns/captive.conf")
read_password = wifi.read_hotspot_password
wifi.read_hotspot_password = lambda path=None: read_password(path or wifi.HOTSPOT_PASSWORD_FILE)
status.UPDATE_LOG = BOX / "state/update.log"


class ProcPath(type(Path())):
    """A path of status.py: /proc is a folder of the fake box."""
    def __new__(cls, name):
        name = str(name)
        return Path(str(BOX) + name if name.startswith("/proc/") else name)


class ProcGlob:
    glob = staticmethod(lambda pattern: glob.glob(str(BOX) + pattern))


class QuickTime:
    """The time of radio.py, without the seconds it gives mpv to fail."""
    monotonic, strftime = staticmethod(radio.time.monotonic), staticmethod(radio.time.strftime)
    sleep = staticmethod(lambda seconds: threading.Event().wait(seconds / 40))


status.Path, status.glob, radio.time = ProcPath, ProcGlob, QuickTime
threading.Thread(target=volume.watch_starts, daemon=True).start()
signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(0))  # so that "finally" runs
httpd = server.WebServer(("127.0.0.1", 0), server.Handler)
print(httpd.server_address[1], flush=True)
try:
    httpd.serve_forever()
finally:
    shutil.rmtree(BOX, ignore_errors=True)
