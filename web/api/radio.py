"""Internet radio: station list, playback with mpv on the DAC sink, and what is playing.

mpv runs as the `soloist` user, because the PipeWire session that reaches the DAC belongs to that
user. Only one source plays at a time: starting a station pauses Spotify first.
"""
import json
import os
import pwd
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import urlsplit

from . import airplay, spotify
from .common import systemctl, SOLOIST_CTL, SOLOIST_USER, ApiError, feature_on, run

AIRPLAY_UNIT = "spotify-dac-airplay.service"

STATIONS_FILE = Path(os.environ.get("SPOTIFY_DAC_RADIO", "/etc/spotify-dac/radio.json"))
DEFAULT_STATIONS = Path(__file__).resolve().parents[2] / "radio" / "stations.default.json"
STATE_FILE = Path(os.environ.get("SPOTIFY_DAC_RADIO_STATE", "/run/spotify-dac-radio.json"))
# mpv runs as the soloist user, so its control socket lives in that user's runtime folder
_lock = threading.Lock()
# The station the user chose, while it should be playing. Cleared when the user, Spotify or AirPlay stops it.
_wanted = None
# The Popen of the running station. Kept so that an mpv which has exited is noticed (poll() reaps it);
# os.kill alone reports an exited child as alive until it is reaped.
_playing_proc = None
RECONNECT_TRIES = 6  # attempts after the stream drops, before the radio gives up
RECONNECT_WAIT = 15  # seconds between attempts
RECONNECT_STEADY = 120  # a station that played this long has recovered: the next drop gets all tries again


def _mpv_socket():
    """mpv runs as the soloist user, so its control socket lives in that user's runtime folder.
    Looked up when it is needed, so this module imports on any machine."""
    try:
        uid = pwd.getpwnam(SOLOIST_USER).pw_uid
    except KeyError:
        return Path("/run/user/none/spotify-dac-mpv.sock")  # no soloist user: nothing can be playing
    return Path(f"/run/user/{uid}/spotify-dac-mpv.sock")


def load_stations():
    path = STATIONS_FILE if STATIONS_FILE.exists() else DEFAULT_STATIONS
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ApiError(500, f"station list is unreadable: {path}")


def _station(station_id):
    for station in load_stations():
        if station.get("id") == station_id:
            return station
    raise ApiError(404, "no station with that id")


def _current():
    """The playing station and its mpv pid, or None. Removes a stale state file."""
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        proc = _playing_proc
        if proc is not None and proc.pid == state["pid"]:
            if proc.poll() is not None:  # mpv has exited (poll() also reaps it)
                raise ValueError("mpv exited")
        else:
            os.kill(state["pid"], 0)
        return state
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        if _wanted is None:  # while the station should play, the file is kept: it says where a drop reconnects
            STATE_FILE.unlink(missing_ok=True)
        return None


def _radio_active():
    """True while a station plays or is waiting to reconnect after a drop (then _current() is None)."""
    return _current() is not None or _wanted is not None


def _stop_current():
    global _wanted, _playing_proc
    # asked first: without _playing_proc, the number of an mpv that ended could by now belong to another process
    state = _current()
    _wanted = None  # stopped on purpose (by the user, Spotify or AirPlay): no reconnecting
    _playing_proc = None
    if state:
        try:
            os.killpg(state["pid"], signal.SIGTERM)
        except OSError:
            pass
    STATE_FILE.unlink(missing_ok=True)
    _mpv_socket().unlink(missing_ok=True)


def _airplay_pause():
    """Radio takes the DAC: the AirPlay receiver stops (the phone sees it as gone)."""
    ok, detail = systemctl("stop", AIRPLAY_UNIT, timeout=30)
    if not ok:
        print(f"AirPlay did not stop when radio started: {detail}", flush=True)


def stop_playback():
    """Stops the radio if it plays or waits to reconnect. Used when radio is turned off in Settings, and by AirPlay."""
    with _lock:
        if _radio_active():
            _stop_current()
            return True
    return False


