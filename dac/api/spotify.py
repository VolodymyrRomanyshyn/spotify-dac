"""Spotify page: now playing, controls and queue, through `soloist ctl` (local websocket)."""
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from .common import SOLOIST_CTL, ApiError, run

CONTROLS = {"play", "pause", "next", "prev", "seek"}
_URI = re.compile(r"^spotify:(track|album|playlist|episode):[A-Za-z0-9]{1,64}$")


def _ask(*args):
    rc, out, err = run(SOLOIST_CTL + list(args) + ["--json"])
    if rc != 0:
        raise ApiError(502, "Soloist is not reachable: " + (err.strip() or "no response"))
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        raise ApiError(502, "Soloist sent an unexpected answer")


def _name(entity):
    return ((entity.get("decorations") or {}).get("identity") or {}).get("name")


def _song(item):
    """What the page shows of a song, from Soloist's description of it."""
    item = item or {}
    decorations = item.get("decorations") or {}
    creators = [_name(c.get("entity") or {}) for c in decorations.get("creators") or []]
    covers = (decorations.get("visual_identity") or {}).get("cover") or []
    by_size = {c.get("size"): c.get("url") for c in covers}
    return {
        "name": _name(item),
        "artists": [name for name in creators if name],
        "uri": item.get("uri"),
        "cover": by_size.get("xlarge") or by_size.get("large") or by_size.get("default") or by_size.get("small"),
        "duration_ms": (decorations.get("playback") or {}).get("duration_ms"),
    }


def get_now(req):
    data = _ask("now")
    volume = data.get("volume")
    return 200, dict(
        _song(data.get("item")),
        status=data.get("status"),
        position_ms=(data.get("position") or {}).get("position_ms"),
        volume=int(round(volume)) if isinstance(volume, (int, float)) else None,
    )


QUEUE_LENGTH = 10  # songs in Up next


def _upcoming():
    return _ask("queue", str(QUEUE_LENGTH)).get("upcoming") or []


def get_queue(req):
    return 200, {"songs": [dict(_song(entry.get("item")), uid=entry.get("uid")) for entry in _upcoming()]}


# Soloist cannot jump to a song of the queue, and playing the song itself would leave the playlist. So the songs
# before it are skipped one by one. The queue is read again after every skip: a skip that is still on its way
# is not sent twice, and a queue that changes meanwhile (the phone) does not lead to another song.
JUMP_SECONDS = 15       # for the whole way
SKIP_SECONDS = 4        # until the queue has moved after one skip
ARRIVE_SECONDS = 2      # until Soloist also reports the new song as the current one
SKIP_POLL = 0.1
_jump_lock = threading.Lock()
_jump_ended = threading.Event()


def end_jump():
    """The user chose something else (pause, another song, a station, AirPlay): a jump on its way stops where it is.
    Called before that choice is carried out."""
    _jump_ended.set()


def _place(entries, uid):
    return next((i for i, entry in enumerate(entries) if entry.get("uid") == uid), None)


def _skip(entries):
    """Skip to the next song. Returns the queue after it."""
    first = entries[0].get("uid")
    rc, out, err = run(SOLOIST_CTL + ["next"])
    if rc != 0:
        raise ApiError(502, "Soloist did not accept 'next': " + (err.strip() or out.strip()))
    end = time.monotonic() + SKIP_SECONDS
    while time.monotonic() < end:
        after = _upcoming()
        # only the first song tells: songs are also added at the end meanwhile (autoplay)
        if not after or after[0].get("uid") != first:
            return after
        time.sleep(SKIP_POLL)
    raise ApiError(502, "Spotify did not go to the next song")


def _arrived(uri):
    """What plays, as soon as it is the song with this address."""
    end = time.monotonic() + ARRIVE_SECONDS
    while True:
        now = _ask("now")
        if (now.get("item") or {}).get("uri") == uri:
            return now
        if time.monotonic() > end:
            raise ApiError(409, "The queue has changed. Choose the song again.")
        time.sleep(SKIP_POLL)


