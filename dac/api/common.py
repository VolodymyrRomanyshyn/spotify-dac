"""What the routes of the web interface share: the request, and what they use from other modules."""
import ipaddress
import json
import re
import socket
from urllib.parse import urlsplit

from ..sources import FEATURE_KEYS, feature_on, installed  # noqa: F401  for the routes
from ..system import ApiError, run  # noqa: F401

MAX_BODY = 16 * 1024
MAX_FILE_BODY = 1000 * 1024     # a downloaded backup, as base64. The helper takes 1 MB in one question
MAX_STATIONS_BODY = 256 * 1024  # 200 stations of the catalogs are about 130 KB


def as_text(value):
    """A value from the app as it is stored. "" is for what can be no setting; every rule refuses it."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or isinstance(value, float) and not value.is_integer():
        return ""
    return str(int(value))


def length_of(headers, most):
    """The length of the body of a request."""
    text = headers.get("Content-Length") or "0"
    if not re.fullmatch(r"[0-9]{1,12}", text) or headers.get("Transfer-Encoding"):
        raise ApiError(400, "the length of the body must be given")
    if int(text) > most:
        raise ApiError(413, "request body too large")
    return int(text)


def host_of(address):
    """The host in "host:port", or "" when it is none."""
    try:
        return urlsplit("//" + (address or "")).hostname or ""
    except ValueError:
        return ""


def check_origin(req):
    """A browser sends requests of every page it has open, also of a bad one, to any address. It says in "Origin" which page
    it was, for everything that can change something. ApiError(403) when that is not the app itself."""
    origin = req.headers.get("Origin")
    if origin is not None and origin.partition("://")[2].lower() != (req.headers.get("Host") or "").lower():
        raise ApiError(403, "This request came from another website")


def is_own_name(label):
    """The first part of a name. Also kitchen-2 for the box "kitchen": that is what it gets when another one is called kitchen too."""
    own = socket.gethostname().partition(".")[0].lower()
    return bool(own and re.fullmatch(rf"{re.escape(own)}(-[0-9]+)?", label))


def check_host(req):
    """A bad website can give its own name the address of this box, and is then "the app itself" for the browser. So the box
    answers only to its own name, with any ending (kitchen, kitchen.local, kitchen.fritz.box), and to its number."""
    host = host_of(req.headers.get("Host"))
    try:
        ipaddress.ip_address(host)
        return
    except ValueError:
        pass
    if host != "localhost" and not is_own_name(host.partition(".")[0]):
        raise ApiError(403, "Open the app with the name of the box, or with its number (its IP address)")


class Request:
    """The parts of a request the handlers need."""

    setup_page = False  # True for the setup page of the hotspot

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