def _mpv_property(name):
    """Read one property from the running mpv over its IPC socket. None when not available."""
    if not _mpv_socket().exists():
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(str(_mpv_socket()))
            sock.sendall(json.dumps({"command": ["get_property", name]}).encode() + b"\n")
            reply = sock.makefile("rb").readline()
        answer = json.loads(reply)
        return answer.get("data") if answer.get("error") == "success" else None
    except (OSError, ValueError):
        return None


def _mpv_set_volume(percent):
    """Set mpv's volume over its IPC socket. Returns False when mpv is not reachable."""
    if not _mpv_socket().exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(str(_mpv_socket()))
            sock.sendall(json.dumps({"command": ["set_property", "volume", percent]}).encode() + b"\n")
            return json.loads(sock.makefile("rb").readline()).get("error") == "success"
    except (OSError, ValueError):
        return False


def _mpv_get_volume():
    value = _mpv_property("volume")
    return int(round(value)) if isinstance(value, (int, float)) else None


def apply_to_radio(percent):
    """Apply the shared level to the playing station, if one is playing."""
    if _current():
        return _mpv_set_volume(percent)
    return False


def _soloist_user():
    try:
        pwd.getpwnam(SOLOIST_USER)
    except KeyError:
        raise ApiError(503, f"user '{SOLOIST_USER}' does not exist; the installer creates it")
    return pwd.getpwnam(SOLOIST_USER)


def _chosen():
    """The id of the station that plays or waits to reconnect, or None."""
    wanted = _wanted
    state = _current() or wanted
    return state["station"] if state else None


def get_stations(req):
    return 200, {"stations": load_stations(), "playing": _chosen()}


def get_now(req):
    wanted = _wanted
    state = _current()
    if state:
        return 200, {"playing": state["station"], "title": _mpv_property("media-title"), "reconnecting": False}
    if wanted:  # dropped and tried again soon: shown as this station, so that it can be stopped
        return 200, {"playing": wanted["station"], "title": None, "reconnecting": True}
    return 200, {"playing": None, "title": None, "reconnecting": False}


def _start_mpv(mpv, url, user, level):
    env = f"XDG_RUNTIME_DIR=/run/user/{user.pw_uid}"
    # WirePlumber restores a new stream's volume by its role, and Spotify's stream has the same role (Music): mpv would
    # start turned down a second time, by Spotify's last level, and keep that whatever the slider does
    own_level = "PIPEWIRE_PROPS={ state.restore-props = false }"
    # the shared level is given at start, so the stream never plays at mpv's default volume
    argv = ["runuser", "-u", SOLOIST_USER, "--", "env", env, own_level, mpv, "--no-video", "--really-quiet",
            "--ao=pipewire", f"--volume={level}", f"--input-ipc-server={_mpv_socket()}", url]
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)


def post_play(req):
    global _wanted, _playing_proc
    station_id = req.json().get("id")
    if not isinstance(station_id, str):
        raise ApiError(400, "id is required")
    station = _station(station_id)
    addresses = [station.get("url", "")] + list(station.get("fallback") or [])
    addresses = [u for u in addresses if isinstance(u, str) and urlsplit(u).scheme in ("http", "https")]
    if not addresses:
        raise ApiError(400, "station has no http:// or https:// address")
    mpv = shutil.which("mpv")
    if not mpv:
        raise ApiError(503, "mpv is not installed; the installer adds it with the radio feature")
    user = _soloist_user()
    spotify.end_jump()
    with _lock:
        _stop_current()
        run(SOLOIST_CTL + ["pause"])  # ignore the answer: Spotify may already be paused
        _airplay_pause()
        played = None
        from .volume import effective_level
        level = effective_level()  # a station starts at the shared level (the one set on Spotify or the radio)
        for url in addresses:
            proc = _start_mpv(mpv, url, user, level)
            time.sleep(4)  # mpv exits quickly when the address does not answer
            if proc.poll() is None:
                played = (proc, url)
                break
        if played is None:
            raise ApiError(502, "no address of this station answers; try again later")
        proc, url = played
        _playing_proc = proc
        # before the file: a page that reads the file half-written must not remove it as stale
        _wanted = {"station": station_id, "addresses": addresses, "tries": 0, "next": 0.0}
        STATE_FILE.write_text(json.dumps({"pid": proc.pid, "station": station_id, "url": url, "addresses": addresses}),
                              encoding="utf-8")
    for _ in range(20):  # mpv opens its socket a moment after it starts
        if _mpv_set_volume(effective_level()):
            break
        time.sleep(0.25)
    return 200, {"playing": station_id, "address": url}


