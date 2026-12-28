"""Every path of an installed box, once."""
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
NOT_FOR_A_FILE = CONF / "not-for-a-file.json"  # the secrets that a downloaded backup leaves out; see settings.not_for_a_file()
CERTIFICATE, CERTIFICATE_KEY = CONF / "web/cert.pem", CONF / "web/key.pem"

STATE = real("/var/lib/spotify-dac")
RECORD = STATE / "code.update"            # the last installation, update or going back; the app shows it
CHECKED = STATE / "code.check"            # when GitHub last answered
SWITCHING = real("/var/lib/spotify-dac-setup/switching.json")  # there only while a version is being switched; not in STATE, which a restore replaces
UNDO = SWITCHING.with_name("undo.json")   # there only between the first change of a run and its switch: what was before
DOWNLOADING = SWITCHING.with_name("downloading")  # there only while git changes the project folder, which had no changes of its own
WIZARD = SWITCHING.with_name("wizard.json")   # there only until the box is set up in the app; see setup/state.py
RESTORING = real("/var/backups/spotify-dac/.restoring")  # there only while dac-backup puts a backup back
RUN = real("/run")
# what the web interface writes, as the user "soloist". Root must never write here, nor trust what is in it.
APP_STATE, APP_RUN = STATE / "app", RUN / "spotify-dac"
HELPER_SOCKET = RUN / "spotify-dac-helper/socket"
HOTSPOT_REQUEST = RUN / "spotify-dac-hotspot-request"  # written by nespi-power when the reset button was held
LEAVING = RUN / "spotify-dac-leaving"          # written by nespi-power when the switch of the case was used
ANSWERS = RUN / "spotify-dac-setup-answers.json"  # from the helper to "dac setup", which removes it: there may be passwords in it
RECORD_FALLBACK = RUN / "spotify-dac-code.update"   # when the disk is full
LOCK = RUN / "spotify-dac-setup.lock"
LOG = real("/var/log/spotify-dac-install.log")

OPT = real("/opt/spotify-dac")
VERSIONS = OPT / "versions"
CURRENT, PREVIOUS = OPT / "current", OPT / "previous"
SBIN = real("/usr/local/sbin")
UNITS = real("/etc/systemd/system")
SOLOIST = real("/usr/local/bin/soloist")
SOLOIST_USER = "soloist"


def boot_config():
    for path in (real("/boot/firmware/config.txt"), real("/boot/config.txt")):
        if path.is_file():
            return path
    return None
