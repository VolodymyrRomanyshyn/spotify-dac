"""Everything the player shows, in one answer: what plays on each source, and the shared volume.

The app asks for this every few seconds. One request instead of four matters on a Pi 3: every request
is a new TLS connection.
"""
from . import airplay, radio, spotify, volume
from .common import ApiError, feature_on


def _ask(handler, req):
    """The data of another handler, or None when its source does not answer."""
    try:
        return handler(req)[1]
    except ApiError:
        return None


def get_now(req):
    features = {name: feature_on(name) for name in ("spotify", "radio", "airplay")}
    return 200, {
        "features": features,
        "spotify": _ask(spotify.get_now, req) if features["spotify"] else None,
        "radio": _ask(radio.get_now, req) if features["radio"] else None,
        "airplay": _ask(airplay.get_airplay, req) if features["airplay"] else None,
        "volume": volume.effective_level(),
    }
