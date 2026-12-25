"""What the routes of the web interface share: the request, and what they use from other modules."""
import json

from ..sources import FEATURE_KEYS, feature_on, installed  # noqa: F401  for the routes
from ..system import ApiError, run, systemctl  # noqa: F401

MAX_BODY = 16 * 1024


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
