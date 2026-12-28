"""The networks of the box: the current one, saved and nearby ones, and the hotspot for a box without a network.

Runs in the helper, as root (dac/helper). The network work is done by a backend object. Two backends exist:
- NmcliWifi: runs NetworkManager's nmcli on the Pi (used on the device).
- FakeWifi: keeps everything in memory (used by the tests and the mocked prototype).

The decisions (which mode to be in, whether a password is valid, what to do when a connection
fails) live here, so they are tested with FakeWifi and do not need a Pi.
"""
import os
import re
import subprocess
import threading
import time
import traceback

from . import apply, paths, settings
from .system import ApiError, in_english

CONNECT_TIMEOUT = 30          # seconds to wait for a network to accept the password
FALLBACK_SECONDS = int(settings.SETTINGS["HOTSPOT_FALLBACK_SECONDS"].default)
SSID_MAX = 32
PASSWORD_MIN, PASSWORD_MAX = 8, 63


# ---------- pure rules (no system calls) ----------

def valid_name(name):
    return isinstance(name, str) and 1 <= len(name.strip()) <= SSID_MAX and "\x00" not in name


def valid_password(password):
    return isinstance(password, str) and PASSWORD_MIN <= len(password) <= PASSWORD_MAX


def next_mode(ethernet_up, wifi_up, offline_seconds, fallback_seconds):
    """Which mode the Pi should be in. Ethernet wins; then Wi-Fi; then the hotspot after the fallback time."""
    if ethernet_up:
        return "ethernet"
    if wifi_up:
        return "wifi"
    if offline_seconds >= fallback_seconds:
        return "hotspot"
    return "none"


# ---------- backends ----------

class FakeWifi:
    """In-memory backend. A password is accepted unless it is "wrong-password" (test rule)."""

    def __init__(self, current=None, saved=None, nearby=None, ethernet=False):
        self.current = current                       # name of the joined Wi-Fi, or None
        self.saved = dict(saved or {})               # name -> password (None for open networks)
        self.nearby = list(nearby or [])             # dicts: name, signal, secure
        self.ethernet = ethernet
        self.hotspot = False
        self.calls = []

    def look(self):
        return self

    @property
    def wifi(self):
        return self.current is not None

    @property
    def networks(self):
        return [{"ssid": name, "psk": password} for name, password in self.saved.items()]

    @property
    def hotspot_on_air(self):
        return hotspot_name() if self.hotspot else None

    def scan(self, rescan=True):
        self.calls.append("rescan" if rescan else "cached")
        return list(self.nearby)

    def connect(self, name, password):
        self.calls.append(("connect", name))
        known = {n["name"]: n for n in self.nearby}
        if name not in known:
            return False
        if password == "wrong-password":
            return False
        self.current = name
        self.saved.setdefault(name, password)
        return True

    def move(self, name, delta):
        """Moves a saved network up (delta -1) or down (delta 1) in the priority order."""
        self.calls.append(("move", name, delta))
        items = list(self.saved.items())
        index = [k for k, _ in items].index(name)
        target = index + delta
        if 0 <= target < len(items):
            items[index], items[target] = items[target], items[index]
        self.saved = dict(items)

    def forget(self, name):
        self.calls.append(("forget", name))
        self.saved.pop(name, None)
        if self.current == name:
            self.current = None

    def start_hotspot(self):
        self.calls.append("start_hotspot")
        self.hotspot = True

    def stop_hotspot(self):
        self.calls.append("stop_hotspot")
        self.hotspot = False


_SIGNAL = re.compile(r"^\d{1,3}$")


def parse_scan(text):
    """Parses `nmcli -t -f SSID,SIGNAL,SECURITY device wifi list` output into network dicts."""
    networks = {}
    for line in text.splitlines():
        parts = _split_escaped(line)
        if len(parts) < 3 or not parts[0]:
            continue
        name, signal, security = parts[0], parts[1], parts[2]
        if not _SIGNAL.match(signal):
            continue
        strength = int(signal)
        if name not in networks or strength > networks[name]["signal"]:
            networks[name] = {"name": name, "signal": strength, "secure": security.strip() not in ("", "--")}
    return sorted(networks.values(), key=lambda n: -n["signal"])


