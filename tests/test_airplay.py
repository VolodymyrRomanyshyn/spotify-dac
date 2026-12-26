"""AirPlay: the volume of the Apple device and the level of the box are one."""
import contextlib
import io
import json
import os
import queue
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

from dac import audio, helper  # noqa: E402
from dac.sources import airplay  # noqa: E402
from dac.system import ApiError  # noqa: E402

STEP = 100 / 16


def decibel(percent):
    return percent * 0.3 - 30 if percent else -144.0


class IPhone:
    """An iPhone and the receiver, as recorded on 2026-12-26 with AirPlay/1005.13 and shairport-sync 4.3.7: it sends its own level
    twice when it connects, and moves by 1/16 for each "volume up" or "volume down". The receiver reports only what changed, and
    not that a device has left."""

    def __init__(self, source, level):
        self.source, self.level = source, float(level)
        self.obeys, self.loses, self.seconds, self.lag, self.step, self.commands = True, 0, 0, 0, STEP, []
        self.receiver = 1  # its address on the bus
        self.state = {"Client": "", "Active": False, "Available": False, "Volume": -24.0}
        self._reports = queue.Queue()
        source._remote.send, source._ask = self.command, lambda: dict(self.state)
        threading.Thread(target=self._report, daemon=True).start()

    def close(self):
        self._reports.put(None)

    def _report(self):
        for at, properties in iter(self._reports.get, None):
            time.sleep(max(0, at - time.monotonic()))
            self.source.heard(properties, self.receiver)

    def new_receiver(self):
        """It starts again, and reports the level that it begins with."""
        self.receiver += 1
        self.state = {"Client": "", "Active": False, "Available": False, "Volume": 0.0}
        self.set(Volume=-24.0)

    def set(self, **properties):
        changed = {name: value for name, value in properties.items() if self.state[name] != value}
        self.state.update(changed)
        if changed:
            self._reports.put((time.monotonic() + self.lag, changed))

    def connect(self, remote=True):
        self.set(Client="fe80::1")
        self.set(Active=True)
        for _ in range(2):
            self.tell()
        if remote:
            self.set(Available=True)

    def disconnect(self):
        self.set(Active=False)

    def tell(self):
        self.set(Volume=decibel(self.level))

    def choose(self, *levels):
        for level in levels:
            self.level = float(level)
            self.tell()

    def command(self, direction):
        self.commands.append(direction)
        time.sleep(self.seconds)
        if self.loses:
            self.loses -= 1
        elif self.obeys:
            self.level = min(100.0, max(0.0, self.level + direction * self.step))
            self.tell()
        return True


class AirPlayCase(test_player.PlayerCase):
    own = 90  # the level of the iPhone before it connects

    def before_start(self):
        for name, seconds in (("START_SECONDS", 0.2), ("AGAIN_SECONDS", 0.1), ("ANSWER_SECONDS", 0.1), ("ECHO_SECONDS", 0.4), ("STREAM_SECONDS", 0.05)):
            patch = unittest.mock.patch.object(airplay, name, seconds)
            patch.start()
            self.addCleanup(patch.stop)
        self.airplay_on = True

    def setUp(self):
        super().setUp()
        self.iphone = IPhone(self.p.airplay, self.own)
        self.addCleanup(self.iphone.close)
        self.levels = []  # every level that the box ever had
        set_level = self.p.level.set
        self.p.level.set = lambda percent: (self.levels.append(percent), set_level(percent))

    def near(self, percent):
        return abs(self.iphone.level - percent) <= STEP / 2 + 0.1

    def connect(self, **more):
        """An iPhone that plays, after the first seconds."""
        self.p.sound.stream("shairport-sync")
        self.iphone.connect(**more)
        time.sleep(0.4)


