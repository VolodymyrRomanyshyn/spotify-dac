"""Tests for the Wi-Fi settings backend, with a fake Wi-Fi (no Pi needed): python3 -m unittest discover -s tests"""
import contextlib
import http.client
import io
import ipaddress
import os
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")

from dac import network as wifi  # noqa: E402
from dac import helper, paths  # noqa: E402
from dac.helper import actions  # noqa: E402
from dac.system import ApiError  # noqa: E402
import fakes  # noqa: E402

NEARBY = [
    {"name": "Home-WiFi", "signal": 82, "secure": True},
    {"name": "Cafe Free", "signal": 40, "secure": False},
    {"name": "Office", "signal": 30, "secure": True},
]


class ModeRuleTests(unittest.TestCase):
    def test_ethernet_wins_over_wifi_and_hotspot(self):
        self.assertEqual(wifi.next_mode(True, True, 999, 60), "ethernet")

    def test_wifi_when_no_cable(self):
        self.assertEqual(wifi.next_mode(False, True, 999, 60), "wifi")

    def test_hotspot_only_after_the_fallback_time(self):
        self.assertEqual(wifi.next_mode(False, False, 59, 60), "none")
        self.assertEqual(wifi.next_mode(False, False, 60, 60), "hotspot")
        self.assertEqual(wifi.next_mode(False, False, 200, 300), "none")


class InputRuleTests(unittest.TestCase):
    def test_names(self):
        self.assertTrue(wifi.valid_name("Home-WiFi"))
        self.assertFalse(wifi.valid_name(""))
        self.assertFalse(wifi.valid_name("   "))
        self.assertFalse(wifi.valid_name("x" * 33))

    def test_passwords_are_8_to_63(self):
        self.assertFalse(wifi.valid_password("1234567"))
        self.assertTrue(wifi.valid_password("12345678"))
        self.assertTrue(wifi.valid_password("x" * 63))
        self.assertFalse(wifi.valid_password("x" * 64))


class ScanParsingTests(unittest.TestCase):
    def test_parses_and_sorts_by_signal(self):
        text = "Home-WiFi:82:WPA2\nCafe Free:40:\nOffice:30:WPA2\n"
        networks = wifi.parse_scan(text)
        self.assertEqual([n["name"] for n in networks], ["Home-WiFi", "Cafe Free", "Office"])
        self.assertTrue(networks[0]["secure"])
        self.assertFalse(networks[1]["secure"])

    def test_escaped_colon_in_a_name(self):
        networks = wifi.parse_scan("Cafe\\:Net:55:WPA2\n")
        self.assertEqual(networks[0]["name"], "Cafe:Net")

    def test_keeps_the_strongest_copy_of_a_duplicate_name(self):
        networks = wifi.parse_scan("Home:20:WPA2\nHome:70:WPA2\n")
        self.assertEqual(len(networks), 1)
        self.assertEqual(networks[0]["signal"], 70)

    def test_skips_bad_lines(self):
        self.assertEqual(wifi.parse_scan("\n:50:WPA2\nName:abc:WPA2\n"), [])


class SaveTests(unittest.TestCase):
    def service(self, **kwargs):
        return wifi.WifiService(wifi.FakeWifi(nearby=NEARBY, **kwargs))

    def test_right_password_joins_and_stops_the_hotspot(self):
        svc = self.service(current=None)
        svc.backend.hotspot = True
        result = svc.save("Home-WiFi", "right-password")
        self.assertTrue(result["ok"])
        self.assertEqual(svc.backend.current, "Home-WiFi")
        self.assertFalse(svc.backend.hotspot)
        self.assertIn("Home-WiFi", svc.backend.saved)

    def test_wrong_password_from_wifi_goes_back_to_the_previous_network(self):
        svc = self.service(current="Office", saved={"Office": "office-pass"})
        result = svc.save("Home-WiFi", "wrong-password")
        self.assertFalse(result["ok"])
        self.assertEqual(svc.backend.current, "Office")
        self.assertFalse(svc.backend.hotspot)
        self.assertNotIn("Home-WiFi", svc.backend.saved)

    def test_wrong_password_with_no_network_starts_the_hotspot(self):
        svc = self.service(current=None)
        result = svc.save("Home-WiFi", "wrong-password")
        self.assertFalse(result["ok"])
        self.assertTrue(svc.backend.hotspot)
        self.assertIsNone(svc.backend.current)

    def test_open_network_needs_no_password(self):
        svc = self.service(current=None)
        result = svc.save("Cafe Free", None)
        self.assertTrue(result["ok"])
        self.assertEqual(svc.backend.current, "Cafe Free")

    def test_secured_network_needs_a_valid_password(self):
        svc = self.service(current=None)
        with self.assertRaises(ApiError):
            svc.save("Home-WiFi", "short")
        with self.assertRaises(ApiError):
            svc.save("Home-WiFi", None)

    def test_unknown_network_is_refused(self):
        svc = self.service(current=None)
        with self.assertRaises(ApiError) as caught:
            svc.save("Not Around", "12345678")
        self.assertEqual(caught.exception.args[0], "That network is not in the list. Scan again.")

    def test_bad_name_is_refused(self):
        svc = self.service(current=None)
        with self.assertRaises(ApiError):
            svc.save("", "12345678")


    def test_after_a_wrong_password_nothing_starts_that_should_not(self):
        for case, change in (("the cable", {"ethernet": True}), ("nothing", {})):
            svc = self.service(**change)
            svc.store = FakeStore(allowed=case == "the cable")
            result = svc.save("Home-WiFi", "wrong-password")
            self.assertEqual((result["error"], svc.backend.hotspot), (f"Password not accepted. Still on {case}.", False))

    def test_after_a_wrong_password_the_hotspot_of_the_phone_comes_back(self):
        svc = self.service(ethernet=True)
        svc.store, svc.backend.hotspot = FakeStore(), True
        join = svc.backend.connect
        svc.backend.connect = lambda *asked: setattr(svc.backend, "hotspot", False) or join(*asked)  # one radio for both
        svc.save("Home-WiFi", "wrong-password")
        self.assertTrue(svc.backend.hotspot)