def _split_escaped(line):
    """nmcli -t separates fields with ':' and escapes a ':' inside a field as '\\:'."""
    fields, current, escaped = [], "", False
    for ch in line:
        if escaped:
            current += ch
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == ":":
            fields.append(current)
            current = ""
        else:
            current += ch
    fields.append(current)
    return fields


HOTSPOT_CON = "device-hotspot"       # the connection NetworkManager makes for the hotspot
DNS_CAPTIVE_CONF = "/etc/NetworkManager/dnsmasq-shared.d/dac-captive.conf"


def hotspot_name():
    """The hotspot's Wi-Fi name: the name of the box."""
    return settings.current()["DEVICE_NAME"]


CONNECTION_FIELDS = "NAME,UUID,TYPE,AUTOCONNECT-PRIORITY,STATE"
PROFILE_FIELDS = "802-11-wireless.ssid,802-11-wireless-security.psk,802-11-wireless-security.key-mgmt"


def parse_connections(text):
    """Every saved connection, from `nmcli -t -f NAME,UUID,TYPE,AUTOCONNECT-PRIORITY,STATE connection show`."""
    result = []
    for line in text.splitlines():
        fields = _split_escaped(line)
        if len(fields) >= 5:
            priority = int(fields[3]) if fields[3].lstrip("-").isdigit() else 0
            result.append({"name": fields[0], "uuid": fields[1], "type": fields[2], "priority": priority, "state": fields[4]})
    return result


def parse_profiles(text, count):
    """[(ssid, password, key management)] from `nmcli -s -t -m multiline -f <PROFILE_FIELDS> connection show uuid A uuid B`. Each
    line has the name of its field, because an open network has only the first one. None when it is not about "count" profiles."""
    fields, found = PROFILE_FIELDS.split(","), []
    for line in text.splitlines():
        field, _, value = line.partition(":")
        if field == fields[0]:
            found.append(dict.fromkeys(fields, ""))
        if field in fields and found:
            found[-1][field] = value.strip()
    return [tuple(profile.values()) for profile in found] if len(found) == count else None


def hotspot_command(password, name):
    """The nmcli command that starts the hotspot. NetworkManager runs the DHCP and DNS for it."""
    return ["device", "wifi", "hotspot", "ifname", "wlan0", "con-name", HOTSPOT_CON,
            "ssid", name, "password", password]


def captive_dns_conf():
    """dnsmasq setting: every name resolves to the hotspot address, so any web address opens the setup page."""
    return "address=/#/10.42.0.1\n"


def write_captive_dns():
    """Puts the DNS setting of the hotspot in place. Without it a phone finds the setup page only by its number."""
    path = DNS_CAPTIVE_CONF
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(captive_dns_conf())
    except OSError as err:  # the hotspot is useful without it
        print(f"hotspot: the setup page will not open by itself: {err}", flush=True)


class Look:
    """What NetworkManager said at one moment. The Wi-Fi names are asked for only when somebody wants them: a nmcli takes
    0.1 s of a Pi 3, and the watcher needs no names."""

    def __init__(self, connections, profiles):
        self._connections, self._profiles, self._saved = connections, profiles, None
        self._hotspots = [c for c in connections if c["name"] == HOTSPOT_CON and c["state"]]
        self.hotspot = bool(self._hotspots)
        self.ethernet = any(c["type"] == "802-3-ethernet" and c["state"] == "activated" for c in connections)
        # The box's own hotspot is a Wi-Fi connection too, but not a network the box has joined: the watcher took it for
        # one once, and stopped the hotspot 5 seconds after it had started it.
        self._networks = [c for c in connections if c["type"] == "802-11-wireless" and c["name"] != HOTSPOT_CON]
        self.wifi = any(c["state"] for c in self._networks)

    @property
    def networks(self):
        """Every saved Wi-Fi network, with its Wi-Fi name (ssid), password (psk) and key management."""
        if self._saved is None:
            self._saved = [{**c, "ssid": ssid or c["name"], "psk": psk or None, "key_mgmt": key_mgmt or None}
                           for c, (ssid, psk, key_mgmt) in zip(self._networks, self._profiles(self._networks))]
        return self._saved

    @property
    def hotspot_on_air(self):
        """The Wi-Fi name of the hotspot that is on, or None. After the box gets a new name, it keeps the old one until its next start."""
        return (self._profiles(self._hotspots)[0][0] or hotspot_name()) if self.hotspot else None

    @property
    def current(self):
        """The name of the joined Wi-Fi, or None."""
        return next((c["ssid"] for c in self.networks if c["state"]), None) if self.wifi else None

    @property
    def saved(self):
        """{name: password}, highest priority first."""
        own_name = hotspot_name()  # the box's own hotspot is not a network to join
        found = sorted((c for c in self.networks if c["ssid"] != own_name), key=lambda c: -c["priority"])
        return {c["ssid"]: c["psk"] for c in found}


