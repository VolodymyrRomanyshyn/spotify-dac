"""My stations, and the built-in catalogs (RMF ON, Eska) to search in."""
import json
import re
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import files, paths
from .system import ApiError

CATALOGS = Path(__file__).resolve().parents[1] / "radio"
DEFAULT_STATIONS = CATALOGS / "stations.default.json"
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
GENERIC_PATH = {"playlist.m3u8", "playlist.m3u", "playlist", "mp3", "aac", "stream", "live"}
MAX_STATIONS, MAX_RESULTS = 200, 60


def load():
    path = paths.STATIONS if paths.STATIONS.exists() else DEFAULT_STATIONS
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApiError(500, f"station list is unreadable: {path}")


def find(station_id):
    for station in load():
        if station.get("id") == station_id:
            return station
    raise ApiError(404, "no station with that id")


def _catalog_items():
    items = []
    for path in sorted(CATALOGS.glob("catalog-*.json")):
        try:
            items.extend(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return items


def _mount(url):
    """The stream's name on its server (rmf_rock, 5980-1), so one station is known under two names."""
    parts = [p for p in urlsplit(url or "").path.split("/") if p and p.lower() not in GENERIC_PATH]
    return parts[-1].rsplit(".", 1)[0].lower() if parts else ""


def search(query):
    """The stations of the catalogs whose name or description has this text."""
    query = query.strip().lower()
    current = load()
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
        if len(results) >= MAX_RESULTS:
            break
    return results


def check(item):
    """Validates one station record. Returns the cleaned record or raises ApiError."""
    if not isinstance(item, dict):
        raise ApiError(400, "each station must be an object")
    station_id = str(item.get("id", "")).strip()
    name = str(item.get("name", "")).strip()
    url = str(item.get("url", "")).strip()
    if not ID_RE.fullmatch(station_id):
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


def checked(items):
    """The whole list as it can be saved, or an ApiError."""
    if not isinstance(items, list) or len(items) > MAX_STATIONS:
        raise ApiError(400, f"body must be a JSON list of at most {MAX_STATIONS} stations")
    cleaned = [check(item) for item in items]
    if len({x["id"] for x in cleaned}) != len(cleaned):
        raise ApiError(400, "station ids must be unique")
    return cleaned


def as_text(cleaned):
    return json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n"


def save(items):
    """Saves the whole list. The old file is copied to a backup first."""
    cleaned = checked(items)
    target = paths.STATIONS
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.copy(target, target.with_name(target.name + ".bak-" + time.strftime("%Y%m%d%H%M%S")))
    files.write(target, as_text(cleaned))
    return cleaned