class Router(wifi.NmcliWifi):
    """The real nmcli code, with an nmcli that keeps the profile of a network also when its password was wrong."""

    def __init__(self, right, **profiles):
        self.right, self.profiles, self.active = right, dict(profiles), None

    def _run(self, args, timeout=60):
        line = " ".join(args)
        if line == f"-t -f {wifi.CONNECTION_FIELDS} connection show":
            return 0, "".join(f"{name}:{name}:802-11-wireless:0:{'activated' if name == self.active else ''}\n" for name in self.profiles)
        if line.startswith("-s -t -m multiline"):
            return 0, "".join(profile_text(name, self.profiles[name], "wpa-psk") for name in args if name in self.profiles)
        if line.startswith("-t -f SSID"):
            return 0, "Home:80:WPA2\n"
        if line.startswith("device wifi connect"):
            self.profiles[args[3]] = args[5]
            return self._join(args[3])
        if line.startswith("connection up"):
            return self._join(args[-1])
        if line.startswith("connection modify"):
            self.profiles[args[3]] = args[args.index("802-11-wireless-security.psk") + 1]
        if line.startswith("connection delete uuid"):
            del self.profiles[args[-1]]
        return 0, ""

    def _join(self, name):
        good = self.profiles[name] == self.right
        self.active = name if good else None
        return (0, "") if good else (4, "Secrets were required, but not provided")


class PasswordTests(unittest.TestCase):
    def setUp(self):
        patch = unittest.mock.patch.object(wifi, "hotspot_name", lambda: "my-box")
        patch.start()
        self.addCleanup(patch.stop)

    def service(self, **profiles):
        return wifi.WifiService(Router("right-one", **profiles), store=FakeStore(allowed=False))

    def test_the_right_password_works_after_a_wrong_one(self):
        svc = self.service()
        self.assertFalse(svc.save("Home", "mistyped-1")["ok"])
        self.assertEqual(svc.backend.profiles, {})  # else the box would try it for ever, and the next try too
        self.assertTrue(svc.save("Home", "right-one")["ok"])
        self.assertEqual(svc.backend.profiles, {"Home": "right-one"})

    def test_a_saved_network_gets_a_new_password(self):
        svc = self.service(Home="old-password")
        self.assertTrue(svc.save("Home", "right-one")["ok"])
        self.assertEqual(svc.backend.profiles, {"Home": "right-one"})

    def test_a_mistyped_password_does_not_replace_the_saved_one(self):
        svc = self.service(Home="right-one")
        self.assertFalse(svc.save("Home", "mistyped-1")["ok"])
        self.assertEqual(svc.backend.profiles, {"Home": "right-one"})

    def test_a_mistyped_password_does_not_end_the_connection(self):
        """Of the network that the box is on, also when that has the name of the box and so is not in the list of the page."""
        for box in ("my-box", "Home"):
            with unittest.mock.patch.object(wifi, "hotspot_name", lambda: box):
                svc = self.service(Home="right-one")
                svc.backend.active = "Home"
                result = svc.save("Home", "mistyped-1")
            self.assertEqual((result["ok"], svc.backend.active, svc.backend.profiles), (False, "Home", {"Home": "right-one"}), box)


class ForgetAndStateTests(unittest.TestCase):
    def test_forget_removes_a_saved_network(self):
        svc = wifi.WifiService(wifi.FakeWifi(saved={"Office": "office-pass"}))
        svc.forget("Office")
        self.assertNotIn("Office", svc.backend.saved)

    def test_forget_refuses_an_unknown_network(self):
        svc = wifi.WifiService(wifi.FakeWifi())
        with self.assertRaises(ApiError):
            svc.forget("Nope")

    def test_state_reports_the_mode(self):
        self.assertEqual(wifi.WifiService(wifi.FakeWifi(ethernet=True)).state()["mode"], "ethernet")
        self.assertEqual(wifi.WifiService(wifi.FakeWifi(current="Office")).state()["mode"], "wifi")
        self.assertEqual(wifi.WifiService(wifi.FakeWifi()).state()["mode"], "none")
        svc = wifi.WifiService(wifi.FakeWifi())
        svc.backend.hotspot = True
        self.assertEqual(svc.state()["mode"], "hotspot")

    def test_nearby_marks_saved_networks(self):
        svc = wifi.WifiService(wifi.FakeWifi(nearby=NEARBY, saved={"Office": "office-pass"}))
        marks = {n["name"]: n["saved"] for n in svc.nearby()}
        self.assertTrue(marks["Office"])
        self.assertFalse(marks["Home-WiFi"])


    def test_the_own_hotspot_is_not_a_network_nearby(self):
        """While the hotspot is on, the scan of the box finds itself. When it is off, it is a router with the name of the box."""
        own = {"name": "my-box", "signal": 100, "secure": True}
        svc = wifi.WifiService(wifi.FakeWifi(nearby=[own, *NEARBY]), store=FakeStore())
        others = [n["name"] for n in NEARBY]
        with unittest.mock.patch.object(wifi, "hotspot_name", lambda: "my-box"):
            for on, wanted in ((True, others), (False, ["my-box", *others])):
                svc.backend.hotspot = on
                self.assertEqual([n["name"] for n in svc.everything()["nearby"]], wanted, on)
                self.assertEqual([n["name"] for n in svc.nearby()], wanted, on)


class FakeStore:
    def __init__(self, allowed=True, password="stored-pass1"):
        self.allowed = allowed
        self.password = password
        self.requests = 0
        self.changed = lambda: None

    def get_allowed(self):
        return self.allowed

    def set_allowed(self, on):
        self.allowed = on

    def has_password(self):
        return self.password is not None

    def set_password(self, password):
        self.password = password

    def request_start(self, chosen=True):
        self.requests += 1