class NmcliWifi:
    """The real backend on the Pi, through NetworkManager's nmcli."""

    def _run(self, args, timeout=60):
        try:
            done = subprocess.run(["nmcli"] + args, capture_output=True, text=True, timeout=timeout, check=False, env=in_english())
        except subprocess.TimeoutExpired:
            return 1, "timed out"
        return done.returncode, done.stdout if done.returncode == 0 else (done.stdout + done.stderr).strip()

    def look(self):
        rc, out = self._run(["-t", "-f", CONNECTION_FIELDS, "connection", "show"])
        return Look(parse_connections(out) if rc == 0 else [], self._profiles)

    def _profiles(self, connections):
        """(ssid, password, key management) of each. One question for all; one by one when one of them has just gone."""
        if not connections:
            return []
        show = ["-s", "-t", "-m", "multiline", "-f", PROFILE_FIELDS, "connection", "show"]
        rc, out = self._run(show + [word for c in connections for word in ("uuid", c["uuid"])])
        found = parse_profiles(out, len(connections)) if rc == 0 else None
        if found is None:
            single = [self._run(show + ["uuid", c["uuid"]]) for c in connections]
            found = [(rc == 0 and parse_profiles(out, 1) or [("", "", "")])[0] for rc, out in single]
        return found

    def scan(self, rescan=True):
        """Nearby networks. rescan=False uses the last scan, which is quick; a rescan can take several seconds."""
        # without "no", nmcli scans by itself when the last scan is 30 s old, and that takes 4 seconds
        rc, out = self._run(["-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list", "--rescan", "yes" if rescan else "no"])
        return parse_scan(out) if rc == 0 else []

    def connect(self, name, password):
        known = self._profile_of(name)
        if known:
            # a saved network: activate its own profile. "device wifi connect" would try to change the profile.
            new = password if password and password != known["psk"] else None  # the router has another password now
            if new and not self._set_password(known, new):
                return False
            rc, _ = self._run(["connection", "up", "uuid", known["uuid"]], timeout=CONNECT_TIMEOUT)
            if rc != 0 and new and known["psk"]:
                self._set_password(known, known["psk"])  # a mistyped one does not replace the one that is saved
            return rc == 0
        args = ["device", "wifi", "connect", name]
        if password:
            args += ["password", password]
        rc, _ = self._run(args, timeout=CONNECT_TIMEOUT)
        return rc == 0

    def _set_password(self, connection, password):
        key_mgmt = [] if connection["key_mgmt"] else ["802-11-wireless-security.key-mgmt", "wpa-psk"]
        rc, _ = self._run(["connection", "modify", "uuid", connection["uuid"], *key_mgmt, "802-11-wireless-security.psk", password])
        return rc == 0

    def forget(self, name):
        connection = self._profile_of(name)
        if connection:
            self._run(["connection", "delete", "uuid", connection["uuid"]])

    def start_hotspot(self):
        password = settings.hotspot_password()
        if not password:
            return False
        write_captive_dns()  # before the start: NetworkManager's DNS server reads it only then
        # an old hotspot connection keeps its old name, so it is removed first
        self._run(["connection", "delete", HOTSPOT_CON])
        rc, _ = self._run(hotspot_command(password, hotspot_name()))
        return rc == 0

    def stop_hotspot(self):
        self._run(["connection", "down", HOTSPOT_CON])

    def _profile_of(self, ssid):
        """The NetworkManager connection that holds this Wi-Fi name, or None."""
        return next((c for c in self.look().networks if c["ssid"] == ssid), None)

    # one question each: look() is for more than one of them
    hotspot = property(lambda self: self.look().hotspot)
    ethernet = property(lambda self: self.look().ethernet)
    wifi = property(lambda self: self.look().wifi)
    current = property(lambda self: self.look().current)
    saved = property(lambda self: self.look().saved)

    def move(self, name, delta):
        """Swaps the priority of a saved network with its neighbour, and writes the new priorities to NetworkManager."""
        look = self.look()
        order = list(look.saved)
        if name not in order:
            return
        index = order.index(name)
        target = index + delta
        if not 0 <= target < len(order):
            return
        order[index], order[target] = order[target], order[index]
        found = {c["ssid"]: c for c in look.networks}
        plan = []
        for position, ssid in enumerate(order):
            connection = found.get(ssid)
            if not connection:
                continue
            args = ["connection", "modify", "uuid", connection["uuid"]]
            if connection["psk"] and not connection.get("key_mgmt"):
                # a secured profile saved without its key management makes NetworkManager refuse every change;
                # only a profile that has none gets one, so a WPA3 or other setting is left alone
                args += ["802-11-wireless-security.key-mgmt", "wpa-psk"]
            args += ["connection.autoconnect-priority", str(100 - 10 * position)]
            plan.append((connection, ssid, args))
        changed = []
        for connection, ssid, args in plan:
            rc, out = self._run(args)
            if rc != 0:
                # put back the profiles already changed, so the order is either all new or all old
                for done in changed:
                    self._run(["connection", "modify", "uuid", done["uuid"], "connection.autoconnect-priority", str(done["priority"])])
                raise ApiError(502, "Could not change the priority of " + ssid + ": " + (out or "NetworkManager refused"))
            changed.append(connection)


