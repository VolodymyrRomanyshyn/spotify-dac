"""AirPlay: the volume of the Apple device and the level of the box are one."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import test_player  # noqa: E402
from fakes import until  # noqa: E402

from dac import audio  # noqa: E402
from dac.sources import airplay  # noqa: E402

STEP = 100 / 16


def decibel(percent):
    return percent * 0.3 - 30 if percent else -144.0


class IPhone:
    """Behaves as recorded on 2026-12-26 with AirPlay/1005.13: it sends its own level twice when it connects, moves by 1/16 for
    each "volume up" or "volume down", and reports every new level."""

    def __init__(self, source, level):
        self.source, self.level = source, float(level)
        self.obeys, self.steps, self.loses, self.seconds, self.commands = True, 0, 0, 0, []
        source._send = self.command

    def connect(self, remote=True):
        self.source.heard({"Client": "fe80::1"})
        self.source.heard({"Active": True})
        for _ in range(2):
            self.tell()
        if remote:
            self.source.heard({"Available": True})

    def disconnect(self):
        self.source.heard({"Available": False, "Client": ""})

    def tell(self):
        self.source.heard({"Volume": decibel(self.level)})

    def choose(self, *levels):
        for level in levels:
            self.level = float(level)
            self.tell()

    def command(self, count):
        self.commands.append(count)
        for _ in range(abs(count) if self.obeys else 0):
            time.sleep(self.seconds)
            if self.loses:
                self.loses -= 1
                continue
            before, self.level = self.level, min(100.0, max(0.0, self.level + (STEP if count > 0 else -STEP)))
            self.steps += 1
            if self.level != before:
                self.tell()


class AirPlayCase(test_player.PlayerCase):
    own = 90  # the level of the iPhone before it connects

    def before_start(self):
        for name, seconds in (("START_SECONDS", 0.3), ("ARRIVE_SECONDS", 0.1), ("ECHO_SECONDS", 0.4), ("STREAM_SECONDS", 0.05)):
            patch = unittest.mock.patch.object(airplay, name, seconds)
            patch.start()
            self.addCleanup(patch.stop)
        self.airplay_on = True

    def setUp(self):
        super().setUp()
        self.iphone = IPhone(self.p.airplay, self.own)

    def near(self, percent):
        return abs(self.iphone.level - percent) <= STEP / 2

    def connect(self, **more):
        """An iPhone that plays, after the first seconds."""
        self.p.sound.stream("shairport-sync")
        self.iphone.connect(**more)
        time.sleep(0.45)


class TogetherTests(AirPlayCase):
    def test_a_device_that_connects_gets_the_level_of_the_box(self):
        self.p.sound.stream("shairport-sync", level=80)
        self.iphone.connect()
        self.is_soon(lambda: self.near(25))
        self.is_soon(lambda: self.p.sound.levels("shairport") == {"shairport-sync": 25})
        self.stays(lambda: self.level() == 25 and self.near(25), 0.8)
        self.assertEqual(self.iphone.steps, 10)

    def test_the_device_changes_all(self):
        self.connect()
        self.iphone.choose(33.33, 40, 60.4)
        self.is_soon(lambda: self.level() == 60 and self.p.sound.levels("shairport") == {"shairport-sync": 60})
        self.is_soon(lambda: self.mpv.volume == 60)
        self.stays(lambda: self.level() == 60 and self.iphone.level == 60.4, 0.5)

    def test_the_app_moves_the_device(self):
        self.connect()
        for level in (80, 10, 100, 0, 50):
            self.p.set_volume(level)
            self.is_soon(lambda: self.near(level))
            self.stays(lambda: self.level() == level, 0.1)

    def test_the_slider_of_the_app(self):
        """Many levels in a short time, and a device that needs a moment for each step."""
        self.connect()
        self.iphone.seconds = 0.01
        for level in range(25, 91, 3):
            self.p.set_volume(level)
            time.sleep(0.01)
        self.is_soon(lambda: self.near(88))
        self.stays(lambda: self.level() == 88 and self.near(88), 0.6)

    def test_silence_on_the_device(self):
        self.connect()
        self.iphone.choose(0)
        self.is_soon(lambda: self.level() == 0)
        self.p.set_volume(30)
        self.is_soon(lambda: self.near(30))
        self.stays(lambda: self.level() == 30, 0.2)

    def test_the_user_goes_the_other_way_while_the_device_is_moved(self):
        self.connect()
        self.iphone.seconds = 0.03
        self.p.set_volume(90)
        self.is_soon(lambda: self.iphone.level > 50)
        self.iphone.choose(10)
        time.sleep(1)
        self.assertTrue(self.near(self.p.level.percent), (self.iphone.level, self.p.level.percent))
        self.assertLess(self.p.level.percent, 75)  # not back at 90
        self.is_soon(lambda: self.level() == self.p.level.percent)

    def test_steps_that_get_lost(self):
        self.connect()
        self.iphone.loses = 3
        self.p.set_volume(75)
        self.is_soon(lambda: self.near(75))
        self.stays(lambda: self.level() == 75, 0.5)

    def test_a_device_that_does_not_obey(self):
        self.iphone.obeys = False
        self.connect()
        time.sleep(0.3)
        self.assertEqual(len(self.iphone.commands), airplay.MAX_TRIES)
        self.assertEqual(self.level(), 25)
        self.p.set_volume(40)
        self.is_soon(lambda: len(self.iphone.commands) == 2 * airplay.MAX_TRIES)
        self.stays(lambda: len(self.iphone.commands) == 2 * airplay.MAX_TRIES, 0.3)
        self.iphone.choose(55)
        self.is_soon(lambda: self.level() == 55)

    def test_a_device_without_remote_control(self):
        self.connect(remote=False)
        self.assertEqual((self.level(), self.iphone.commands), (25, []))
        self.iphone.choose(70)
        self.is_soon(lambda: self.level() == 70)

    def test_a_device_that_connects_again(self):
        self.connect()
        self.iphone.disconnect()
        self.p.set_volume(50)
        self.iphone.level = 100.0
        self.connect()
        self.is_soon(lambda: self.near(50))
        self.assertEqual(self.level(), 50)

    def test_spotify_changes_the_device_too(self):
        self.connect()
        self.phone.change(volume=61)
        self.is_soon(lambda: self.level() == 61 and self.near(61))

    def test_airplay_is_turned_off(self):
        self.connect()
        self.p.turn_airplay(False)
        self.iphone.commands.clear()
        self.p.set_volume(80)
        self.stays(lambda: not self.iphone.commands, 0.3)
        self.iphone.choose(10)  # the end of a connection may still bring something
        self.stays(lambda: self.level() == 80, 0.2)

    def test_a_volume_without_a_device(self):
        self.iphone.choose(80)
        self.stays(lambda: self.level() == 25, 0.2)

    def test_a_stream_that_keeps_its_level(self):
        """PipeWire does not take it: it is not asked for ever."""
        self.p.sound.set_volume = lambda name, percent: self.p.sound.given.append(percent)
        self.p.sound.stream("shairport-sync")
        self.is_soon(lambda: len(self.p.sound.given) == airplay.STREAM_TRIES)
        self.stays(lambda: len(self.p.sound.given) == airplay.STREAM_TRIES)


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.device = airplay.Device(lambda: self.now)

    def test_percent(self):
        self.assertEqual([round(airplay.percent_of(v)) for v in (-144, -30, -24, -20, -15, 0)], [0, 0, 20, 33, 50, 100])

    def test_found(self):
        """After a restart of the web interface the box keeps its level, and moves the device."""
        self.device.found({"Client": "x", "Active": True, "Available": True, "Volume": -15.0})
        self.assertEqual(self.device.steps(75)[0], 4)
        self.assertEqual(self.device.changed({"Volume": -15.0}), None)
        self.device.found({"Client": "", "Active": False, "Available": False, "Volume": -24.0})
        self.assertIsNone(self.device.level)

    def test_every_pair_of_levels_ends(self):
        """It never goes back and forth, whatever level the device has."""
        for own in (0, 1, 3.1, 20, 33.33, 50, 96.9, 97.9, 100):
            for wanted in range(101):
                self.device.found({"Client": "x", "Available": True, "Volume": decibel(own)})
                level = airplay.percent_of(decibel(own))
                for _ in range(3):
                    count = self.device.steps(wanted)[0]
                    if not count:
                        break
                    level = min(100, max(0, level + count * STEP))
                    self.assertIsNone(self.device.changed({"Volume": decibel(level)}))
                self.assertEqual(count, 0)
                self.assertLessEqual(abs(level - wanted), STEP / 2 + 0.01, (own, wanted))

    def test_a_choice_on_the_way_is_no_answer(self):
        self.device.found({"Client": "x", "Available": True, "Volume": 0.0})
        self.assertEqual(self.device.steps(25)[0], -12)
        self.assertIsNone(self.device.changed({"Volume": decibel(93.75)}))
        self.assertEqual(self.device.changed({"Volume": decibel(60)}), 60)

    def test_an_answer_that_comes_late_is_no_choice(self):
        self.device.found({"Client": "x", "Available": True, "Volume": -15.0})
        self.assertEqual(self.device.steps(75)[0], 4)
        self.now += 2
        self.assertIsNone(self.device.changed({"Volume": decibel(56.25)}))
        self.now += 2
        self.assertEqual(self.device.changed({"Volume": decibel(62.5)}), 62)


class EventTests(unittest.TestCase):
    LINE = {"type": "signal", "member": "PropertiesChanged", "payload": {"type": "sa{sv}as", "data": [
        "org.gnome.ShairportSync", {"Volume": {"type": "d", "data": -15.0}, "Loudness": {"type": "b", "data": False}}, []]}}

    def test_changes(self):
        self.assertEqual(airplay.changes(json.dumps(self.LINE)), {"Volume": -15.0})
        remote = {"payload": {"data": ["org.gnome.ShairportSync.RemoteControl", {"Available": {"type": "b", "data": True}}, []]}}
        self.assertEqual(airplay.changes(json.dumps(remote)), {"Available": True})
        # its volume is in percent, and wrong
        other = {"payload": {"data": ["org.gnome.ShairportSync.AdvancedRemoteControl", {"Volume": {"type": "i", "data": 3}}, []]}}
        self.assertEqual(airplay.changes(json.dumps(other)), {})
        for line in ("", "x", "[]", "{}", '{"payload": null}', '{"payload": {"data": [1]}}', '{"payload": {"data": ["a", 5]}}'):
            self.assertEqual(airplay.changes(line), {})

    def test_the_programs(self):
        """With a busctl that answers as the one of rpi-2 does."""
        with tempfile.TemporaryDirectory() as folder:
            program, log = Path(folder) / "busctl", Path(folder) / "log"
            found = {"org.gnome.ShairportSync": {"Active": {"data": True}, "Volume": {"data": -20.0}},
                     "org.gnome.ShairportSync.RemoteControl": {"Available": {"data": True}, "Client": {"data": "x"}}}
            program.write_text("#!/bin/sh\ncase \"$*\" in\n*monitor) sleep 0.8; echo; echo '" + json.dumps(self.LINE) + "'; exec sleep 60 ;;\n" + "".join(
                f"*'GetAll s {name}') echo '{json.dumps({'data': [values]})}' ;;\n" for name, values in found.items())
                + f"*) echo \"$*\" >> '{log}' ;;\nesac\n")
            program.chmod(0o755)
            chosen = []
            sound = unittest.mock.Mock(levels=lambda name: {})
            source = airplay.AirPlay(sound, chosen.append)
            with unittest.mock.patch.object(airplay, "in_session", lambda *command: list(command)), \
                    unittest.mock.patch.object(airplay, "service_runs", lambda name: True), \
                    unittest.mock.patch.object(airplay, "feature_on", lambda name: True), \
                    unittest.mock.patch.dict(os.environ, PATH=f"{folder}{os.pathsep}{os.environ['PATH']}"), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                thread = threading.Thread(target=source.follow)
                thread.start()
                self.assertTrue(until(lambda: chosen == [50]), out.getvalue())
                source.bring(lambda: 75)
                source.close()
                thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(out.getvalue(), "")
            call = "--user call org.gnome.ShairportSync /org/gnome/ShairportSync org.gnome.ShairportSync.RemoteControl VolumeUp"
            self.assertEqual(log.read_text().splitlines(), [call] * 4)

    def test_the_level_of_a_stream(self):
        text = ("Sink Input #7\n\tCorked: yes\n\tVolume: front-left: 16384 /  25% / -36.12 dB,   front-right: 16384 /  25% / -36.12 dB\n"
                "\t        balance 0.00\n\tapplication.name = \"Shairport Sync\"\n"
                "Sink Input #9\n\tCorked: no\n\tVolume: mono: 65536 / 100% / 0.00 dB\n\tapplication.name = \"soloist\"\n")
        sound = audio.Sound()
        self.assertEqual(sound.levels("shairport"), {})
        with unittest.mock.patch.object(audio, "run", lambda *args: (0, text, "")), unittest.mock.patch.object(audio, "in_session"):
            sound.look()
        self.assertEqual((sound.levels("shairport"), sound.levels("soloist")), ({"7": 25}, {"9": 100}))
        self.assertEqual((sound.plays("shairport"), sound.plays("soloist")), (False, True))


class FilesTests(unittest.TestCase):
    def test_the_receiver_reads_our_file(self):
        unit = (ROOT / "files/systemd/spotify-dac-airplay.service").read_text()
        name = unit.split("shairport-sync -c /opt/spotify-dac/current/")[1].split()[0]
        text = (ROOT / name).read_text()
        for setting in ('ignore_volume_control = "yes"', 'dbus_service_bus = "session"', 'mpris_service_bus = "session"'):
            self.assertIn(setting, text)

if __name__ == "__main__":
    unittest.main()