class HotspotSettingsTests(unittest.TestCase):
    def service(self, allowed=True, password="stored-pass1"):
        backend = wifi.FakeWifi(nearby=NEARBY)
        store = FakeStore(allowed=allowed, password=password)
        return wifi.WifiService(backend, store=store), store

    def test_turning_on_needs_allowed_and_a_password(self):
        svc, store = self.service(allowed=False)
        with self.assertRaises(ApiError):
            svc.set_hotspot_on(True)
        svc2, _ = self.service(allowed=True, password=None)
        with self.assertRaises(ApiError):
            svc2.set_hotspot_on(True)

    def test_turning_on_asks_the_watcher_to_start_it(self):
        svc, store = self.service()
        svc.set_hotspot_on(True)
        self.assertEqual(store.requests, 1)

    def test_turning_off_stops_it_now(self):
        svc, _ = self.service()
        svc.backend.hotspot = True
        svc.set_hotspot_on(False)
        self.assertFalse(svc.backend.hotspot)

    def test_forbidding_the_hotspot_stops_it(self):
        svc, store = self.service()
        svc.backend.hotspot = True
        svc.set_hotspot_allowed(False)
        self.assertFalse(store.allowed)
        self.assertFalse(svc.backend.hotspot)

    def test_allowing_needs_a_password(self):
        svc, store = self.service(allowed=False, password=None)
        with self.assertRaises(ApiError):
            svc.set_hotspot_allowed(True)
        self.assertFalse(store.allowed)

    def test_password_must_be_8_to_63(self):
        svc, _ = self.service()
        with self.assertRaises(ApiError):
            svc.set_hotspot_password("short")
        svc.set_hotspot_password("new-password-1")
        self.assertEqual(svc.store.password, "new-password-1")

    def test_changing_the_password_restarts_a_running_hotspot(self):
        svc, store = self.service()
        svc.backend.hotspot = True
        svc.set_hotspot_password("new-password-1")
        self.assertEqual(store.requests, 1)

    def test_state_reports_allowed_and_password(self):
        svc, _ = self.service(allowed=False)
        status = svc.state()["hotspot"]
        self.assertFalse(status["allowed"])
        self.assertTrue(status["has_password"])

    def test_watcher_never_starts_a_disallowed_hotspot(self):
        svc, store = self.service(allowed=False)
        clock = {"now": 1000.0}
        watcher = wifi.Watcher(svc, fallback_seconds=60, clock=lambda: clock["now"])
        watcher.tick()
        clock["now"] += 600
        self.assertEqual(watcher.tick(), "disabled")
        self.assertFalse(svc.backend.hotspot)


class WatcherTests(unittest.TestCase):
    def make(self, **kwargs):
        clock = {"now": 1000.0}
        backend = wifi.FakeWifi(nearby=NEARBY, **kwargs)
        service = wifi.WifiService(backend)
        watcher = wifi.Watcher(service, fallback_seconds=60, clock=lambda: clock["now"])
        watcher.tick()  # the first tick starts the offline timer
        return backend, watcher, clock

    def test_hotspot_starts_only_after_the_fallback_time(self):
        backend, watcher, clock = self.make()
        clock["now"] += 59
        self.assertEqual(watcher.tick(), "none")
        self.assertFalse(backend.hotspot)
        clock["now"] += 1
        self.assertEqual(watcher.tick(), "hotspot")
        self.assertTrue(backend.hotspot)

    def test_hotspot_stops_when_ethernet_comes_back(self):
        backend, watcher, clock = self.make()
        clock["now"] += 60
        watcher.tick()
        backend.ethernet = True
        self.assertEqual(watcher.tick(), "ethernet")
        self.assertFalse(backend.hotspot)

    def test_a_connection_resets_the_offline_timer(self):
        backend, watcher, clock = self.make()
        watcher.tick()
        clock["now"] += 50
        backend.current = "Office"
        watcher.tick()
        backend.current = None
        clock["now"] += 30
        self.assertEqual(watcher.tick(), "none")  # the 30 s count starts again
        self.assertFalse(backend.hotspot)

    def test_forced_hotspot_stays_on_while_wifi_is_up(self):
        backend, watcher, clock = self.make(current="Office")
        backend.start_hotspot()
        watcher.forced = True
        clock["now"] += 10
        self.assertEqual(watcher.tick(), "wifi")
        self.assertTrue(backend.hotspot)

    def test_hotspot_retries_saved_networks_and_stops_on_success(self):
        backend, watcher, clock = self.make(saved={"Office": "office-pass"})
        clock["now"] += 60
        watcher.tick()
        self.assertTrue(backend.hotspot)
        clock["now"] += wifi.RETRY_SECONDS
        watcher.tick()
        self.assertFalse(backend.hotspot)
        self.assertEqual(backend.current, "Office")


def profile_text(ssid, *security):
    """What nmcli says about one saved network. An open one has no security, and then no lines for it."""
    names = wifi.PROFILE_FIELDS.split(",")
    return "".join(f"{name}:{value}\n" for name, value in zip(names, (ssid, *security)))


class OneRadio(wifi.NmcliWifi):
    """The real nmcli code, with an nmcli that behaves like a Pi with one radio: a hotspot or a network, not both."""

    def __init__(self, reachable=()):
        self.active = None          # the profile on the radio
        self.reachable = set(reachable)
        self.log = []

    def _run(self, args, timeout=60):
        line = " ".join(args)
        if line == f"-t -f {wifi.CONNECTION_FIELDS} connection show":
            return 0, "".join(f"{name}:{name}:{kind}:{priority}:{'activated' if name == self.active else ''}\n" for name, kind, priority in (
                ("home-profile", "802-11-wireless", 100), (wifi.HOTSPOT_CON, "802-11-wireless", 0), ("cable", "802-3-ethernet", 0)))
        if line.startswith("-s -t -m multiline -f 802-11-wireless.ssid,"):
            return 0, profile_text("my-box" if args[-1] == wifi.HOTSPOT_CON else "Home", "secret-pass", "wpa-psk")
        if line.startswith("device wifi hotspot"):
            self.active = wifi.HOTSPOT_CON
            self.log.append("hotspot on")
            return 0, ""
        if line.startswith("connection down"):
            if self.active != args[-1]:
                return 10, "not active"
            self.active = None
            self.log.append("hotspot off")
            return 0, ""
        if line.startswith("connection up"):
            self.active = args[-1] if args[-1] in self.reachable else None
            return (0, "") if self.active else (4, "network not found")
        return 0, ""