# ---------- hotspot settings store ----------

class FileStore:
    """Where the hotspot settings live on the Pi: HOTSPOT_ENABLED in the settings, the password in a file of its own."""

    def __init__(self):
        self.request_start = lambda chosen=True: None  # the Watch of the helper puts itself here, and into the next one
        self.changed = lambda: None

    def get_allowed(self):
        return settings.is_on("HOTSPOT_ENABLED")

    def set_allowed(self, on):
        if on:
            hotspot_requested()  # from the reset button, when nobody was there to see it
        saved = apply.save({"HOTSPOT_ENABLED": "yes" if on else "no"})
        self.changed()
        if saved.errors:
            raise ApiError(502, "; ".join(saved.errors))

    def has_password(self):
        return settings.hotspot_password() != ""

    def set_password(self, password):
        settings.write_hotspot_password(password)


def hotspot_requested():
    """True once, when the reset button of the case asked for the hotspot (bin/nespi-power writes the file)."""
    try:
        os.remove(paths.HOTSPOT_REQUEST)
        return True
    except FileNotFoundError:
        return False


# ---------- the service: what the web API does ----------

class WifiService:
    def __init__(self, backend, fallback_seconds=FALLBACK_SECONDS, store=None):
        self.backend = backend
        self.fallback_seconds = fallback_seconds
        self.store = store  # None: no stored settings, the hotspot is allowed (used by the tests)

    def allowed(self):
        return True if self.store is None else self.store.get_allowed()

    def hotspot_status(self, look=None):
        """"name" is the one to look for on a phone."""
        look = look or self.backend.look()
        has_password = True if self.store is None else self.store.has_password()
        return {"allowed": self.allowed(), "has_password": has_password,
                "on": look.hotspot, "name": look.hotspot_on_air or hotspot_name()}

    def set_hotspot_allowed(self, on):
        """Allow or forbid the hotspot. Forbidding it also stops it. Allowing it needs a password first."""
        if self.store is None:
            raise ApiError(409, "Hotspot settings are not stored on this device")
        if on and not self.store.has_password():
            raise ApiError(409, "Set a hotspot password first")
        if not on and self.backend.hotspot:
            self.backend.stop_hotspot()
        self.store.set_allowed(on)
        return self.hotspot_status()

    def set_hotspot_on(self, on):
        """Turn the hotspot on now (it starts within a few seconds) or off now."""
        if not on:
            if self.backend.hotspot:
                self.backend.stop_hotspot()
            return self.hotspot_status()
        if self.store is None or not self.store.get_allowed():
            raise ApiError(409, "Allow the hotspot first")
        if not self.store.has_password():
            raise ApiError(409, "Set a hotspot password first")
        self.store.request_start()
        return self.hotspot_status()

    def set_hotspot_password(self, password):
        """Changes the hotspot password. If the hotspot is on, it is restarted with the new one."""
        try:
            settings.check_hotspot_password(password if isinstance(password, str) else "")
        except settings.SettingError as err:
            raise ApiError(400, str(err))
        if self.store is None:
            raise ApiError(409, "Hotspot settings are not stored on this device")
        self.store.set_password(password)
        if self.backend.hotspot:
            self.backend.stop_hotspot()
            self.store.request_start(chosen=False)
        return self.hotspot_status()

    def state(self):
        look = self.backend.look()
        mode = "ethernet" if look.ethernet else "wifi" if look.wifi else "hotspot" if look.hotspot else "none"
        return {
            "mode": mode,
            "current": look.current,
            "ethernet": look.ethernet,
            "hotspot": self.hotspot_status(look),
            "saved": list(look.saved),  # highest priority first, the order the box joins them
        }

    def everything(self):
        """For the first look of the page. It uses the last scan; "Scan again" makes a new one."""
        state, scan = self.state(), self.backend.scan(rescan=False)
        return dict(state, nearby=self._to_join(scan, state["saved"], state["hotspot"]["name"] if state["hotspot"]["on"] else None))

    def nearby(self, rescan=True):
        look = self.backend.look()
        saved, own = set(look.saved), look.hotspot_on_air
        return self._to_join(self.backend.scan(rescan=rescan), saved, own)

    @staticmethod
    def _to_join(scan, saved, own):
        """own: the hotspot that is on, because the box finds itself. While it is off, that name is a router with the name of the box."""
        return [dict(n, saved=n["name"] in saved) for n in scan if n["name"] != own]

    def save(self, name, password):
        """Test the password by connecting. Success: keep the network and stop the hotspot.
        Failure: go back to the previous network, or to the hotspot if there was none."""
        if not valid_name(name):
            raise ApiError(400, "Network name must be 1 to 32 characters")
        nearby = {n["name"]: n for n in self.backend.scan()}
        secure = nearby[name]["secure"] if name in nearby else None
        if secure is None:
            raise ApiError(404, "That network is not in the list. Scan again.")
        if secure and not valid_password(password):
            raise ApiError(400, "Password must be 8 to 63 characters")
        if not secure:
            password = None
        before = self.backend.look()
        previous, hotspot_was_on = before.current, before.hotspot
        was_saved = any(c["ssid"] == name for c in before.networks)  # not before.saved: that one leaves out the name of the box
        if self.backend.connect(name, password):
            if self.backend.hotspot:
                self.backend.stop_hotspot()
            return {"ok": True, "current": name, "mode": "wifi", "hotspot": self.backend.hotspot}
        # the password was not accepted: go back to where we were
        if not was_saved:
            self.backend.forget(name)  # NetworkManager keeps the network with the wrong password, and the next try would use that one
        if previous:  # also when it is this one: it has its old password again
            self.backend.connect(previous, None)
        if self.backend.current is None and (hotspot_was_on or not self.backend.ethernet) and self.allowed():
            self.backend.start_hotspot()
        return {
            "ok": False,
            "error": "Password not accepted. " + self._still_on(),
            "current": self.backend.current,
            "hotspot": self.backend.hotspot,
        }

    def _still_on(self):
        look = self.backend.look()
        return "Still on " + (look.current or ("the cable" if look.ethernet else "the hotspot" if look.hotspot else "nothing")) + "."

    def move(self, name, direction):
        """Priority: "up" makes a saved network more preferred, "down" less preferred."""
        if direction not in ("up", "down"):
            raise ApiError(400, "direction must be up or down")
        order = list(self.backend.saved)
        if not valid_name(name) or name not in order:
            raise ApiError(404, "That network is not saved")
        index = order.index(name)
        if direction == "up" and index == 0:
            raise ApiError(409, name + " is already the first choice")
        if direction == "down" and index == len(order) - 1:
            raise ApiError(409, name + " is already the last choice")
        self.backend.move(name, -1 if direction == "up" else 1)
        return {"saved": list(self.backend.saved)}

    def switch(self, name):
        """Connects now to a saved network. If its password is not accepted, goes back to the previous one."""
        if not valid_name(name) or name not in self.backend.saved:
            raise ApiError(404, "That network is not saved")
        previous = self.backend.current
        from_hotspot = self.backend.hotspot
        if self.backend.connect(name, self.backend.saved[name]):
            if self.backend.hotspot:
                self.backend.stop_hotspot()
            return {"ok": True, "current": name}
        if previous and previous != name:
            self.backend.connect(previous, self.backend.saved.get(previous))
        if from_hotspot and not self.backend.hotspot and self.backend.current is None:
            self.backend.start_hotspot()  # the try took the radio from the hotspot: the phone must find it again
        return {"ok": False, "current": self.backend.current, "error": "Could not connect to " + name + ". " + self._still_on()}

    def forget(self, name):
        if not valid_name(name):
            raise ApiError(400, "Network name must be 1 to 32 characters")
        if name not in self.backend.saved:
            raise ApiError(404, "That network is not saved")
        self.backend.forget(name)
        return {"forgotten": name}


