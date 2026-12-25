"""Every path of an installed box, once. The setup and the settings use this list; the rest of the web interface follows."""
import os
from pathlib import Path

ROOT = Path(os.environ.get("SPOTIFY_DAC_ROOT", "/"))  # another folder in the tests


def real(path):
    return ROOT / str(path).lstrip("/")


CONF = real("/etc/spotify-dac")
CONFIG = CONF / "config"
API_KEY = CONF / "soloist.env"
HOTSPOT = CONF / "hotspot.env"
PASSWORD = CONF / "web.json"
STATIONS = CONF / "radio.json"
CERTIFICATE, CERTIFICATE_KEY = CONF / "web/cert.pem", CONF / "web/key.pem"

STATE = real("/var/lib/spotify-dac")
RECORD = STATE / "code.update"            # the last installation, update or going back; the app shows it
CHECKED = STATE / "code.check"            # when GitHub last answered
SWITCHING = real("/var/lib/spotify-dac-setup/switching.json")  # there only while a version is being switched; not in STATE, which a restore replaces
UNDO = SWITCHING.with_name("undo.json")   # there only between the first change of a run and its switch: what was before
RESTORING = real("/var/backups/spotify-dac/.restoring")  # there only while dac-backup puts a backup back
RUN = real("/run")
RECORD_FALLBACK = RUN / "spotify-dac-code.update"   # when the disk is full
LOCK = RUN / "spotify-dac-setup.lock"
LOG = real("/var/log/spotify-dac-install.log")

OPT = real("/opt/spotify-dac")
VERSIONS = OPT / "versions"
CURRENT, PREVIOUS = OPT / "current", OPT / "previous"
PREVIOUS_BACKUP = OPT / "previous-backup"  # the box before it had versions: the name of its backup
SBIN = real("/usr/local/sbin")
UNITS = real("/etc/systemd/system")
SOLOIST = real("/usr/local/bin/soloist")
SOLOIST_USER = "soloist"


def boot_config():
    for path in (real("/boot/firmware/config.txt"), real("/boot/config.txt")):
        if path.is_file():
            return path
    return None
