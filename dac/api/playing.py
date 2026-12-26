"""The routes of the player: what plays, Spotify, the stations, AirPlay and the volume. The work is done in dac/player.py."""
import json

from .. import helper, settings, stations
from ..player import player
from ..sources.spotify import URI
from .common import ApiError

CONTROLS = {"play", "pause", "next", "prev", "seek"}


def get_now(req):
    """Everything the player shows, in one answer: the app asks for it every few seconds."""
    return 200, player.now()


def get_queue(req):
    return 200, {"songs": player.spotify.queue()}


def post_jump(req):
    """Play a song of the queue, given by its uid."""
    uid = req.json().get("uid")
    if not isinstance(uid, str) or not uid:
        raise ApiError(400, "uid must be the uid of a song in the queue")
    return 200, {"uid": uid} if player.spotify.jump(uid) else {"uid": uid, "ended": True}


def post_control(req):
    body = req.json()
    action, position, uri = body.get("action"), body.get("position_ms"), body.get("uri")
    if action not in CONTROLS:
        raise ApiError(400, "action must be one of: " + ", ".join(sorted(CONTROLS)))
    if action == "seek" and (isinstance(position, bool) or not isinstance(position, int) or position < 0):
        raise ApiError(400, "position_ms must be a whole number of milliseconds")
    if action == "play" and uri and not (isinstance(uri, str) and URI.fullmatch(uri)):
        raise ApiError(400, "uri must look like spotify:track:<id>")
    player.spotify.control(action, position, uri)
    return 200, {"action": action}


def get_stations(req):
    return 200, {"stations": stations.load(), "playing": player.radio.now()["playing"]}


def put_stations(req):
    try:
        items = json.loads(req.body.decode("utf-8") or "[]")
    except ValueError:
        raise ApiError(400, "body must be a JSON list of stations")
    return 200, {"stations": helper.call("save_stations", items=items)}


def get_catalog(req):
    """?q=text matches name or description."""
    return 200, {"results": stations.search(req.query.get("q") or "")}


def post_play(req):
    station_id = req.json().get("id")
    if not isinstance(station_id, str):
        raise ApiError(400, "id is required")
    playing, address = player.play_station(stations.find(station_id))
    return 200, {"playing": playing, "address": address}


def post_stop(req):
    player.stop_radio()
    return 200, {"playing": None}


def post_airplay(req):
    on = req.json().get("on")
    if not isinstance(on, bool):
        raise ApiError(400, "on must be true or false")
    if on and not settings.is_on("AIRPLAY_ENABLED"):
        raise ApiError(409, "AirPlay is not allowed: turn it on in Settings first")
    player.turn_airplay(on)
    return 200, {"active": player.airplay.active}


def post_volume(req):
    value = req.json().get("percent")
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        raise ApiError(400, "percent must be a whole number from 0 to 100")
    return 200, {"percent": value, "spotify_applied": player.set_volume(value)}