RETRY_SECONDS = 300  # while in hotspot mode, try the saved networks this often
QUIET_SECONDS = 180  # but not so soon after somebody used the setup page: a retry takes the hotspot away from the phone


class Watcher:
    """Called every few seconds: starts the hotspot after the fallback time without a network,
    stops it when a network or cable comes back, and retries the saved networks while it runs."""

    def __init__(self, service, fallback_seconds=FALLBACK_SECONDS, clock=time.monotonic):
        self.service = service
        self.fallback_seconds = fallback_seconds
        self.clock = clock
        self.offline_since = None
        self.last_retry = None
        self.forced = False  # True when the user asked for the hotspot: it stays on until a network is saved
        self.hotspot_was_on = False
        self.setup_page_used = lambda: None  # when somebody last used the setup page, on the same clock, or None

    def ask_for_hotspot(self, forced=True):
        """The user wants the hotspot (the app, or the reset button). It stays on until a network is saved.
        forced=False: it only starts again, and goes on looking for a saved network."""
        if not self.service.backend.hotspot:
            self.service.backend.start_hotspot()
        self.forced = forced

    def tick(self):
        backend = self.service.backend
        now = self.clock()
        # Asked once: when the user turns the hotspot off in the middle of a tick, two different answers would start it
        # again at once.
        look = backend.look()
        hotspot, ethernet, wifi = look.hotspot, look.ethernet, look.wifi
        if not self.service.allowed():
            if hotspot:
                backend.stop_hotspot()
            self.forced = self.hotspot_was_on = False
            self.offline_since = self.last_retry = None
            return "disabled"
        if self.hotspot_was_on and not hotspot:
            # Somebody turned it off, or a network is being tried from the setup page. The box gets the whole
            # fallback time to join a network; without this the hotspot was back before it could.
            self.offline_since = None
        if ethernet or wifi:
            self.offline_since = None
        elif self.offline_since is None:
            self.offline_since = now
        offline = 0 if self.offline_since is None else now - self.offline_since
        mode = next_mode(ethernet, wifi, offline, self.fallback_seconds)
        if mode == "hotspot" and not hotspot:
            backend.start_hotspot()
            hotspot = backend.hotspot
            self.last_retry = now
        elif mode in ("ethernet", "wifi") and hotspot and not self.forced:
            backend.stop_hotspot()
            hotspot = False
        elif hotspot and not self.forced:
            if self.last_retry is None:
                self.last_retry = now  # the hotspot was on before this service started: retry from now on
            elif now - self.last_retry >= RETRY_SECONDS and not self.setup_page_in_use(now):
                self.last_retry = now
                if self.retry_saved() is None and not backend.hotspot:
                    backend.start_hotspot()  # the tries took the radio from it
                hotspot = backend.hotspot
        self.hotspot_was_on = hotspot
        if not hotspot:
            self.forced = False
            self.last_retry = None  # an old time would end the next hotspot, which the user may have asked for
        return mode

    def setup_page_in_use(self, now):
        used = self.setup_page_used()
        return used is not None and now - used < QUIET_SECONDS

    def retry_saved(self):
        """Tries each saved network once. The first one that accepts its password ends the hotspot."""
        backend = self.service.backend
        for name, password in list(backend.saved.items()):
            if backend.connect(name, password):
                backend.stop_hotspot()
                return name
        return None