class TogetherTests(AirPlayCase):
    def test_a_device_that_connects_gets_the_level_of_the_box(self):
        self.p.sound.stream("shairport-sync", level=80)
        self.iphone.connect()
        self.is_soon(lambda: self.near(25))
        self.is_soon(lambda: self.p.sound.levels("shairport") == {"shairport-sync": 25})
        self.stays(lambda: self.level() == 25 and self.near(25), 0.8)
        self.assertEqual(self.iphone.commands, [-1] * 10)
        self.assertEqual(self.levels, [])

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
        for seconds, lag in ((0.02, 0), (0.05, 0.03)):
            self.iphone.seconds, self.iphone.lag = seconds, lag
            self.connect()
            self.p.set_volume(90)
            self.is_soon(lambda: self.iphone.level > 50)
            self.levels.clear()
            self.iphone.choose(10)
            time.sleep(0.8)
            self.assertEqual((self.levels, self.level(), self.near(10)), ([10], 10, True))

    def test_up_and_down_in_the_app(self):
        """The steps are slow, and their reports come late: none of them may count as a choice."""
        for seconds, lag in ((0.05, 0.02), (0.1, 0.05), (0.02, 0.15)):  # the last one: later than ANSWER_SECONDS
            self.iphone.seconds, self.iphone.lag = seconds, lag
            self.connect()
            self.p.set_volume(90)
            time.sleep(0.25)
            self.p.set_volume(10)
            time.sleep(2)
            self.stays(lambda: self.level() == 10 and self.near(10), 0.3)
            self.assertEqual(set(self.levels), {90, 10})

    def test_the_sound_does_not_wait_for_the_device(self):
        self.connect()
        self.iphone.seconds = 0.5
        self.p.set_volume(90)
        time.sleep(0.05)
        self.p.set_volume(10)
        started = time.monotonic()
        self.is_soon(lambda: self.p.sound.levels("shairport") == {"shairport-sync": 10})
        self.assertLess(time.monotonic() - started, 0.3)

    def test_slow_steps_when_a_device_connects(self):
        self.iphone.seconds = 0.08  # longer than the first seconds, together
        self.connect()
        self.is_soon(lambda: self.near(25))
        self.assertEqual((self.levels, self.level()), ([], 25))

    def test_a_level_that_the_receiver_has_already(self):
        """It reports nothing then."""
        self.iphone.state["Volume"] = -15.0
        self.iphone.level = 50.0
        self.connect()
        self.is_soon(lambda: self.near(25))
        self.p.set_volume(75)
        self.is_soon(lambda: self.near(75))

    def test_a_little_less_on_a_loud_device_is_not_louder_here(self):
        self.connect(remote=False)
        self.iphone.choose(80, 65, 45)
        self.is_soon(lambda: self.level() == 12)  # half of both
        self.iphone.choose(55)
        self.is_soon(lambda: self.level() == 22)
        self.iphone.choose(10)
        self.is_soon(lambda: self.level() == 10)
        self.iphone.choose(40)  # together from here on
        self.is_soon(lambda: self.level() == 40)

    def test_a_device_with_larger_steps(self):
        self.iphone.step, self.iphone.level = 8.0, 50.0
        self.connect()
        self.p.set_volume(75)
        self.is_soon(lambda: abs(self.iphone.level - 75) <= 8)
        time.sleep(0.5)
        self.assertEqual((set(self.levels), self.level()), ({75}, 75))
        self.assertLess(len(self.iphone.commands), 15)

    def test_the_receiver_starts_again(self):
        """By itself after an error, or because of an update. It begins at 20%, and nobody chose that."""
        self.connect()
        self.p.set_volume(75)
        self.is_soon(lambda: self.near(75))
        self.iphone.new_receiver()
        self.stays(lambda: self.level() == 75, 0.4)
        self.iphone.level = 90.0
        self.connect()
        self.is_soon(lambda: self.near(75))
        self.assertEqual(set(self.levels), {75})

    def test_the_receiver_is_turned_off_and_on(self):
        self.connect()
        self.p.turn_airplay(False)
        self.p.turn_airplay(True)
        self.iphone.new_receiver()
        self.stays(lambda: self.level() == 25, 0.3)

    def test_airplay_is_turned_on_twice(self):
        """In a second browser: the device goes on, and says nothing new."""
        self.connect()
        self.p.turn_airplay(True)
        self.p.set_volume(80)
        self.is_soon(lambda: self.near(80))
        self.iphone.choose(60)
        self.is_soon(lambda: self.level() == 60)

    def test_airplay_does_not_stop(self):
        self.connect()
        with unittest.mock.patch.object(helper, "call", side_effect=ApiError(502, "no")), self.assertRaises(ApiError):
            self.p.turn_airplay(False)
        self.p.set_volume(80)
        self.is_soon(lambda: self.near(80))

    def test_a_pause(self):
        self.connect()
        self.iphone.disconnect()  # looks the same
        time.sleep(0.05)
        self.iphone.commands.clear()
        self.p.set_volume(80)
        self.stays(lambda: not self.iphone.commands, 0.3)  # it may play somewhere else now
        self.iphone.set(Active=True)
        self.is_soon(lambda: self.near(80))
        time.sleep(0.12)  # AGAIN_SECONDS, less than START_SECONDS
        self.iphone.choose(50)
        self.is_soon(lambda: self.level() == 50)

    def test_steps_that_get_lost(self):
        self.connect()
        self.iphone.loses = airplay.MAX_MISSES - 1
        self.p.set_volume(75)
        self.is_soon(lambda: self.near(75))
        self.stays(lambda: self.level() == 75, 0.5)

    def test_a_device_that_does_not_obey(self):
        self.iphone.obeys = False
        self.connect()
        self.is_soon(lambda: len(self.iphone.commands) == airplay.MAX_MISSES)
        self.assertEqual(self.level(), 25)
        self.p.set_volume(40)
        self.is_soon(lambda: len(self.iphone.commands) == 2 * airplay.MAX_MISSES)
        self.stays(lambda: len(self.iphone.commands) == 2 * airplay.MAX_MISSES, 0.5)
        self.iphone.choose(20)
        self.is_soon(lambda: self.level() == 20)

    def test_a_device_without_remote_control(self):
        self.connect(remote=False)
        self.assertEqual((self.level(), self.iphone.commands), (25, []))
        self.iphone.choose(20, 70)
        self.is_soon(lambda: self.level() == 70)

    def test_a_device_that_connects_again(self):
        self.connect()
        self.iphone.disconnect()
        time.sleep(0.05)
        self.p.set_volume(50)
        self.iphone.level = 100.0
        self.connect()
        self.is_soon(lambda: self.near(50))
        self.assertEqual((self.level(), self.levels), (50, [50]))

    def test_a_device_that_connects_again_at_its_level(self):
        self.connect()
        self.iphone.disconnect()
        time.sleep(0.1)
        self.p.set_volume(75)
        self.connect()
        self.is_soon(lambda: self.near(75))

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
        self.p.airplay.heard({"Volume": -3.0})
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
        self.assertEqual(self.device.step(75), (1, 0))
        self.assertEqual(self.device.changed({"Volume": -15.0}, 75), None)
        self.device.found({"Client": "", "Active": False, "Available": False, "Volume": -24.0})
        self.assertIsNone(self.device.level)

    def test_every_pair_of_levels_ends(self):
        """It never goes back and forth, whatever level the device has."""
        for own in (0, 1, 3.1, 20, 33.33, 50, 96.9, 97.9, 100):
            for wanted in range(101):
                self.device.found({"Client": "x", "Active": True, "Available": True, "Volume": decibel(own)})
                level, ways = airplay.percent_of(decibel(own)), set()
                for _ in range(20):
                    way = self.device.step(wanted)[0]
                    if not way:
                        break
                    ways.add(way)
                    self.device.sent(True)
                    level = min(100, max(0, level + way * STEP))
                    self.assertIsNone(self.device.changed({"Volume": decibel(level)}, wanted))
                self.assertLessEqual(len(ways), 1)
                self.assertLessEqual(abs(level - wanted), STEP / 2 + 0.01, (own, wanted))

    def test_larger_steps_do_not_go_back_and_forth(self):
        level, sent = 50, 0
        self.device.found({"Client": "x", "Active": True, "Available": True, "Volume": decibel(level)})
        while sent < 50 and (way := self.device.step(54)[0]):
            sent += 1
            self.device.sent(True)
            level += way * 8.75
            self.assertIsNone(self.device.changed({"Volume": decibel(level)}, 54))
        self.assertEqual(sent, 1 + airplay.MAX_TURNS)

    def test_an_answer_that_comes_late_is_no_choice(self):
        self.device.found({"Client": "x", "Active": True, "Available": True, "Volume": -15.0})
        self.assertEqual(self.device.step(75)[0], 1)
        self.device.sent(True)
        self.assertEqual(self.device.step(75), (0, 1))  # not before the answer
        self.now += 1.5
        self.assertEqual(self.device.step(75)[0], 1)
        self.device.sent(True)
        self.assertIsNone(self.device.changed({"Volume": decibel(56.25)}, 75))
        self.assertIsNone(self.device.changed({"Volume": decibel(62.5)}, 75))
        self.assertEqual(self.device.changed({"Volume": decibel(68.75)}, 75), 69)

    def test_an_answer_before_the_call_returns(self):
        self.device.found({"Client": "x", "Active": True, "Available": True, "Volume": -15.0})
        self.device.step(75)
        self.now += 10
        self.assertIsNone(self.device.changed({"Volume": decibel(56.25)}, 75))
        self.device.sent(True)
        self.assertEqual(self.device.step(75)[0], 1)