def post_stop(req):
    with _lock:
        _stop_current()
    return 200, {"playing": None}


def _spotify_playing():
    """True while Soloist reports playback (also when started from the Spotify app on a phone)."""
    rc, out, _ = run(SOLOIST_CTL + ["now", "--json"], timeout=5)
    return rc == 0 and '"status":"playing"' in out.replace(" ", "")


def failback_action(wanted, now, alive):
    """What the watcher does this tick for the station the user chose. Returns (action, address):
    ("none", None) nothing to do, ("wait", None) before the next try, ("try", address) or ("give_up", None)."""
    if wanted is None or alive:
        return "none", None
    if now < wanted["next"]:
        return "wait", None
    if wanted["tries"] >= RECONNECT_TRIES:
        return "give_up", None
    addresses = wanted["addresses"]
    return "try", addresses[wanted["tries"] % len(addresses)]


def restore_wanted():
    """After a restart of this service (which ends mpv too) the state file still says what should be playing: it is
    removed on every stop. Called once, before the first request: a page asking what plays removes a stale file."""
    global _wanted
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    addresses = state.get("addresses")
    if isinstance(addresses, list) and addresses and isinstance(state.get("station"), str):
        _wanted = {"station": state["station"], "addresses": addresses, "tries": 0, "next": 0.0}


def _may_reconnect():
    """False when the radio was turned off, or another source took the DAC while the station was silent."""
    if not feature_on("radio"):
        return False
    try:
        return not ((feature_on("spotify") and _spotify_playing()) or (feature_on("airplay") and airplay.playing()))
    except ApiError:  # no answer: nothing is known to play
        return True


def _reconnect_tick():
    """The stream stopped without the user stopping it: start the station again, trying its addresses in turn."""
    global _wanted, _playing_proc
    from .volume import effective_level
    with _lock:
        if _wanted is not None and not STATE_FILE.exists():
            # the state file was removed from outside (the power script): stopped on purpose, not a drop
            _wanted = None
        alive = _current() is not None
        if alive and _wanted and _wanted["tries"] and time.monotonic() - _wanted.get("since", 0.0) >= RECONNECT_STEADY:
            _wanted["tries"] = 0
        action, url = failback_action(_wanted, time.monotonic(), alive)
        if action == "none" or action == "wait":
            return
        station = _wanted["station"]
        if action == "give_up":
            print(f"radio gave up on {station} after {RECONNECT_TRIES} tries", flush=True)
            _stop_current()
            return
        if not _may_reconnect():
            print(f"radio: {station} is not started again: the radio is off or another source plays", flush=True)
            _stop_current()
            return
        mpv = shutil.which("mpv")
        if not mpv:
            print("radio gave up: mpv is not installed", flush=True)
            _stop_current()
            return
        try:
            user = _soloist_user()
        except ApiError as err:  # not a try at the stream: wait and check again
            _wanted["next"] = time.monotonic() + RECONNECT_WAIT
            print(f"radio: cannot reconnect {station}: {err}", flush=True)
            return
        _wanted["tries"] += 1
        print(f"radio dropped: {station} reconnecting to {url} (try {_wanted['tries']})", flush=True)
        _mpv_socket().unlink(missing_ok=True)  # a socket left by the mpv that stopped
        proc = _start_mpv(mpv, url, user, effective_level())
        time.sleep(4)  # as at the start: mpv exits quickly when the address does not answer
        if proc.poll() is None and not STATE_FILE.exists():  # the power script stopped the radio in these seconds
            os.killpg(proc.pid, signal.SIGTERM)
            _stop_current()
        elif proc.poll() is None:
            _playing_proc = proc
            STATE_FILE.write_text(json.dumps({"pid": proc.pid, "station": station, "url": url,
                                              "addresses": _wanted["addresses"]}), encoding="utf-8")
            # the tries count on until the stream is steady: one that drops again at once must not go on forever
            _wanted["since"] = time.monotonic()
            _wanted["next"] = _wanted["since"] + RECONNECT_WAIT
            print(f"radio back on {station} at {url}", flush=True)
            for _ in range(20):  # mpv opens its socket a moment after it starts
                if _mpv_set_volume(effective_level()):
                    break
                time.sleep(0.25)
        else:
            _wanted["next"] = time.monotonic() + RECONNECT_WAIT
            print(f"radio: {url} did not answer", flush=True)


