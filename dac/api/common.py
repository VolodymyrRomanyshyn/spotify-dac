"""Shared helpers for the web API: errors, requests and commands."""
import json
import shutil
import subprocess
from pathlib import Path

from .. import settings

SOLOIST_CTL = ["soloist", "ctl", "-w", "127.0.0.1:9090"]
SOLOIST_USER = "soloist"
MAX_BODY = 16 * 1024


class ApiError(Exception):
    """An error with an HTTP status code. The message is shown to the user."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class Request:
    """The parts of a request the handlers need."""

    def __init__(self, method, path, headers, body):
        self.method = method
        self.path = path
        self.headers = headers
        self.body = body

    def json(self):
        """The request body as a JSON object, or an ApiError(400)."""
        if not self.body:
            return {}
        try:
            value = json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "body must be JSON")
        if not isinstance(value, dict):
            raise ApiError(400, "body must be a JSON object")
        return value

    def cookie(self, name):
        for part in self.headers.get("Cookie", "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value
        return None


def run(args, timeout=10):
    """Run a command with an argument list (never a shell). Returns (returncode, stdout, stderr)."""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        raise ApiError(503, f"{args[0]} is not installed")
    except subprocess.TimeoutExpired:
        raise ApiError(504, f"{args[0]} did not answer in {timeout} s")
    return done.returncode, done.stdout, done.stderr


def systemctl(*args, timeout=60):
    """Runs systemctl. Returns (True, "") on success, or (False, what systemctl said)."""
    rc, out, err = run(["systemctl", *args], timeout=timeout)
    return rc == 0, (err or out).strip() or f"exit code {rc}"


FEATURE_KEYS = {"spotify": "SPOTIFY_ENABLED", "radio": "RADIO_ENABLED", "airplay": "AIRPLAY_ENABLED"}


# A source is only offered when the installer put its parts on this device.
INSTALLED_CHECKS = {
    "spotify": lambda: Path("/usr/local/bin/soloist").exists() and Path("/etc/systemd/system/soloist.service").exists(),
    "radio": lambda: shutil.which("mpv") is not None,
    "airplay": lambda: shutil.which("shairport-sync") is not None and Path("/etc/systemd/system/spotify-dac-airplay.service").exists(),
}


def installed(name):
    """Whether the installer put this source's parts on the device."""
    return INSTALLED_CHECKS[name]()


def feature_on(name):
    """Whether a source is installed and turned on."""
    return installed(name) and settings.is_on(FEATURE_KEYS[name])