class HotspotOnThePiTests(unittest.TestCase):
    """The automatic hotspot stopped 5 seconds after its start, because the box took it for a joined network."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.dns = Path(self.dir.name) / "dnsmasq-shared.d" / "dac-captive.conf"
        for name, value in (("hotspot_name", lambda: "my-box"), ("settings.hotspot_password", lambda: "hot-spot-pass"),
                            ("DNS_CAPTIVE_CONF", str(self.dns))):
            patch = unittest.mock.patch(f"dac.network.{name}", value)
            patch.start()
            self.addCleanup(patch.stop)
        self.clock = 1000.0

    def make(self, **kwargs):
        backend = OneRadio(**kwargs)
        service = wifi.WifiService(backend, store=FakeStore(allowed=True, password="hot-spot-pass"))
        return backend, service, wifi.Watcher(service, fallback_seconds=60, clock=lambda: self.clock)

    def run_for(self, watcher, seconds):
        for _ in range(seconds // 5):
            watcher.tick()
            self.clock += 5

    def test_it_stays_on(self):
        backend, service, watcher = self.make()
        self.run_for(watcher, 280)
        self.assertEqual(backend.log, ["hotspot on"])
        state = service.state()
        self.assertEqual((state["mode"], state["current"], state["saved"]), ("hotspot", None, ["Home"]))

    def test_it_ends_when_a_saved_network_is_back(self):
        backend, service, watcher = self.make()
        self.run_for(watcher, 200)
        backend.reachable.add("home-profile")
        self.run_for(watcher, 300)
        self.assertEqual(service.state()["mode"], "wifi")

    def test_it_is_back_after_a_retry_that_failed(self):
        backend, _, watcher = self.make()
        while len(backend.log) < 2 and self.clock < 1500:
            self.run_for(watcher, 5)
        self.assertEqual(backend.log, ["hotspot on", "hotspot on"])  # on again in the same tick, not in the next one
        self.assertEqual(self.clock, 1000 + 60 + wifi.RETRY_SECONDS + 5)
        self.run_for(watcher, 200)
        self.assertTrue(backend.hotspot)

    def test_turned_off_in_the_middle_of_a_tick(self):
        for moment in range(1, 4):
            backend, _, watcher = self.make()
            self.run_for(watcher, 200)
            real, asked = backend._run, []

            def run(args, timeout=60):
                asked.append(args)
                if len(asked) == moment:
                    backend.active = None  # by somebody at a terminal
                return real(args, timeout)
            backend._run = run
            self.run_for(watcher, 50)
            self.assertFalse(backend.hotspot, f"back at once, turned off at question {moment}")
            self.run_for(watcher, 30)
            self.assertTrue(backend.hotspot)

    def test_the_reset_button_keeps_an_automatic_hotspot_on(self):
        backend, _, watcher = self.make(reachable=["home-profile"])
        self.run_for(watcher, 100)
        watcher.ask_for_hotspot()
        self.run_for(watcher, 1000)
        self.assertEqual(backend.log, ["hotspot on"])
        self.assertTrue(backend.hotspot)

    def test_after_the_user_turns_it_off_there_is_time_to_join_a_network(self):
        backend, service, watcher = self.make()
        self.run_for(watcher, 200)
        service.set_hotspot_on(False)
        self.run_for(watcher, 55)
        self.assertFalse(backend.hotspot)
        self.run_for(watcher, 20)  # nothing was joined: it is needed again
        self.assertTrue(backend.hotspot)

    def test_no_retry_while_somebody_uses_the_setup_page(self):
        backend, _, watcher = self.make(reachable=["home-profile"])
        watcher.setup_page_used = lambda: used
        used = 1000.0 + 350
        self.run_for(watcher, 520)
        self.assertEqual(backend.active, wifi.HOTSPOT_CON)
        self.run_for(watcher, 30)
        self.assertEqual(backend.active, "home-profile")

    def test_after_a_new_name_the_old_hotspot_is_not_a_saved_network(self):
        backend, service, _ = self.make()
        with unittest.mock.patch.object(wifi, "hotspot_name", lambda: "a-new-name"):
            self.assertEqual(service.state()["saved"], ["Home"])

    def test_after_a_new_name_the_running_hotspot_has_the_old_one(self):
        """It gets the new name at its next start. Until then the old one is what a phone sees, and what the box finds."""
        backend, service, _ = self.make()
        backend.start_hotspot()
        backend.scan = lambda rescan=True: [{"name": name, "signal": 50, "secure": True} for name in ("my-box", "a-new-name")]
        with unittest.mock.patch.object(wifi, "hotspot_name", lambda: "a-new-name"):
            self.assertEqual(service.state()["hotspot"]["name"], "my-box")
            self.assertEqual([[n["name"] for n in nearby] for nearby in (service.everything()["nearby"], service.nearby())], [["a-new-name"]] * 2)
            backend.stop_hotspot()
            self.assertEqual(service.state()["hotspot"]["name"], "a-new-name")

    def test_a_restarted_watcher_still_looks_for_the_saved_networks(self):
        backend, service, _ = self.make(reachable=["home-profile"])
        backend.start_hotspot()
        self.run_for(wifi.Watcher(service, fallback_seconds=60, clock=lambda: self.clock), 320)
        self.assertEqual(service.state()["mode"], "wifi")

    def test_a_hotspot_the_user_asked_for_is_not_ended_by_an_old_retry_time(self):
        backend, _, watcher = self.make(reachable=["home-profile"])
        self.run_for(watcher, 400)            # an automatic one, ended by a retry
        self.assertEqual(backend.active, "home-profile")
        backend.start_hotspot()
        watcher.forced = True
        self.clock += 1000
        self.run_for(watcher, 1000)
        self.assertTrue(backend.hotspot)

    def test_a_network_that_refuses_leaves_the_hotspot_on(self):
        backend, service, _ = self.make()
        backend.start_hotspot()
        answer = service.switch("Home")
        self.assertFalse(answer["ok"])
        self.assertIn("Still on the hotspot", answer["error"])
        self.assertTrue(backend.hotspot)

    def test_every_name_leads_to_the_setup_page(self):
        backend, _, _ = self.make()
        backend.start_hotspot()
        self.assertEqual(self.dns.read_text(encoding="utf-8"), "address=/#/10.42.0.1\n")

    def test_a_folder_that_cannot_be_written_does_not_stop_the_hotspot(self):
        backend, _, _ = self.make()
        self.dns.parent.write_text("a file is in the way", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(backend.start_hotspot())


class NmcliOutputTests(unittest.TestCase):
    LIST = ("Home\\: up:u1:802-11-wireless:-5:activated\nOffice:u2:802-11-wireless:90:\nWired connection 1:u3:802-3-ethernet:0:{}\n"
            "device-hotspot:u4:802-11-wireless:0:{}\nlo:u5:loopback:0:activated\n")

    def look(self, ethernet="", hotspot="", profiles=lambda wanted: [("", "", "")] * len(wanted)):
        return wifi.Look(wifi.parse_connections(self.LIST.format(ethernet, hotspot)), profiles)

    def test_ethernet_is_connected_only_when_up(self):
        self.assertEqual([self.look(ethernet=state).ethernet for state in ("activated", "activating", "")], [True, False, False])

    def test_the_hotspot_is_no_joined_network(self):
        look = wifi.Look(wifi.parse_connections("device-hotspot:u4:802-11-wireless:0:activated"), None)
        self.assertEqual((look.hotspot, look.wifi, look.current), (True, False, None))  # and nobody asked for names

    def test_names_and_order(self):
        asked = []

        def profiles(wanted):
            asked.append([c["uuid"] for c in wanted])
            return [("Home: 5", "pw", "wpa-psk"), ("", "", "")]
        look = self.look(profiles=profiles)
        self.assertEqual((look.current, look.saved), ("Home: 5", {"Office": None, "Home: 5": "pw"}))
        self.assertEqual(asked, [["u1", "u2"]])  # once, and not for the hotspot

    def test_several_profiles_in_one_answer(self):
        """An open network has one line instead of three, or two empty ones: the names after it must still be right."""
        text = "\n".join((profile_text("Home: 5", "pw\\1:x", "wpa-psk"), profile_text("Cafe"), profile_text("Bar", "", ""), profile_text("Last", "pw3", "sae")))
        self.assertEqual(wifi.parse_profiles(text, 4),
                         [("Home: 5", "pw\\1:x", "wpa-psk"), ("Cafe", "", ""), ("Bar", "", ""), ("Last", "pw3", "sae")])
        self.assertIsNone(wifi.parse_profiles(text, 3))
        self.assertIsNone(wifi.parse_profiles("", 1))

    def test_a_profile_that_has_just_gone_does_not_hide_the_others(self):
        backend = wifi.NmcliWifi()

        def run(args, timeout=60):
            return (10, "no such connection") if "u1" in args else (0, profile_text("Office", "pw", "wpa-psk"))
        with unittest.mock.patch.object(backend, "_run", run):
            self.assertEqual(backend._profiles([{"uuid": "u1"}, {"uuid": "u2"}]), [("", "", ""), ("Office", "pw", "wpa-psk")])

    def test_the_first_look_of_the_page_takes_three_questions(self):
        """It took fifteen, and a scan of 4 seconds."""
        backend = OneRadio()
        backend.active, asked, real = "home-profile", [], backend._run

        def run(args, timeout=60):
            asked.append(" ".join(args))
            return real(args, timeout)
        backend._run = run
        with unittest.mock.patch.object(wifi, "hotspot_name", lambda: "my-box"):
            answer = wifi.WifiService(backend, store=FakeStore()).everything()
        self.assertEqual((answer["mode"], answer["current"], len(asked)), ("wifi", "Home", 3), asked)
        self.assertTrue(asked[-1].endswith("--rescan no"))

    def test_hotspot_command_uses_the_given_name_and_no_shell(self):
        argv = wifi.hotspot_command("right-password", "volodymyr-pi-dac-2")
        self.assertEqual(argv[argv.index("ssid") + 1], "volodymyr-pi-dac-2")
        self.assertEqual(argv[argv.index("password") + 1], "right-password")
        self.assertTrue(all(isinstance(part, str) for part in argv))

    def test_captive_dns_sends_every_name_to_the_hotspot(self):
        self.assertEqual(wifi.captive_dns_conf().strip(), "address=/#/10.42.0.1")


class CaptiveRoutingTests(unittest.TestCase):
    def setUp(self):
        from dac.api import captive
        self.captive = captive

    def test_setup_page_and_its_files_are_served(self):
        self.assertEqual(self.captive.decide("GET", "/"), ("redirect", "http://10.42.0.1/network.html"))
        self.assertEqual(self.captive.decide("GET", "/network.html"), ("file", "/network.html"))
        self.assertEqual(self.captive.decide("GET", "/style.css"), ("file", "/style.css"))

    def test_wifi_api_is_served(self):
        self.assertEqual(self.captive.decide("POST", "/api/network/save"), ("api", None))
        self.assertEqual(self.captive.decide("GET", "/api/network"), ("api", None))
        self.assertEqual(self.captive.decide("POST", "/api/network/hotspot"), ("api", None))
        self.assertEqual(self.captive.decide("POST", "/api/network/hotspot-password"), ("api", None))

    def test_port_80_and_port_8443_serve_the_same_wi_fi_routes(self):
        from dac.api import wifi
        self.assertIs(self.captive.API_ROUTES, wifi.ROUTES)

    def ask(self, address, path, method="GET", **headers):
        connection = http.client.HTTPConnection(*address, timeout=5)
        self.addCleanup(connection.close)
        connection.request(method, path, headers=headers)
        return connection.getresponse().status

    def page(self, guests):
        page = self.captive.CaptiveServer(port=0, host="127.0.0.1", guests=ipaddress.ip_network(guests))
        self.addCleanup(page.server_close)
        self.addCleanup(page.shutdown)
        return page.server_address

    def test_only_a_page_in_use_holds_up_the_search_for_a_network(self):
        watcher = wifi.Watcher(wifi.WifiService(wifi.FakeWifi()))
        watcher.setup_page_used = actions.setup_page_used
        address = self.page("127.0.0.0/8")
        with unittest.mock.patch.object(actions, "_setup_page_used", None), unittest.mock.patch.object(helper, "call", fakes.ask_directly), \
                unittest.mock.patch.object(actions.wifi, "backend", wifi.FakeWifi()):
            self.assertEqual([self.ask(address, path) for path in ("/", "/hotspot-detect.html", "/network.html")], [302, 302, 200])
            helper.call("network")  # the app, not the setup page
            self.assertFalse(watcher.setup_page_in_use(time.monotonic()))
            self.assertEqual(self.ask(address, "/api/network"), 200)
            self.assertTrue(watcher.setup_page_in_use(time.monotonic()))
            self.assertFalse(watcher.setup_page_in_use(time.monotonic() + wifi.QUIET_SECONDS + 1))

    def test_only_guests_of_the_hotspot_are_answered(self):
        """The setup page has no login. The rest of the home network can send something to the address of the hotspot too."""
        with unittest.mock.patch.object(helper, "call") as call:
            address = self.page("10.42.0.0/24")
            self.assertEqual([self.ask(address, path) for path in ("/", "/api/network", "/anything")], [403] * 3)
            self.assertEqual(self.ask(address, "/api/network/forget", "POST"), 403)
            address = self.page("127.0.0.0/8")
            self.assertEqual(self.ask(address, "/api/network/scan", "POST", Origin="https://bad.example"), 403)
            # while the hotspot is on, every name leads to the box: a page that is still open on the phone could use that
            self.assertEqual(self.ask(address, "/api/network/scan", "POST", Host="bad.example", Origin="http://bad.example"), 403)
            self.assertEqual([self.ask(address, "/api/network", Host=host) for host in ("bad.example", "[")], [403, 403])
            lengths = {length: self.ask(address, "/api/network/scan", "POST", **{"Content-Length": length}) for length in ("-1", "-5", "abc", "99999")}
            self.assertEqual(lengths, {"-1": 400, "-5": 400, "abc": 400, "99999": 413})
        call.assert_not_called()

    def short(self, **options):
        server = self.captive.ShortAddressServer(8443, **{"port": 0, "host": "127.0.0.1", **options})
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address

    def answer(self, address, path="/", method="GET", **headers):
        connection = http.client.HTTPConnection(*address, timeout=5)
        self.addCleanup(connection.close)
        connection.request(method, path, headers=headers)
        answer = connection.getresponse()
        return answer.status, answer.getheader("Location"), answer.read()

    def test_the_short_address_leads_to_the_app(self):
        with unittest.mock.patch("socket.gethostname", return_value="Kitchen"):
            address = self.short()
            for host, target in (("kitchen.local", "kitchen.local"), ("KITCHEN.local:80", "kitchen.local"), ("kitchen", "kitchen"),
                                 ("kitchen-2.local", "kitchen-2.local"),  # the network has two of them
                                 ("127.0.0.1", "127.0.0.1"), ("kitchen.fritz.box", "127.0.0.1"), ("10.9.8.7", "127.0.0.1")):
                self.assertEqual(self.answer(address, Host=host), (302, f"https://{target}:8443/", b""), host)
            self.assertEqual(self.answer(address, method="HEAD")[0], 302)

    def test_the_short_address_leads_nowhere_else(self):
        with unittest.mock.patch("socket.gethostname", return_value="kitchen"):
            address = self.short()
            for host in ("bad.example", "kitchen.bad.example", "kitchen.local.bad.example", "kitchen.local@bad.example", "bad.example/kitchen.local",
                         "bad.example#kitchen.local", "kitchen.local:80@bad.example", "xkitchen.local", "kitchen.local.local", "[", "", "[::1]",
                         "bad.example\\kitchen.local", "kitchen.local\tbad.example", "kitchen-x.local"):
                self.assertEqual(self.answer(address, "//bad.example/?x=1", Host=host)[:2], (302, "https://127.0.0.1:8443/"), host)

    def test_the_home_network_gets_no_setup_page_at_the_short_address(self):
        with unittest.mock.patch.object(helper, "call") as call:
            address = self.short()
            for path in ("/network.html", "/network.js", "/api/network", "/style.css"):
                status, target, body = self.answer(address, path)
                self.assertEqual((status, body), (302, b""), path)
                self.assertTrue(target.endswith(":8443/"), target)
            for method, path in self.captive.API_ROUTES:
                self.assertIn(self.answer(address, path, method)[0], (302, 501), (method, path))
        call.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "only Linux has more than one address of its own to try it with")
    def test_both_servers_share_the_port(self):
        with unittest.mock.patch.object(self.captive, "HOTSPOT_ADDRESS", "127.0.0.2"):
            first = self.captive.CaptiveServer(port=0, host="127.0.0.2", guests=ipaddress.ip_network("127.0.0.0/8"))
            self.addCleanup(first.server_close)
            self.addCleanup(first.shutdown)
            port = first.server_address[1]
            self.short(port=port, host="0.0.0.0")
            self.assertEqual(self.answer(("127.0.0.2", port))[1], "http://127.0.0.2/network.html")
            self.assertEqual(self.answer(("127.0.0.1", port))[1], "https://127.0.0.1:8443/")

    def test_the_start_of_both_servers(self):
        made, done = [], threading.Event()
        with unittest.mock.patch.object(self.captive, "CaptiveServer", lambda: made.append("hotspot")), \
                unittest.mock.patch.object(self.captive, "ShortAddressServer", lambda port: (made.append(port), done.set())):
            self.captive.start(9443)
            self.assertTrue(done.wait(5))
        self.assertEqual(made, ["hotspot", 9443])

    def test_a_port_that_is_taken_stops_nothing(self):
        """The hotspot first; each of them waits until the port is free, and the app does not wait for them."""
        tries, started = [], []

        def busy(name, times):
            def server():
                tries.append(name)
                if tries.count(name) <= times:
                    raise OSError(98, "Address already in use")
                started.append(name)
            return server

        with unittest.mock.patch("builtins.print") as told:
            self.captive._start(busy("hotspot", 2), "the hotspot", wait=0)
            self.captive._start(busy("short", 1), "the short address", wait=0)
        self.assertEqual((tries, started), (["hotspot"] * 3 + ["short"] * 2, ["hotspot", "short"]))
        self.assertEqual(told.call_count, 2)  # once for each

    def test_anything_else_redirects_to_the_setup_page(self):
        self.assertEqual(self.captive.decide("GET", "/settings.html"), ("redirect", "http://10.42.0.1/network.html"))
        self.assertEqual(self.captive.decide("GET", "/hotspot-detect.html"), ("redirect", "http://10.42.0.1/network.html"))
        self.assertEqual(self.captive.decide("GET", "/api/status"), ("redirect", "http://10.42.0.1/network.html"))
        self.assertEqual(self.captive.decide("DELETE", "/api/network"), ("redirect", "http://10.42.0.1/network.html"))


class PriorityAndSwitchTests(unittest.TestCase):
    def service(self, current=None):
        backend = wifi.FakeWifi(nearby=NEARBY, saved={"Home-WiFi": "home-pass12", "Office": "office-pass"}, current=current)
        return wifi.WifiService(backend)

    def test_move_up_makes_a_network_preferred(self):
        svc = self.service()
        svc.move("Office", "up")
        self.assertEqual(list(svc.backend.saved), ["Office", "Home-WiFi"])

    def test_move_down_lowers_a_network(self):
        svc = self.service()
        svc.move("Home-WiFi", "down")
        self.assertEqual(list(svc.backend.saved), ["Office", "Home-WiFi"])

    def test_move_at_the_edge_is_refused_and_changes_nothing(self):
        svc = self.service()
        with self.assertRaises(ApiError) as failed:
            svc.move("Home-WiFi", "up")
        self.assertEqual(failed.exception.status, 409)
        self.assertEqual(list(svc.backend.saved), ["Home-WiFi", "Office"])

    def test_move_rejects_bad_direction_and_unknown_network(self):
        svc = self.service()
        with self.assertRaises(ApiError):
            svc.move("Office", "sideways")
        with self.assertRaises(ApiError):
            svc.move("Nope", "up")

    def test_switch_joins_the_chosen_saved_network(self):
        svc = self.service(current="Home-WiFi")
        result = svc.switch("Office")
        self.assertTrue(result["ok"])
        self.assertEqual(svc.backend.current, "Office")

    def test_switch_goes_back_when_the_network_refuses(self):
        svc = self.service(current="Home-WiFi")
        svc.backend.saved["Office"] = "wrong-password"
        result = svc.switch("Office")
        self.assertFalse(result["ok"])
        self.assertEqual(svc.backend.current, "Home-WiFi")

    def test_switch_refuses_unsaved_networks(self):
        svc = self.service()
        with self.assertRaises(ApiError):
            svc.switch("Cafe Free")


class ScanModeTests(unittest.TestCase):
    def test_first_load_uses_the_cached_scan_and_scan_again_rescans(self):
        backend = wifi.FakeWifi(nearby=NEARBY)
        service = wifi.WifiService(backend)
        service.nearby(rescan=False)
        self.assertEqual(backend.calls, ["cached"])
        service.nearby()
        self.assertEqual(backend.calls, ["cached", "rescan"])


class SoloistCheckTests(unittest.TestCase):
    def test_check_result(self):
        from dac import soloist
        self.assertEqual(soloist.parse_check("newer\n"), "newer")
        self.assertEqual(soloist.parse_check("up-to-date"), "up-to-date")
        self.assertIsNone(soloist.parse_check(""))
        self.assertIsNone(soloist.parse_check("garbage"))


class SoloistSectionTests(unittest.TestCase):
    """The Settings section shows only when Spotify is on and Soloist is installed."""

    def check(self, spotify, installed_ok):
        from dac import sources
        from dac import soloist
        with unittest.mock.patch.object(sources.settings, "is_on", lambda key: {"SPOTIFY_ENABLED": spotify}[key] == "yes"), \
                unittest.mock.patch.object(sources, "installed", return_value=installed_ok):
            return soloist.available()

    def test_shown_when_spotify_on_and_installed(self):
        self.assertTrue(self.check("yes", True))

    def test_hidden_when_spotify_off(self):
        self.assertFalse(self.check("no", True))

    def test_hidden_when_soloist_not_installed(self):
        self.assertFalse(self.check("yes", False))


class NmcliSwitchAndPriorityTests(unittest.TestCase):
    """The Pi's nmcli calls: a saved network is activated by its profile; priorities keep the profile valid."""

    def setUp(self):
        self.backend = wifi.NmcliWifi()
        self.profiles = [
            {"name": "netplan-home", "ssid": "home", "psk": "pw1", "priority": 100},
            {"name": "iPhone (Volodymyr )", "ssid": "iPhone (Volodymyr )", "psk": "pw2", "priority": 90},
        ]
        self.calls = []

    @staticmethod
    def look(profiles):
        """The names stand for the ids of NetworkManager here."""
        connections = [{"name": p["name"], "uuid": p["name"], "type": "802-11-wireless", "priority": p["priority"], "state": ""} for p in profiles]
        return wifi.Look(connections, lambda wanted: [(p["ssid"], p["psk"], p.get("key_mgmt", "")) for p in profiles])

    def fake_run(self, args, timeout=60):
        self.calls.append(args)
        return 0, ""

    def test_saved_network_is_activated_by_its_profile(self):
        with unittest.mock.patch.object(self.backend, "look", return_value=self.look(self.profiles)), \
                unittest.mock.patch.object(self.backend, "_run", side_effect=self.fake_run):
            self.assertTrue(self.backend.connect("home", "pw1"))
        self.assertEqual(self.calls, [["connection", "up", "uuid", "netplan-home"]])

    def test_new_network_is_joined_with_its_password(self):
        with unittest.mock.patch.object(self.backend, "look", return_value=self.look(self.profiles)), \
                unittest.mock.patch.object(self.backend, "_run", side_effect=self.fake_run):
            self.assertTrue(self.backend.connect("cafe", "secret"))
        self.assertEqual(self.calls, [["device", "wifi", "connect", "cafe", "password", "secret"]])

    def test_priority_change_sets_key_management_and_priorities(self):
        with unittest.mock.patch.object(self.backend, "look", return_value=self.look(self.profiles)), \
                unittest.mock.patch.object(self.backend, "_run", side_effect=self.fake_run):
            self.backend.move("iPhone (Volodymyr )", -1)
        self.assertEqual(self.calls, [
            ["connection", "modify", "uuid", "iPhone (Volodymyr )", "802-11-wireless-security.key-mgmt", "wpa-psk",
             "connection.autoconnect-priority", "100"],
            ["connection", "modify", "uuid", "netplan-home", "802-11-wireless-security.key-mgmt", "wpa-psk",
             "connection.autoconnect-priority", "90"],
        ])

    def test_refused_priority_change_is_reported(self):
        def refuse(args, timeout=60):
            return 8, "802-11-wireless-security.key-mgmt: property is missing"
        with unittest.mock.patch.object(self.backend, "look", return_value=self.look(self.profiles)), \
                unittest.mock.patch.object(self.backend, "_run", side_effect=refuse):
            with self.assertRaises(ApiError):
                self.backend.move("iPhone (Volodymyr )", -1)


    def test_refused_change_puts_back_the_profiles_already_changed(self):
        calls = []

        def refuse_home(args, timeout=60):
            calls.append(args)
            if args[:4] == ["connection", "modify", "uuid", "netplan-home"] and "connection.autoconnect-priority" in args:
                return 8, "refused"
            return 0, ""
        with unittest.mock.patch.object(self.backend, "look", return_value=self.look(self.profiles)), \
                unittest.mock.patch.object(self.backend, "_run", side_effect=refuse_home):
            with self.assertRaises(ApiError):
                self.backend.move("iPhone (Volodymyr )", -1)
        # iPhone moves up first (written as 100), then home is refused; iPhone is put back to its old 90
        self.assertIn(["connection", "modify", "uuid", "iPhone (Volodymyr )", "connection.autoconnect-priority", "90"], calls)

    def test_profile_with_its_own_key_management_is_not_changed(self):
        profiles = [dict(p, key_mgmt="sae") for p in self.profiles]
        with unittest.mock.patch.object(self.backend, "look", return_value=self.look(profiles)), \
                unittest.mock.patch.object(self.backend, "_run", side_effect=self.fake_run):
            self.backend.move("iPhone (Volodymyr )", -1)
        for call in self.calls:
            self.assertNotIn("802-11-wireless-security.key-mgmt", call)


