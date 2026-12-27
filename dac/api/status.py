"""Status page: services, Soloist, DAC, power, heat, system and the last update."""
import glob
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import helper, paths, settings
from ..player import player
from ..system import ApiError, in_session, run

SERVICES = ["soloist", "spotify-dac-radio", "nespi-power", "nespi-fan", "spotify-dac-web", "spotify-dac-helper"]
UPDATE_LOG = Path("/var/log/spotify-dac-update.log")
THERMAL = Path("/sys/class/thermal/thermal_zone0/temp")
HAT = Path("/proc/device-tree/hat")


# PipeWire and WirePlumber run in the soloist user's session, not as system services
SESSION_SERVICES = ["pipewire", "pipewire-pulse", "wireplumber"]


def _services(names, *command):
    """The state of several services, with one call of systemctl."""
    states = {}
    try:
        _, out, _ = run([*command, "show", "-p", "Id,UnitFileState,ActiveState", *(f"{name}.service" for name in names)])
    except ApiError:
        out = ""
    for block in out.strip().split("\n\n"):
        values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        states[values.get("Id", "").rpartition(".")[0]] = values
    return [{"name": name, "enabled": states.get(name, {}).get("UnitFileState") or "not-found",
             "active": states.get(name, {}).get("ActiveState") or "unknown"} for name in names]


def _session_services():
    try:
        return _services(SESSION_SERVICES, *in_session("systemctl", "--user"))
    except ApiError:  # no user "soloist"
        return [{"name": name, "enabled": "unknown", "active": "unknown"} for name in SESSION_SERVICES]


_VERSION = {}  # {when the program was changed: what it says}


def _soloist_version():
    try:
        changed = paths.SOLOIST.stat().st_mtime_ns
    except OSError:
        return None
    if changed not in _VERSION:
        rc, out, _ = run([str(paths.SOLOIST), "--version"])
        if rc != 0 or not out.strip():
            return None
        _VERSION.clear()
        _VERSION[changed] = out.splitlines()[0]
    return _VERSION[changed]


def soloist_api():
    spotify = player.spotify
    reachable = spotify.reachable
    return {"reachable": reachable, "websocket": "127.0.0.1:" + settings.current()["SOLOIST_WS_PORT"] if reachable else None,
            "logged_in": spotify.logged_in, "active_device": spotify.active}


def _soloist():
    return {"version": _soloist_version(), "api": soloist_api()}


def _hat():
    """What a sound card on the pins says about itself: (product, maker). Not every one has the chip for that."""
    def read(name):
        try:
            return (HAT / name).read_text(encoding="utf-8", errors="replace").strip("\0 \n") or None
        except OSError:
            return None
    return read("product"), read("vendor")


def card():
    """Sound cards (index, name, driver, and the name for people) and the playback streams that are open."""
    cards = []
    try:
        for line in Path("/proc/asound/cards").read_text(encoding="utf-8").splitlines():
            match = re.match(r"^\s*(\d+) \[(.*?)\s*\]: (\S+)", line)
            if match:
                cards.append({"index": int(match.group(1)), "name": match.group(2), "driver": match.group(3), "title": match.group(2)})
            elif cards and line.strip():  # the second line of a card: "Topping E30 at usb-0000:01:00.0-1.3, high speed"
                cards[-1]["title"] = line.strip().partition(" at usb-")[0]
    except OSError:
        pass
    names = {card["index"]: card["name"] for card in cards}
    streams = []
    for path in glob.glob("/proc/asound/card*/pcm*p/sub*/status"):
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            continue
        card_index = int(re.search(r"card(\d+)", path).group(1))
        state = re.search(r"state: (\w+)", text)
        if state is None and text.strip().startswith("closed"):
            state_name = "closed"
        else:
            state_name = state.group(1) if state else None
        try:
            hw = Path(path).with_name("hw_params").read_text(encoding="utf-8")
        except OSError:
            hw = ""
        rate, channels, form = (re.search(pattern, hw, re.MULTILINE) for pattern in (r"^rate: (\d+)", r"^channels: (\d+)", r"^format: (\w+)"))
        streams.append({"card": names.get(card_index, "card %d" % card_index), "state": state_name, "rate": int(rate[1]) if rate else None,
                        "channels": int(channels[1]) if channels else None, "format": form[1] if form else None})
    # Spotify keeps the DAC open while idle; that stream is corked, so it is not playing
    playing = player.sound.plays()  # None: not known
    for stream in streams:
        if stream["state"] == "RUNNING" and playing is False:
            stream["state"] = "idle"
    product, maker = _hat()
    return {"cards": cards, "streams": streams, "hat": {"product": product, "maker": maker}}


