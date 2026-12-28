"""Tests for bin/dac-backup in a folder that stands for the disk of a box, with a systemctl that only writes down."""
import fcntl
import json
import os
import signal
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
        for name, text in {"systemctl": SYSTEMCTL, "nmcli": "#!/bin/sh\n", "netplan": "#!/bin/sh\n"}.items():
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        self.tools = tools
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
        return sorted((self.root / "var/backups/spotify-dac").glob("*.tar.gz*"))

    def test_a_file_in_the_place_of_a_link_is_refused(self):
        """The user "soloist" owns some of the folders, and root puts them back: a file "in" a link would land where it leads."""
        self.tool()
        good = next((self.root / "var/backups/spotify-dac").glob("*.tar.gz"))
        bad = good.with_name("20990101-000000.tar.gz")
        with tarfile.open(good) as old, tarfile.open(bad, "w:gz") as new:
            for member in old:
                new.addfile(member, old.extractfile(member) if member.isreg() else None)
            link = tarfile.TarInfo("var/lib/soloist/a")
            link.type, link.linkname = tarfile.SYMTYPE, str(self.root / "etc")
            new.addfile(link)
            new.addfile(tarfile.TarInfo("var/lib/soloist/a/ld.so.preload"))
        self.assertIn("unexpected file", self.tool("--restore", bad.name, "--yes", code=1))
        self.assertFalse((self.root / "etc/ld.so.preload").exists())

    def test_what_the_user_soloist_can_leave_there(self):
        state = self.root / "var/lib/soloist"
        (state / "link").symlink_to(self.root / "etc")
        os.mkfifo(state / "pipe")
        with open(state / "huge", "wb") as handle:
            handle.truncate(400_000_000)  # takes no room on the disk
        here = os.open(state, os.O_RDONLY)
        for _ in range(6):  # deeper than a backup can be unpacked
            os.mkdir("d" * 200, dir_fd=here)
            here, before = os.open("d" * 200, os.O_RDONLY, dir_fd=here), here
            os.close(before)
        os.close(here)
        said = self.tool()
        self.assertIn("Too big", said)
        self.assertIn("The name is too long", said)
        with tarfile.open(next((self.root / "var/backups/spotify-dac").glob("*.tar.gz"))) as tar:
            names = {name for name in tar.getnames() if name.startswith("var/lib/soloist/")}
        names = {name for name in names if "ddd" not in name}
        self.assertEqual(names, {"var/lib/soloist/link", "var/lib/soloist/settings", "var/lib/soloist/settings/login"})

    def test_everything_comes_back(self):
        self.write("var/lib/spotify-dac/soloist.trial", "of the Soloist of that time")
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
        for later in ("var/lib/spotify-dac/soloist.trial", "opt/spotify-dac/web/new_file.py", "usr/local/sbin/dac-status"):
            self.assertFalse((self.root / later).exists(), later)
        left = [p for p in self.root.rglob("*") if "restore" in p.name and not p.name.endswith("-before-restore.tar.gz")]
        self.assertEqual(left, [])

    def test_a_service_that_the_backup_does_not_know_is_removed(self):
        """A backup from before spotify-dac-radio.service: the version of then has its own mpv."""
        old = self.root / "old-dac-backup"
        text = TOOL.read_text()
        self.assertIn('"spotify-dac-radio", ', text)
        old.write_text(text.replace('"spotify-dac-radio", ', ""))
        subprocess.run([sys.executable, str(old)], env=self.env, capture_output=True, check=True)
        self.write("etc/systemd/system/spotify-dac-radio.service", "new")
        self.tool("--restore", "latest", "--yes")
        self.assertFalse((self.root / "etc/systemd/system/spotify-dac-radio.service").exists())
        self.assertIn("disable spotify-dac-radio", self.log.read_text().splitlines())
        self.assertTrue((self.root / "etc/systemd/system/spotify-dac-web.service").exists())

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

    def break_the_boot_partition(self):
        """An error in the middle of a restore: a folder is in the way of the copy."""
        (self.root / "boot/firmware/config.txt.restore/x").mkdir(parents=True)
        self.write("boot/firmware/config.txt", "dtoverlay=new\n")

    def test_after_an_error_the_services_run_and_latest_is_still_the_good_one(self):
        self.tool()
        self.write("etc/spotify-dac/config", "broken")
        self.break_the_boot_partition()
        self.log.write_text("")
        text = self.tool("--restore", "latest", "--yes", code=1)
        self.assertIn("did not finish", text)
        self.assertIn("restart soloist", self.log.read_text().splitlines())
        self.assertFalse((self.root / "var/backups/spotify-dac/.restore").exists())
        (self.root / "boot/firmware/config.txt.restore/x").rmdir()
        (self.root / "boot/firmware/config.txt.restore").rmdir()
        self.tool("--restore", "latest", "--yes")
        self.assertEqual(self.read("etc/spotify-dac/config"), 'DEVICE_NAME="Kitchen"\n')

    def cut_off_at(self, command, signals="TERM"):
        """From now on the restore gets a signal when it runs this command, for example "netplan generate"."""
        tool, first = command.split()
        kill = "".join(f"kill -{name} $PPID; " for name in signals.split())
        body = SYSTEMCTL if tool == "systemctl" else "#!/bin/sh\n"
        (self.tools / tool).write_text(body + f'[ "$1" = "{first}" ] && {{ {kill}sleep 0.2; }}; exit 0\n')

    def undo_command(self, text):
        return [line.split("sudo dac-backup ")[1].split() for line in text.splitlines()
                if "To undo it:" in line or "Or go back" in line][-1]

    def test_undo_after_an_interrupted_restore_leads_to_the_state_before_the_first_one(self):
        self.tool()
        self.write("etc/spotify-dac/config", "MINE")
        self.cut_off_at("netplan generate")  # everything but the networks is restored by then
        for _ in range(4):
            text = self.tool("--restore", "latest", "--yes", "--wifi", code=1)
            self.assertEqual(self.read("etc/spotify-dac/config"), 'DEVICE_NAME="Kitchen"\n')
        first = self.undo_command(text)
        self.tool()  # an ordinary backup does not delete it either
        (self.tools / "netplan").write_text("#!/bin/sh\n")
        text = self.tool("--restore", "latest", "--yes", "--wifi")
        self.assertEqual(self.undo_command(text), first)
        self.tool(*first, "--yes")
        self.assertEqual(self.read("etc/spotify-dac/config"), "MINE")
        # that one is finished: the next undo is an ordinary one again
        self.write("etc/spotify-dac/config", "LATER")
        self.tool(*self.undo_command(self.tool("--restore", "latest", "--yes")), "--yes")
        self.assertEqual(self.read("etc/spotify-dac/config"), "LATER")

    def test_many_failed_restores_do_not_push_out_the_good_backup(self):
        self.tool()
        good = self.stored()[0]
        self.cut_off_at("netplan generate")
        for _ in range(7):
            self.tool("--restore", "latest", "--yes", "--wifi", code=1)
        self.assertTrue(good.exists())
        self.assertLessEqual(len(self.stored()), 4)

    def test_a_signal_at_any_moment_leaves_the_services_running(self):
        self.tool()
        running = ["restart soloist", "restart spotify-dac-web", "restart nespi-power"]
        for command, signals in (("systemctl stop", "INT"), ("systemctl stop", "TERM INT"), ("netplan generate", "INT"),
                                 ("systemctl daemon-reload", "TERM"), ("systemctl restart", "INT TERM")):
            with self.subTest(command, signals=signals):
                self.log.write_text("")
                self.cut_off_at(command, signals)
                subprocess.run([sys.executable, str(TOOL), "--restore", "latest", "--yes", "--wifi"], env=self.env,
                               capture_output=True, check=False,
                               # tests that run in the background ignore Ctrl-C, and so would the tool
                               preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
                calls = self.log.read_text().splitlines()
                self.assertEqual([call for call in running if call not in calls], [])

    def test_after_an_error_a_newer_service_runs_again(self):
        (self.tools / "systemctl").write_text(
            SYSTEMCTL.replace('"is-enabled nespi-fan"', '"is-enabled nespi-fan"|"is-enabled spotify-dac-helper"'))
        self.tool()
        (self.tools / "systemctl").write_text(SYSTEMCTL)
        self.write("etc/systemd/system/spotify-dac-helper.service", "newer than the backup")
        self.break_the_boot_partition()
        self.log.write_text("")
        self.tool("--restore", "latest", "--yes", code=1)
        calls = self.log.read_text().splitlines()
        self.assertIn("enable spotify-dac-helper", calls)
        self.assertIn("restart spotify-dac-helper", calls)

    def test_a_soloist_that_waits_for_its_next_try_is_started_and_an_update_is_not(self):
        self.write("etc/systemd/system/spotify-dac-boot-update.service", "u")
        (self.tools / "systemctl").write_text(SYSTEMCTL.replace("echo active", "echo activating"))
        self.tool()
        self.log.write_text("")
        self.tool("--restore", "latest", "--yes")
        calls = self.log.read_text().splitlines()
        self.assertIn("restart soloist", calls)
        self.assertNotIn("restart spotify-dac-boot-update", calls)

    def test_the_rest_of_a_backup_that_was_cut_off_is_removed(self):
        store = self.root / "var/backups/spotify-dac"
        store.mkdir(parents=True)
        (store / "20240101-000000.tar.gz.new").write_text("half")
        self.tool()
        self.assertEqual(len(self.stored()), 1)

    def test_the_stop_of_soloist_can_have_the_update_lock(self):
        """systemctl stop runs dac-update, which waits for the lock: a restore that holds it blocks itself."""
        self.tool()
        check = """import fcntl, sys; fcntl.flock(open(sys.argv[1], "a"), fcntl.LOCK_EX | fcntl.LOCK_NB)"""
        (self.tools / "systemctl").write_text(SYSTEMCTL + f"""case "$1" in stop|restart)
  {sys.executable} -c '{check}' "$SPOTIFY_DAC_ROOT/run/spotify-dac-update.lock" 2>/dev/null || echo "BLOCKED $1" >> "$LOG" ;; esac\n""")
        self.tool("--restore", "latest", "--yes")
        self.assertNotIn("BLOCKED", self.log.read_text())

    def test_the_question_does_not_block_an_update_or_the_power_switch(self):
        self.tool()
        waiting = subprocess.Popen([sys.executable, str(TOOL), "--restore", "latest"], env=self.env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.assertEqual(waiting.stdout.read(8), "Put back")
        with open(self.root / "run/spotify-dac-setup.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertIn("Nothing was changed", waiting.communicate("no\n", timeout=20)[0])

    def test_it_does_not_hold_the_backup_lock_while_it_waits_for_an_installation(self):
        self.tool()
        with open(self.root / "run/spotify-dac-setup.lock", "a") as setup:
            fcntl.flock(setup, fcntl.LOCK_EX)
            waiting = subprocess.Popen([sys.executable, str(TOOL), "--restore", "latest", "--yes"], env=self.env, stdout=subprocess.PIPE, text=True)
            self.assertIn("An installation is running", waiting.stdout.readline())
            self.assertIn("Saved", self.tool())  # what the installation does
        self.assertIn("Done", waiting.communicate(timeout=60)[0])

    def test_a_stop_from_outside_still_starts_the_services(self):
        self.tool()
        self.log.write_text("")
        (self.tools / "systemctl").write_text(SYSTEMCTL + '[ "$1" = stop ] && kill -HUP $PPID && kill -TERM $PPID; sleep 0.1\n')
        self.tool("--restore", "latest", "--yes", code=1)
        self.assertIn("restart soloist", self.log.read_text().splitlines())

    def test_wrong_rights_are_repaired(self):
        (self.root / "usr/local/sbin/dac-update").chmod(0o755)
        self.tool()
        (self.root / "usr/local/sbin/dac-update").chmod(0o600)
        self.tool("--restore", "latest", "--yes")
        self.assertEqual(stat.S_IMODE((self.root / "usr/local/sbin/dac-update").stat().st_mode), 0o755)

    def test_the_tool_itself_and_a_service_that_came_later(self):
        self.tool()
        self.write("usr/local/sbin/dac-backup", "the tool")
        self.write("etc/systemd/system/spotify-dac-helper.service", "later")
        self.write("etc/pipewire/pipewire.conf.d/50-spotify-dac.conf", "later")
        self.assertIn("sudo reboot", self.tool("--restore", "latest", "--yes"))
        # the program that runs: it goes on after a power cut, and can undo this
        self.assertIn('RESTORING = ".restoring"', self.read("usr/local/sbin/dac-backup"))
        self.assertFalse((self.root / "etc/systemd/system/spotify-dac-helper.service").exists())
        self.assertIn("disable spotify-dac-helper", self.log.read_text().splitlines())

    def test_what_goes_on_after_a_power_cut_is_never_removed(self):
        self.tool()
        for name in ("usr/local/sbin/dac", "etc/systemd/system/spotify-dac-setup.service"):
            self.write(name, "later")
        self.tool("--restore", "latest", "--yes")
        self.assertEqual([self.read(name) for name in ("usr/local/sbin/dac", "etc/systemd/system/spotify-dac-setup.service")], ["later"] * 2)
        self.assertNotIn("disable spotify-dac-setup", self.log.read_text().splitlines())

    def test_a_backup_of_the_old_installation_is_refused(self):
        old = self.root / "old-dac-backup"
        text = TOOL.read_text()
        self.assertIn('"dac-status", ', text)
        old.write_text(text.replace('"dac-status", ', '"dac-status", "dac-netwatch", '))
        self.write("usr/local/sbin/dac-netwatch", "x")
        subprocess.run([sys.executable, str(old)], env=self.env, capture_output=True, check=True)
        self.write("etc/spotify-dac/config", "new")
        self.assertIn("nothing was changed", self.tool("--restore", "latest", "--yes", code=1))
        self.assertEqual(self.read("etc/spotify-dac/config"), "new")

    def test_a_clock_that_went_back_does_not_delete_the_new_backup(self):
        store = self.root / "var/backups/spotify-dac"
        store.mkdir(parents=True)
        for day in range(1, 6):
            (store / f"2099010{day}-120000.tar.gz").touch()
        self.assertIn("Saved", self.tool())
        self.assertEqual(len([p for p in self.stored() if not p.name.startswith("2099")]), 1)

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

    def test_its_own_backups_do_not_push_out_those_of_a_person(self):
        store = self.root / "var/backups/spotify-dac"
        self.tool()
        mine = self.stored()[0]
        for number in range(7):
            self.tool("--auto", "--before", f"change {number}")
        self.assertTrue(mine.exists())
        self.assertEqual(len([path for path in store.iterdir() if path.name.endswith("-auto.tar.gz")]), 5)
        for _ in range(6):
            self.tool()
        self.assertEqual(len([path for path in store.iterdir() if path.name.endswith("-auto.tar.gz")]), 5)
        self.assertFalse(mine.exists())

    def test_the_one_before_an_update_is_found_by_the_version_before(self):
        """That version knows names without a kind only. It still counts as one of the box."""
        self.tool()
        mine = self.stored()[0]
        for number in range(7):
            self.tool("--auto", "--before", "update")
        self.assertTrue(mine.exists())
        names = [path.name for path in self.stored()]
        self.assertEqual((len(names), [name for name in names if "auto" in name]), (6, []))
        found = json.loads(self.tool("--list", "--json"))
        self.assertEqual([entry["kind"] for entry in found], ["auto"] * 5 + ["by-hand"])

    def test_the_list_for_the_app(self):
        self.tool()
        self.tool("--auto", "--before", "sound card, name")
        broken = self.root / "var/backups/spotify-dac/20200101-000000.tar.gz"
        broken.write_bytes(b"x")
        found = json.loads(self.tool("--list", "--json"))
        self.assertEqual([(entry["kind"], entry["before"]) for entry in found], [("auto", "sound card, name"), ("by-hand", "")])
        self.assertIn("-auto.tar.gz", found[0]["name"])
        self.assertIn(found[0]["name"], self.tool("--list"))

    def test_one_with_a_title_stays(self):
        self.tool("--title", "sound card e30")
        self.tool("--auto", "--before", "name")
        first, second = (entry["name"] for entry in reversed(json.loads(self.tool("--list", "--json"))))
        self.tool("--rename", second, "--title", "before the party")
        for _ in range(7):
            self.tool()
            self.tool("--auto")
        found = {entry["name"]: entry["title"] for entry in json.loads(self.tool("--list", "--json"))}
        self.assertEqual((found[first], found[second], len(found)), ("sound card e30", "before the party", 12))
        self.assertIn("sound card e30", self.tool("--list"))
        self.tool("--rename", first, "--title", "")
        self.tool()
        self.assertNotIn(first, [path.name for path in self.stored()])  # it is an old one like the others again
        self.assertEqual((self.root / "var/backups/spotify-dac/titles.json").stat().st_mode & 0o777, 0o600)

    def test_a_title_that_is_none(self):
        self.tool()
        name = self.stored()[0].name
        self.assertIn("another name", self.tool("--rename", name, "--title", "name lost", code=3))  # those are not counted
        for title in ("x" * 41, "two\nlines"):
            self.tool("--rename", name, "--title", title, code=1)
            self.tool("--title", title, code=1)
        self.tool("--rename", "../../../etc/passwd", "--title", "x", code=1)
        self.assertEqual(len(self.stored()), 1)
        titles = self.root / "var/backups/spotify-dac/titles.json"
        for text in ("{", "[]", '{"%s": 5}' % name, "null"):
            titles.write_text(text)
            self.assertEqual(json.loads(self.tool("--list", "--json"))[0]["title"], "name lost")
        titles.write_text(json.dumps({name: "mine"}))
        store = titles.parent
        for number in range(19):
            (store / f"20200101-0000{number:02}.tar.gz").write_bytes(b"x")
        titles.write_text(json.dumps({path.name: "old" for path in store.glob("*.tar.gz")}))
        self.assertIn("Delete one first", self.tool("--title", "one more", code=3))
        self.tool("--rename", name, "--title", "another title")  # it has one already

    def test_damaged_titles_do_not_delete_a_backup(self):
        for number in range(7):
            self.tool("--title", f"number {number}")
        titles = self.root / "var/backups/spotify-dac/titles.json"
        titles.write_text("")
        self.tool("--title", "one more")
        found = [entry["title"] for entry in json.loads(self.tool("--list", "--json"))]
        self.assertEqual(sorted(found), ["name lost"] * 7 + ["one more"])
        for _ in range(7):  # it is repaired: later ones are counted as always, and there can be names again
            self.tool()
        found = [entry["title"] for entry in json.loads(self.tool("--list", "--json"))]
        self.assertEqual(sorted(found), [""] * 5 + ["name lost"] * 7 + ["one more"])
        titles.write_text(json.dumps({**json.loads(titles.read_text()), **{path.name: "name lost" for path in self.stored()}}))
        self.tool("--rename", self.stored()[0].name, "--title", "found again")

    def test_a_rename_needs_the_title(self):
        self.tool("--title", "mine")
        self.tool("--rename", self.stored()[0].name, code=2)
        self.assertEqual(json.loads(self.tool("--list", "--json"))[0]["title"], "mine")

    def test_a_delete_does_not_wait_with_the_lock_of_the_setup(self):
        """As long as it holds that lock, the box says that it is being updated."""
        self.tool()
        with open(self.root / "run/spotify-dac-backup.lock", "a") as backup:
            fcntl.flock(backup, fcntl.LOCK_EX)
            self.assertIn("Another backup is being saved", self.tool("--delete", self.stored()[0].name, code=3))
            self.assertIn("Another backup is being saved", self.tool("--rename", self.stored()[0].name, "--title", "x", code=3))
        self.assertEqual(len(self.stored()), 1)

    def test_one_is_deleted(self):
        self.tool()
        self.tool("--auto", "--before", "name")
        kept, gone = sorted((path.name for path in self.stored()), key=lambda name: "-auto" in name)
        for name in ("latest", "../../../etc/spotify-dac/config", "20200101-000000.tar.gz"):
            self.tool("--delete", name, code=1)
        self.assertEqual(len(self.stored()), 2)
        self.tool("--delete", gone)
        self.assertEqual([path.name for path in self.stored()], [kept])

    def test_the_one_that_a_cut_off_restore_needs_is_not_deleted(self):
        self.tool()
        name, store = self.stored()[0].name, self.root / "var/backups/spotify-dac"
        for file in (".unfinished", ".restoring"):
            (store / file).write_text(name)
            self.assertIn("still needs this backup", self.tool("--delete", name, code=3))
            self.assertTrue((store / name).exists())
            (store / file).unlink()

    def test_only_the_settings_of_a_backup(self):
        self.write("etc/spotify-dac/web.json", '{"use_password": false}')
        self.tool("--auto")
        self.write("etc/spotify-dac/config", "later")
        name = self.stored()[0].name
        self.assertEqual(json.loads(self.tool("--settings", name)), {"config": 'DEVICE_NAME="Kitchen"\n', "web.json": '{"use_password": false}'})
        self.assertIn("no such backup", self.tool("--settings", "../../etc/hostname", code=1))

    def test_one_of_its_own_can_be_put_back(self):
        self.tool("--auto")
        self.write("etc/spotify-dac/config", "later")
        self.tool("--restore", "latest", "--yes")
        self.assertEqual(self.read("etc/spotify-dac/config"), 'DEVICE_NAME="Kitchen"\n')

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