def watch_sources(interval=2):
    """Background loop, every few seconds:
    - Spotify starts playing: the radio stops and the shared volume is applied to Spotify.
    - Volume changed on Spotify (phone or page): the shared level follows it, and the radio gets it.
    - Volume changed on the radio: the shared level follows it, and Spotify gets it.
    The first pass only records the current values, so starting the service doesn't change them."""
    from .volume import apply_to_spotify, default_level, effective_level, first_start_since_boot, get_level, level_ready, new_sync, next_sync, record_apply, set_level, spotify_volume, start_guard
    was_playing = None
    last_spotify = None
    last_radio = None
    sync = new_sync()  # Soloist's level: see volume.next_sync
    last_error = None  # the message of the last failed pass, so a repeating error is logged once
    while True:
        time.sleep(interval)
        try:
            _reconnect_tick()
            starting = start_guard.starting()  # asked before the level is read, and again when it is used
            spotify_on = feature_on("spotify")
            now_playing = _spotify_playing() if spotify_on else False
            spotify_now = spotify_volume() if spotify_on else None
            radio_now = _mpv_get_volume() if _current() else None
            # AirPlay takes the DAC: when an Apple device starts streaming, the radio stops
            if _radio_active() and feature_on("airplay") and airplay.playing():
                with _lock:
                    if _radio_active():
                        _stop_current()
                        print("radio stopped: AirPlay started playing", flush=True)
            if was_playing is None:  # first pass: record only
                was_playing, last_spotify, last_radio = now_playing, spotify_now, radio_now
                # every boot begins at the default volume (Settings: DEFAULT_VOLUME); a restart of this service keeps the level
                # saved in both cases: soloist.service reads the level from a file that is not there after a boot or an install
                level = get_level()
                set_level(default_level() if first_start_since_boot() or level is None else level)
                level_ready.set()
                if spotify_now is not None:
                    sync = record_apply(sync, apply_to_spotify(effective_level()))
                continue
            with _lock:
                if now_playing and not was_playing:
                    _airplay_pause()  # Spotify takes the DAC: AirPlay turns off
                    if _radio_active():
                        _stop_current()
                        print("radio stopped: Spotify started playing", flush=True)
                    apply_to_spotify(effective_level())
                action, sync = next_sync(sync, spotify_now, last_spotify, effective_level(),
                                         starting or start_guard.starting())
                if action and action[0] == "set":
                    set_level(action[1])  # the phone or the page changed the level: that level is kept
                    if _current():
                        _mpv_set_volume(action[1])
                elif action and action[0] == "apply":
                    sync = record_apply(sync, apply_to_spotify(action[1]))
                if radio_now is not None and last_radio is not None and radio_now != last_radio:  # a change, not the start
                    set_level(radio_now)
                    if spotify_now is not None and spotify_now != radio_now:
                        apply_to_spotify(radio_now)
            was_playing, last_spotify, last_radio = now_playing, spotify_now, radio_now
            last_error = None
        except Exception as err:  # the watcher must never stop the server, but its errors go to the journal
            message = f"{type(err).__name__}: {err}"
            if message == last_error:
                print("watcher: same error again", flush=True)  # the full traceback was logged before
            else:
                traceback.print_exc()
                last_error = message