def _power():
    try:
        out = helper.call("throttled")
    except ApiError:
        out = ""
    flags = None
    if "=" in out:
        value = int(out.split("=")[1].strip(), 16)
        flags = {
            "undervoltage_now": bool(value & 0x1),
            "throttled_now": bool(value & 0x4),
            "undervoltage_seen": bool(value & 0x10000),
            "throttled_seen": bool(value & 0x40000),
        }
    temp = None
    try:
        temp = round(int(THERMAL.read_text().strip()) / 1000, 1)
    except (OSError, ValueError):
        pass
    return {"flags": flags, "temperature_c": temp}


# CPU and network use are rates: each reading is compared with the previous one (the page refreshes every 10 s)
_PREVIOUS = {"cpu": None, "net": None, "time": None}
_SAMPLE_LOCK = threading.Lock()


def _cpu_counters():
    """Total and idle jiffies from the first line of /proc/stat (idle includes iowait)."""
    values = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:]]
    return sum(values), values[3] + values[4]


def _net_counters():
    """Received and sent bytes per network interface (loopback left out)."""
    counters = {}
    for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
        name, _, rest = line.partition(":")
        name = name.strip()
        if name and name != "lo":
            fields = rest.split()
            counters[name] = (int(fields[0]), int(fields[8]))
    return counters


def _cpu_and_network():
    """CPU use in percent and network rates in KB/s since the previous reading; None on the first one."""
    now = time.monotonic()
    cpu_total, cpu_idle = _cpu_counters()
    net = _net_counters()
    with _SAMPLE_LOCK:
        prev = dict(_PREVIOUS)
        _PREVIOUS.update(cpu=(cpu_total, cpu_idle), net=net, time=now)
    if not prev["cpu"] or prev["time"] is None or now <= prev["time"]:
        return None, None
    seconds = now - prev["time"]
    total = cpu_total - prev["cpu"][0]
    busy = total - (cpu_idle - prev["cpu"][1])
    cpu = round(100 * busy / total, 1) if total > 0 else 0.0
    network = {}
    for name, (rx, tx) in net.items():
        if name in prev["net"]:
            prx, ptx = prev["net"][name]
            network[name] = {"rx_kbps": round((rx - prx) / seconds / 1024, 1),
                             "tx_kbps": round((tx - ptx) / seconds / 1024, 1)}
    return cpu, network


def _system():
    st = os.statvfs("/")
    used = round(100 * (1 - st.f_bavail / st.f_blocks), 1) if st.f_blocks else None
    try:
        uptime = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError):
        uptime = None
    _, ips, _ = run(["hostname", "-I"])
    cpu, network = _cpu_and_network()
    return {"uptime_seconds": uptime, "disk_used_percent": used, "addresses": ips.split(),
            "cpu_percent": cpu, "load": [round(x, 2) for x in os.getloadavg()], "network": network}


def _last_update():
    try:
        lines = UPDATE_LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return lines[-3:]


def get_status(req):
    # each of these waits for a program; together they take as long as the slowest one
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs = [pool.submit(job) for job in (lambda: _services(SERVICES, "systemctl"), _session_services, _soloist, _power, _system)]
        services, session, soloist, power, system = (job.result() for job in jobs)
    services += session
    problems = [s["name"] for s in services if s["enabled"] == "enabled" and s["active"] != "active"]
    warnings = []
    if power["flags"] and power["flags"]["undervoltage_now"]:
        warnings.append("undervoltage now")
    if power["temperature_c"] is not None and power["temperature_c"] >= 80:
        warnings.append("temperature above 80 C")
    if problems:
        mark = "error"
    elif warnings:
        mark = "warning"
    else:
        mark = "ok"
    return 200, {
        "overall": mark,
        "problems": problems,
        "warnings": warnings,
        "services": services,
        "soloist": soloist,
        "dac": card(),
        "power": power,
        "system": system,
        "last_update": _last_update(),
        "airplay": player.airplay.now(),
    }