class EventTests(unittest.TestCase):
    LINE = {"type": "signal", "sender": ":1.10", "member": "PropertiesChanged", "payload": {"type": "sa{sv}as", "data": [
        "org.gnome.ShairportSync", {"Volume": {"type": "d", "data": -15.0}, "Loudness": {"type": "b", "data": False}}, []]}}

    def test_changes(self):
        self.assertEqual(airplay.changes(json.dumps(self.LINE)), ({"Volume": -15.0}, ":1.10"))
        remote = {"payload": {"data": ["org.gnome.ShairportSync.RemoteControl", {"Available": {"type": "b", "data": True}}, []]}}
        self.assertEqual(airplay.changes(json.dumps(remote))[0], {"Available": True})
        # its volume is in percent, and wrong
        other = {"payload": {"data": ["org.gnome.ShairportSync.AdvancedRemoteControl", {"Volume": {"type": "i", "data": 3}}, []]}}
        self.assertEqual(airplay.changes(json.dumps(other))[0], {})
        for line in ("", "x", "[]", "{}", '{"payload": null}', '{"payload": {"data": [1]}}', '{"payload": {"data": ["a", 5]}}'):
            self.assertEqual(airplay.changes(line), ({}, None))

    def test_the_programs(self):
        """With a busctl that answers as the one of rpi-2 does."""
        with tempfile.TemporaryDirectory() as folder:
            program, log = Path(folder) / "busctl", Path(folder) / "log"
            found = {"org.gnome.ShairportSync": {"Active": {"data": True}, "Volume": {"data": -20.0}},
                     "org.gnome.ShairportSync.RemoteControl": {"Available": {"data": True}, "Client": {"data": "x"}}}
            program.write_text("#!/bin/sh\ncase \"$*\" in\n*monitor) sleep 0.8; echo x; echo '" + json.dumps(self.LINE) + "'; exec sleep 60 ;;\n" + "".join(
                "*GetNameOwner*) echo '{\"data\": [\":1.10\"]}' ;;\n" * (name == "org.gnome.ShairportSync") + f"*'GetAll s {name}') echo '{json.dumps({'data': [values]})}' ;;\n" for name, values in found.items())
                + f"*) echo \"$*\" >> '{log}' ;;\nesac\n")
            program.chmod(0o755)
            chosen = []
            sound = unittest.mock.Mock(levels=lambda name: {})
            source = airplay.AirPlay(sound, lambda: 60, chosen.append)
            with unittest.mock.patch.object(airplay, "in_session", lambda *command: list(command)), \
                    unittest.mock.patch.object(airplay, "service_runs", lambda name: True), \
                    unittest.mock.patch.object(airplay, "feature_on", lambda name: True), \
                    unittest.mock.patch.dict(os.environ, PATH=f"{folder}{os.pathsep}{os.environ['PATH']}"), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                thread = threading.Thread(target=source.follow, daemon=True)
                thread.start()
                self.addCleanup(source.close)
                self.assertTrue(until(lambda: chosen == [50]), out.getvalue())
                self.assertEqual([source.bring_device() for _ in range(2)][0], 0)
                remote = source._remote._process
                source.close()
                thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertIsNotNone(remote.poll())  # and nothing is left
            self.assertEqual(out.getvalue(), "")
            call = "--user call org.gnome.ShairportSync /org/gnome/ShairportSync org.gnome.ShairportSync.RemoteControl VolumeUp"
            self.assertEqual(log.read_text().splitlines(), [call])

    def test_a_program_that_sends_nothing(self):
        for program, seconds in (("exit 1", 5), ("sleep 60", 0.2), ("echo 1", 5)):
            with unittest.mock.patch.object(airplay, "in_session", lambda *command: ["sh", "-c", program]), \
                    unittest.mock.patch.object(airplay, "CALL_SECONDS", seconds):
                remote = airplay.Remote()
                self.assertFalse(remote.send(1))
                self.assertFalse(remote.send(-1))
                remote.close()

    def test_answers_that_are_broken(self):
        source = airplay.AirPlay(unittest.mock.Mock(), lambda: 25)
        with unittest.mock.patch.object(airplay, "in_session", lambda *command: list(command)):
            for answer in ("", "x", "{}", '{"data": []}', '{"data": [5]}', "null"):
                with unittest.mock.patch.object(airplay, "run", lambda command: (0, answer, "")):
                    self.assertEqual(source._ask(), {}, answer)
                    source._owner()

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