def post_jump(req):
    """Play a song of the queue, given by its uid. The songs before it are skipped."""
    uid = req.json().get("uid")
    if not isinstance(uid, str) or not uid:
        raise ApiError(400, "uid must be the uid of a song in the queue")
    if not _jump_lock.acquire(blocking=False):
        raise ApiError(409, "Another song is being started")
    try:
        _jump_ended.clear()
        started = time.monotonic()
        played = _ask("now").get("status") == "playing"
        entries = _upcoming()
        place = _place(entries, uid)
        if place is None:
            raise ApiError(409, "This song is no longer in the queue")
        uri, skips = (entries[place].get("item") or {}).get("uri"), 0
        while True:
            if time.monotonic() - started > JUMP_SECONDS:
                raise ApiError(504, "Spotify takes too long to reach this song")
            if _jump_ended.is_set():
                return 200, {"uid": uid, "ended": True}
            entries = _skip(entries)
            skips += 1
            before, place = place, _place(entries, uid)
            if place is None or place >= before:  # it plays; a playlist on repeat shows it again further down
                break
        status = None
        try:
            status = _arrived(uri).get("status")
        except ApiError:
            if not _jump_ended.is_set():
                raise
        # a song that played before and is paused now was paused meanwhile, in the Spotify app: it stays paused
        if not _jump_ended.is_set() and status != "playing" and not (played and status == "paused"):
            rc, out, err = run(SOLOIST_CTL + ["play"])
            if rc != 0:
                raise ApiError(502, "Soloist did not accept 'play': " + (err.strip() or out.strip()))
        print(f"queue: {skips} skips in {time.monotonic() - started:.1f} s", flush=True)
    finally:
        _jump_lock.release()
    return 200, {"uid": uid}


def post_control(req):
    body = req.json()
    action = body.get("action")
    if action not in CONTROLS:
        raise ApiError(400, "action must be one of: " + ", ".join(sorted(CONTROLS)))
    if action in ("pause", "next", "prev"):
        end_jump()
    args = SOLOIST_CTL + [action]
    if action == "seek":
        ms = body.get("position_ms")
        if isinstance(ms, bool) or not isinstance(ms, int) or ms < 0:
            raise ApiError(400, "position_ms must be a whole number of milliseconds")
        args.append(str(ms))
    if action == "play" and body.get("uri"):
        uri = body["uri"]
        if not isinstance(uri, str) or not _URI.match(uri):
            raise ApiError(400, "uri must look like spotify:track:<id>")
        args.append(uri)
    rc, out, err = run(args)
    if rc != 0:
        raise ApiError(502, f"Soloist did not accept '{action}': " + (err.strip() or out.strip()))
    return 200, {"action": action}


SOLOIST_URL = "https://soloist-builds.spotifycdn.com/soloist_release_arm64.tar.gz"
SOLOIST_UPDATER = "/usr/local/sbin/dac-update"
INSTALLED_SHA = Path("/var/lib/spotify-dac/soloist.sha256")


def _sha256_of_download(url):
    """Download the Soloist archive to a temp file and return its SHA-256 (chunked)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "soloist.tar.gz")
        rc, _, err = run(["curl", "--fail", "--silent", "--show-error", "--location",
                          "--connect-timeout", "15", "--max-time", "240", "-o", path, url], timeout=260)
        if rc != 0:
            raise ApiError(502, "cannot reach Spotify's Soloist server: " + (err.strip() or "no answer"))
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()


def _installed_version():
    rc, out, _ = run(["soloist", "--version"])
    return out.splitlines()[0] if rc == 0 and out.strip() else None


def get_update(req):
    latest = _sha256_of_download(SOLOIST_URL)
    try:
        current = INSTALLED_SHA.read_text(encoding="utf-8").strip()
    except OSError:
        current = None
    return 200, {"installed": _installed_version(), "update_available": current != latest}


def post_update(req):
    if req.json().get("confirm") is not True:
        raise ApiError(400, "confirm must be true to update Soloist")
    # --force: a manual update installs the newest build now, whatever its age
    rc, out, err = run([SOLOIST_UPDATER, "--trigger", "manual", "--only", "soloist", "--force"], timeout=400)
    if rc != 0:
        raise ApiError(502, "update failed: " + (err or out).strip()[-300:])
    return 200, {"installed": _installed_version(), "restarted": True}