CATALOG_DIR = Path(os.environ.get("SPOTIFY_DAC_CATALOG", DEFAULT_STATIONS.parent))
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def _catalog_items():
    items = []
    for path in sorted(CATALOG_DIR.glob("catalog-*.json")):
        try:
            items.extend(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return items


GENERIC_PATH = {"playlist.m3u8", "playlist.m3u", "playlist", "mp3", "aac", "stream", "live"}


def _mount(url):
    """The stream's name on its server (rmf_rock, 5980-1), so one station is known under two names."""
    parts = [p for p in urlsplit(url or "").path.split("/") if p and p.lower() not in GENERIC_PATH]
    return parts[-1].rsplit(".", 1)[0].lower() if parts else ""


def get_catalog(req):
    """Search the built-in catalogs (RMF ON, Eska). ?q=text matches name or description."""
    query = (req.query.get("q") or "").strip().lower()
    current = load_stations()
    have_ids = {x.get("id") for x in current}
    have_urls = {x.get("url") for x in current}
    have_mounts = {_mount(x.get("url")) for x in current} - {""}
    results = []
    for item in _catalog_items():
        text = (item.get("name", "") + " " + item.get("description", "")).lower()
        if query and query not in text:
            continue
        results.append({
            "id": item.get("id"), "name": item.get("name"), "description": item.get("description", ""),
            "url": item.get("url"), "logo": item.get("logo", ""), "fallback": item.get("fallback", []),
            "source": item.get("source", ""),
            "added": item.get("id") in have_ids or item.get("url") in have_urls or _mount(item.get("url")) in have_mounts,
        })
        if len(results) >= 60:
            break
    return 200, {"results": results}


def _check_station(item):
    """Validates one station record. Returns the cleaned record or raises ApiError."""
    if not isinstance(item, dict):
        raise ApiError(400, "each station must be an object")
    station_id = str(item.get("id", "")).strip()
    name = str(item.get("name", "")).strip()
    url = str(item.get("url", "")).strip()
    if not ID_RE.match(station_id):
        raise ApiError(400, f"bad id '{station_id}': use lowercase letters, digits and dashes")
    if not 1 <= len(name) <= 60:
        raise ApiError(400, f"station '{station_id}': name must be 1-60 characters")
    if urlsplit(url).scheme not in ("http", "https") or len(url) > 500:
        raise ApiError(400, f"station '{station_id}': address must start with http:// or https://")
    logo = str(item.get("logo", "") or "").strip()
    local_logo = logo.startswith("/logos/") and ".." not in logo and " " not in logo
    if logo and not local_logo and urlsplit(logo).scheme not in ("http", "https"):
        raise ApiError(400, f"station '{station_id}': logo must be an http:// or https:// address or /logos/ file")
    fallback = [str(u).strip() for u in (item.get("fallback") or []) if str(u).strip()]
    if len(fallback) > 10 or any(urlsplit(u).scheme not in ("http", "https") for u in fallback):
        raise ApiError(400, f"station '{station_id}': up to 10 backup addresses, each http:// or https://")
    return {"id": station_id, "name": name, "url": url, "genre": str(item.get("genre", "") or "")[:40],
            "logo": logo, "fallback": fallback}


def put_stations(req):
    """Saves the whole station list. The old file is copied to a backup first."""
    try:
        items = json.loads(req.body.decode("utf-8") or "[]")
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ApiError(400, "body must be a JSON list of stations")
    if not isinstance(items, list) or len(items) > 200:
        raise ApiError(400, "body must be a JSON list of at most 200 stations")
    cleaned = [_check_station(item) for item in items]
    ids = [x["id"] for x in cleaned]
    if len(set(ids)) != len(ids):
        raise ApiError(400, "station ids must be unique")
    target = STATIONS_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.copy(target, target.with_name(target.name + ".bak-" + time.strftime("%Y%m%d%H%M%S")))
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return 200, {"stations": cleaned}