class SavedOrderTests(unittest.TestCase):
    def test_state_lists_saved_networks_in_priority_order(self):
        with unittest.mock.patch.object(wifi, "hotspot_name", lambda: "my-box"):
            state = wifi.WifiService(wifi.FakeWifi(saved={"toya": "pw", "iPhone (Volodymyr )": "pw2"})).state()
        self.assertEqual(state["saved"], ["toya", "iPhone (Volodymyr )"])


class WatchTests(unittest.TestCase):
    """The thread of the helper around the Watcher: when it looks, and when it leaves NetworkManager alone."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        monitor = self.dir / "nmcli"
        monitor.write_text(f"#!/bin/sh\necho $$ >> {self.dir}/monitors\nexec tail -n 0 -f {self.dir}/news\n")
        monitor.chmod(0o755)
        (self.dir / "news").touch()
        for target, name, value in ((paths, "HOTSPOT_REQUEST", self.dir / "request"), (wifi, "SETTLE_SECONDS", 0.05), (wifi, "TICK_SECONDS", 0.05),
                                    (wifi, "AGAIN_SECONDS", 0.05), (wifi, "hotspot_name", lambda: "my-box")):
            patch = unittest.mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        path = unittest.mock.patch.dict(os.environ, {"PATH": f"{self.dir}{os.pathsep}{os.environ['PATH']}"})
        path.start()
        self.addCleanup(path.stop)
        self.backend, self.store = wifi.FakeWifi(current="Home", saved={"Home": "pw"}), FakeStore()
        service = wifi.WifiService(self.backend, store=self.store)
        self.watcher = wifi.Watcher(service, fallback_seconds=0)
        self.ticks, tick = 0, self.watcher.tick

        def counted():
            self.ticks += 1
            return tick()
        self.watcher.tick = counted
        self.busy = threading.RLock()
        self.watch = wifi.Watch(service, self.watcher, self.busy)

    def start(self):
        self.watch.start()
        self.addCleanup(self.watch.close)
        self.assertTrue(fakes.until(lambda: self.ticks))

    def monitors(self):
        return len((self.dir / "monitors").read_text().split()) if (self.dir / "monitors").exists() else 0

    def test_with_a_network_it_sleeps_until_something_changes(self):
        self.start()
        self.assertTrue(fakes.until(self.monitors))
        time.sleep(0.4)
        before = self.ticks
        time.sleep(0.4)
        self.assertEqual(self.ticks, before)
        self.backend.current = None
        while not self.backend.hotspot and self.ticks < before + 50:  # tail may not have opened the file yet
            with open(self.dir / "news", "a", encoding="utf-8") as handle:
                handle.write("wlan0: disconnected\n")
            time.sleep(0.1)
        self.assertTrue(self.backend.hotspot)

    def test_the_app_and_the_reset_button_ask_for_the_hotspot(self):
        self.start()
        for ask in (self.store.request_start, (self.dir / "request").touch):
            ask()
            self.assertTrue(fakes.until(lambda: self.backend.hotspot))
            self.assertTrue(self.watcher.forced)
            time.sleep(0.3)
            self.assertTrue(self.backend.hotspot)  # although there is a network
            self.assertFalse((self.dir / "request").exists())
            self.backend.stop_hotspot()
            self.assertTrue(fakes.until(lambda: not self.watcher.forced))

    def test_a_new_password_does_not_make_the_hotspot_stay(self):
        """One that started by itself goes on looking for a saved network."""
        self.backend.current = None
        self.start()
        self.assertTrue(fakes.until(lambda: self.backend.hotspot))
        for forced in (False, True):
            with self.busy:
                self.watcher.forced = forced
                self.watcher.service.set_hotspot_password("new-password-1")
            starts = self.backend.calls.count("start_hotspot")
            self.assertTrue(fakes.until(lambda: self.backend.calls.count("start_hotspot") > starts or self.backend.hotspot))
            time.sleep(0.2)
            self.assertEqual((self.backend.hotspot, self.watcher.forced), (True, forced))

    def test_a_hotspot_that_is_not_allowed(self):
        self.store.allowed, self.backend.hotspot = False, True
        self.start()
        self.assertTrue(fakes.until(lambda: not self.backend.hotspot))
        (self.dir / "request").touch()
        time.sleep(0.3)
        self.assertEqual((self.backend.hotspot, self.monitors()), (False, 0))
        self.store.allowed, self.backend.current = True, None
        self.store.changed()  # it was allowed in the app
        self.assertTrue(fakes.until(lambda: self.backend.hotspot))

    def test_a_hotspot_that_does_not_start_is_not_tried_at_once(self):
        """NetworkManager tells about each try too."""
        news = unittest.mock.MagicMock(stdout=["device-hotspot: connection profile created"])
        self.backend.current, self.backend.start_hotspot = None, lambda: self.watch._hear(news)
        with unittest.mock.patch.object(wifi, "TICK_SECONDS", 0.5), unittest.mock.patch.object(wifi, "SETTLE_SECONDS", 0.001):
            self.start()
            time.sleep(0.8)
        self.assertLessEqual(self.ticks, 3)

    def test_the_hotspot_is_allowed_in_the_terminal(self):
        """"sudo dac settings" writes the setting, and nobody rings."""
        self.store.allowed, self.backend.current = False, None
        with unittest.mock.patch.object(wifi, "IDLE_SECONDS", 0.2):
            self.start()
            self.store.allowed = True
            self.assertTrue(fakes.until(lambda: self.backend.hotspot))

    def test_it_waits_for_a_change_by_the_user(self):
        with self.busy:
            self.watch.start()
            self.addCleanup(self.watch.close)
            time.sleep(0.2)
            self.assertEqual(self.ticks, 0)
        self.assertTrue(fakes.until(lambda: self.ticks))

    def test_a_monitor_that_ends_is_started_again(self):
        (self.dir / "nmcli").write_text(f"#!/bin/sh\necho $$ >> {self.dir}/monitors\n")
        with unittest.mock.patch.object(wifi, "IDLE_SECONDS", 0.05):
            self.start()
            self.assertTrue(fakes.until(lambda: self.monitors() > 2))

    def test_an_error_does_not_end_it(self):
        with unittest.mock.patch.object(self.backend, "look", side_effect=[OSError("broken"), OSError("broken"), self.backend] + [self.backend] * 999), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            self.watch.start()
            self.addCleanup(self.watch.close)
            self.assertTrue(fakes.until(lambda: self.ticks > 2))
            self.assertEqual(errors.getvalue().count("Traceback"), 1)


if __name__ == "__main__":
    unittest.main()