TICK_SECONDS = 5     # while there is no network, or the hotspot is on
IDLE_SECONDS = 60    # with a network; "nmcli monitor" tells when something happens
SETTLE_SECONDS = 1   # NetworkManager tells a change in several lines
AGAIN_SECONDS = 10   # until a monitor that has ended is started again


class Watch:
    """Runs the Watcher in a thread of the helper. It sleeps until NetworkManager tells a change, so it costs nothing while all
    is well: asking every 5 seconds took a tenth of a core of a Pi 3."""

    def __init__(self, service, watcher, busy, clock=time.monotonic):
        """busy: the lock around a change by the user. A tick in the middle of one would work against it."""
        self.service, self.watcher, self._busy, self._clock = service, watcher, busy, clock
        self._bell, self._asked, self._closed = threading.Event(), False, False
        self._forced = True  # for the one that is asked for
        self._monitor, self._monitor_at = None, None
        self._last_error = None
        self._failed = False  # the hotspot did not start
        service.store.request_start, service.store.changed = self.ask, self._bell.set

    def ask(self, chosen=True):
        """The app wants the hotspot, now. chosen=False: it was on, and has a new password."""
        self._forced = chosen or self.watcher.forced
        self._asked = True
        self._bell.set()

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def close(self):
        self._closed = True
        self._bell.set()
        self._listen(False)

    def run(self):
        due = self._clock()
        while not self._closed:
            try:
                if self._asked or self._bell.is_set() or paths.HOTSPOT_REQUEST.exists() or self._clock() >= due:
                    due = self._clock() + self.look()
                self._last_error = None
            except Exception as err:  # the watcher must keep running; log each new kind of error once
                message = f"{type(err).__name__}: {err}"
                if message != self._last_error:
                    traceback.print_exc()
                    self._last_error = message
                due = self._clock() + TICK_SECONDS
            self._bell.wait(min(TICK_SECONDS, max(0, due - self._clock())))  # the file of the reset button rings no bell
            if self._bell.is_set() and not self._asked and not self._closed:
                time.sleep(SETTLE_SECONDS)

    def look(self):
        """One tick. Returns the seconds until the next one."""
        self._bell.clear()
        self._failed = False
        asked, self._asked = self._asked, False
        allowed = self.service.allowed()
        self._listen(allowed)
        with self._busy:
            pressed = hotspot_requested()
            if (pressed or asked) and allowed:
                self.watcher.ask_for_hotspot(pressed or self._forced)
            mode = self.watcher.tick()
        # NetworkManager also tells what the hotspot itself did. When it does not start, that must not be a reason to try at once.
        self._failed = mode == "hotspot" and not self.watcher.hotspot_was_on
        if self._failed and not self._asked:
            self._bell.clear()
        if mode == "disabled":
            return IDLE_SECONDS  # "sudo dac settings" can allow it, and tells nobody
        return IDLE_SECONDS if mode in ("ethernet", "wifi") and not self.watcher.hotspot_was_on else TICK_SECONDS

    def _listen(self, on):
        """Keeps "nmcli monitor" running. Each line of it rings."""
        process = self._monitor
        if not on:
            self._monitor, self._monitor_at = None, None
            if process:
                process.kill()
            return
        if process and process.poll() is None or self._monitor_at and self._clock() - self._monitor_at < AGAIN_SECONDS:
            return
        self._monitor_at = self._clock()
        try:
            self._monitor = process = subprocess.Popen(["nmcli", "monitor"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                       stderr=subprocess.DEVNULL, text=True)
        except OSError as err:  # it looks every minute then
            print(f"network: no nmcli monitor: {err}", flush=True)
            return
        threading.Thread(target=self._hear, args=(process,), daemon=True).start()

    def _hear(self, process):
        with process:
            for _ in process.stdout:
                if not self._failed:
                    self._bell.set()
