"""Login, sessions and the optional web password.

The password is off unless /etc/spotify-dac/web.json says otherwise:
    {"use_password": true, "password": "scrypt$<salt hex>$<hash hex>"}
"""
import hashlib
import hmac
import json
import secrets
import threading
import time

from .. import paths
from .common import ApiError

AUTH_FILE = paths.PASSWORD
COOKIE = "spotify_dac_session"
SESSION_SECONDS = 12 * 3600
_lock = threading.Lock()
_sessions = {}  # token -> (expiry in monotonic seconds, the hash of the password it was opened with)


def settings():
    """No file means no password. One that cannot be read or is damaged must not mean that: nobody gets in then."""
    try:
        found = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
        if isinstance(found, dict):
            return found
        problem = "not an object"
    except FileNotFoundError:
        return {"use_password": False}
    except (OSError, ValueError) as err:
        problem = err
    print(f"the password of the app cannot be read: {problem}", flush=True)
    return {"use_password": True, "broken": True}


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password, stored):
    try:
        scheme, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False  # a damaged stored hash fails the login; it must not crash the server
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return hmac.compare_digest(digest.hex(), digest_hex)


def _new_session(password):
    token = secrets.token_urlsafe(32)
    with _lock:
        now = time.monotonic()
        for key in [k for k, (expiry, _) in _sessions.items() if expiry < now]:
            del _sessions[key]
        _sessions[token] = now + SESSION_SECONDS, password
    return token


def _session_valid(token, password):
    """A new password ends every session of the old one."""
    with _lock:
        expiry, opened_with = _sessions.get(token) or (0, None)
        return expiry >= time.monotonic() and opened_with == password


def is_authorized(req):
    """True when no password is set, or the request carries a valid session cookie."""
    current = settings()
    return not current.get("use_password") or _session_valid(req.cookie(COOKIE), current.get("password"))


def login(req):
    current = settings()
    if not current.get("use_password"):
        return 200, {"password": False}
    if current.get("broken"):
        raise ApiError(503, "The password of the box cannot be read. Set a new one: sudo dac settings")
    password = req.json().get("password", "")
    if not isinstance(password, str) or not check_password(password, current.get("password", "")):
        time.sleep(1)  # slows down guessing
        raise ApiError(401, "Wrong password")
    token = _new_session(current["password"])
    cookie = f"{COOKIE}={token}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age={SESSION_SECONDS}"
    return 200, {"password": True}, {"Set-Cookie": cookie}


def logout(req):
    token = req.cookie(COOKIE)
    with _lock:
        _sessions.pop(token, None)
    expired = f"{COOKIE}=; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=0"
    return 200, {}, {"Set-Cookie": expired}
