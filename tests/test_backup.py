"""Tests for bin/dac-backup in a folder that stands for the disk of a box, with a systemctl that only writes down."""
import json
import os
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "bin" / "dac-backup"

SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$LOG"
case "$1 $2" in
  "is-enabled nespi-fan"|"is-enabled spotify-dac-airplay") echo disabled ;;
  "is-enabled "*) echo enabled ;;
  "is-active nespi-fan") echo inactive ;;
  "is-active "*) echo active ;;
esac
"""


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "disk"
        self.log = Path(self.temp.name) / "systemctl.log"
        tools = Path(self.temp.name) / "tools"
        tools.mkdir()
        (tools / "systemctl").write_text(SYSTEMCTL)
        (tools / "systemctl").chmod(0o755)
        self.env = dict(os.environ, SPOTIFY_DAC_ROOT=str(self.root), LOG=str(self.log), PATH=f"{tools}:/usr/bin:/bin")
        for name, text in {"etc/spotify-dac/config": 'DEVICE_NAME="Kitchen"\n', "etc/spotify-dac/radio.json": "[1]",
                           "var/lib/soloist/settings/login": "the login", "var/lib/spotify-dac/volume.json": "{}",
                           "opt/spotify-dac/web/server.py": "old code", "usr/local/bin/soloist": "old soloist",
                           "usr/local/sbin/dac-update": "old updater", "etc/systemd/system/soloist.service": "old unit",
                           "etc/systemd/system/spotify-dac-web.service": "u", "etc/systemd/system/nespi-power.service": "u",
                           "etc/systemd/system/nespi-fan.service": "u", "etc/systemd/system/spotify-dac-airplay.service": "u",
                           "boot/firmware/config.txt": "dtoverlay=old\n", "etc/netplan/90-home.yaml": "home, old password",
                           "etc/hostname": "not part of the project"}.items():
            self.write(name, text)
        (self.root / "etc/spotify-dac/config").chmod(0o640)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def read(self, name):
        return (self.root / name).read_text()

    def tool(self, *args, code=0, answer=""):
        done = subprocess.run([sys.executable, str(TOOL), *args], env=self.env, capture_output=True, text=True, input=answer)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def stored(self):
        return sorted((self.root / "var/backups/spotify-dac").glob("*"))

    def test_everything_comes_back(self):
        self.tool()
        for name, text in {"etc/spotify-dac/config": "broken", "var/lib/soloist/settings/login": "", "opt/spotify-dac/web/server.py": "new",
                           "opt/spotify-dac/web/new_file.py": "new", "usr/local/bin/soloist": "new", "usr/local/sbin/dac-status": "new",
                           "etc/systemd/system/soloist.service": "new"}.items():
            self.write(name, text)
        (self.root / "etc/spotify-dac/radio.json").unlink()
        self.tool("--restore", "latest", "--yes")
        self.assertEqual(self.read("etc/spotify-dac/config"), 'DEVICE_NAME="Kitchen"\n')
        self.assertEqual(stat.S_IMODE((self.root / "etc/spotify-dac/config").stat().st_mode), 0o640)
        self.assertEqual(self.read("etc/spotify-dac/radio.json"), "[1]")
        self.assertEqual(self.read("var/lib/soloist/settings/login"), "the login")
        self.assertEqual(self.read("opt/spotify-dac/web/server.py"), "old code")
        self.assertEqual(self.read("usr/local/bin/soloist"), "old soloist")
        self.assertEqual(self.read("etc/systemd/system/soloist.service"), "old unit")
        for later in ("opt/spotify-dac/web/new_file.py", "usr/local/sbin/dac-status"):
            self.assertFalse((self.root / later).exists(), later)
        left = [p for p in self.root.rglob("*") if "restore" in p.name]
        self.assertEqual(left, [])

    def test_the_services_are_as_they_were(self):
        self.tool()
        self.log.write_text("")
        self.tool("--restore", "latest", "--yes")
        calls = self.log.read_text().splitlines()
        stop = next(call for call in calls if call.startswith("stop"))
        self.assertIn("soloist", stop)
        self.assertNotIn("nespi-power", stop)  # it keeps the case powered
        for call in ("daemon-reload", "enable soloist", "restart soloist", "restart nespi-power", "disable nespi-fan"):
            self.assertIn(call, calls)
        self.assertNotIn("restart nespi-fan", calls)
        self.assertNotIn("restart spotify-dac-airplay", calls)

    def test_only_root_can_read_it_and_it_holds_only_our_files(self):
        self.tool()
        path, = self.stored()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        with tarfile.open(path) as tar:
            self.assertNotIn("etc/hostname", tar.getnames())

    def test_a_restore_can_be_undone(self):
        self.tool()
        self.write("etc/spotify-dac/config", "the state before the restore")
        first = self.stored()[0].name
        self.tool("--restore", first, "--yes")
        self.assertEqual(len(self.stored()), 2)
        self.tool("--restore", next(p.name for p in self.stored() if p.name != first), "--yes")
        self.assertEqual(self.read("etc/spotify-dac/config"), "the state before the restore")

    def test_the_networks_only_when_asked_and_later_ones_stay(self):
        self.tool()
        self.write("etc/netplan/90-home.yaml", "home, new password")
        self.write("etc/netplan/91-phone.yaml", "phone")
        name = self.stored()[0].name
        self.tool("--restore", name, "--yes")
        self.assertEqual(self.read("etc/netplan/90-home.yaml"), "home, new password")
        self.tool("--restore", name, "--yes", "--wifi")
        self.assertEqual(self.read("etc/netplan/90-home.yaml"), "home, old password")
        self.assertEqual(self.read("etc/netplan/91-phone.yaml"), "phone")

    def test_a_changed_boot_file_asks_for_a_restart(self):
        self.tool()
        self.assertNotIn("sudo reboot", self.tool("--restore", "latest", "--yes"))
        self.write("boot/firmware/config.txt", "dtoverlay=new\n")
        self.assertIn("sudo reboot", self.tool("--restore", "latest", "--yes"))
        self.assertEqual(self.read("boot/firmware/config.txt"), "dtoverlay=old\n")

    def test_a_no_changes_nothing(self):
        self.tool()
        self.write("etc/spotify-dac/config", "changed")
        self.tool("--restore", "latest", code=1, answer="no\n")
        self.assertEqual(self.read("etc/spotify-dac/config"), "changed")

    def test_a_damaged_backup_changes_nothing(self):
        self.tool()
        path = self.stored()[0]
        whole = path.read_bytes()
        self.write("etc/spotify-dac/config", "changed")
        middle = len(whole) // 2
        for damaged in (whole[:-40], whole[:-4], whole[:middle], whole[:middle] + b"XXXX" + whole[middle + 4:], b""):
            path.write_bytes(damaged)
            self.assertIn("nothing was changed", self.tool("--restore", "latest", "--yes", code=1))
            self.assertEqual(self.read("etc/spotify-dac/config"), "changed")

    def make_archive(self, manifest, extra=None):
        store = self.root / "var/backups/spotify-dac"
        store.mkdir(parents=True, exist_ok=True)
        folder = Path(self.temp.name) / "made"
        folder.mkdir()
        (folder / "manifest.json").write_text(json.dumps(manifest))
        with tarfile.open(store / "20200101-000000.tar.gz", "w:gz") as tar:
            tar.add(folder / "manifest.json", "manifest.json")
            if extra:
                tar.add(folder / "manifest.json", extra)

    def test_a_backup_of_another_box_is_refused(self):
        self.make_archive({"version": 1, "host": "another-box", "absent": [], "units": {}})
        self.assertIn("not from this box", self.tool("--restore", "latest", "--yes", code=1))

    def test_an_archive_with_other_files_is_refused(self):
        self.make_archive({"version": 1, "host": socket.gethostname(), "absent": [], "units": {}}, "etc/passwd")
        self.assertIn("unexpected file", self.tool("--restore", "latest", "--yes", code=1))
        self.assertFalse((self.root / "etc/passwd").exists())

    def test_the_newest_five_are_kept(self):
        for _ in range(7):
            self.tool()
        names = [path.name for path in self.stored()]
        self.assertEqual(len(names), 5)
        self.assertEqual(sorted(line.split()[0] for line in self.tool("--list").splitlines()), names)

    def test_the_second_backup_of_a_second_is_the_newer_one(self):
        store = self.root / "var/backups/spotify-dac"
        store.mkdir(parents=True)
        for name in ("20261224-120000.tar.gz", "20261224-120000-2.tar.gz", "20261224-120000-10.tar.gz"):
            (store / name).touch()
        order = [line.split()[0] for line in self.tool("--list").splitlines()]
        self.assertEqual(order, ["20261224-120000-10.tar.gz", "20261224-120000-2.tar.gz", "20261224-120000.tar.gz"])

    def test_no_backup(self):
        self.assertIn("no such backup", self.tool("--restore", "latest", "--yes", code=1))


if __name__ == "__main__":
    unittest.main()
