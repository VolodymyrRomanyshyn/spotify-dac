# The new backend and installer

Status: **approved** (2026-12-24, all recommendations of section 11). All phases are done, the last one on 2026-12-26. How the folders really became is in [structure.md](structure.md): `files/` and `bin/` kept their names. What there was before, and what is weak:
[backend-features.md](backend-features.md) (the numbers in brackets, like (5), are from its list).

"Installation progress" is read in both ways: a new installation **process**, and a clear display of its **progress**.

## 1. In short

- **One installer engine** for the first installation, updates, going back and uninstalling. The Update button in the app then
  installs everything, not only the pages (5).
- **Each version in its own folder.** Changing the version is one step, and the box goes back by itself when the new one does not work (6).
- **One list of settings,** with the default and the rule of each. Everything reads it (9).
- **The player listens instead of asking** every 2 seconds (11).
- **The web server is not root any more.** A small helper does the few things that need root (16).
- The app looks and works as now. The settings files, the Spotify login and the Wi-Fi networks stay where they are.

Python's standard library stays the only thing the backend needs, and there is still no build step.

## 2. Structure

```
install.sh              short: checks root and Python, then starts dac/setup
bootstrap.sh            as now: git, clone, install.sh
dac/                    the backend, one Python package
  settings.py           the list of settings: default, rule, what to restart. The only reader and writer of the config
  paths.py              every path and service name, once
  player.py             which source has the DAC, and the shared volume with its start guard
  sources/              spotify.py, radio.py, airplay.py: each has start, stop, now, set_volume
  audio.py              PipeWire: the DAC as output at 100%, and which streams play
  stations.py           my stations and the catalogs
  network/              rules, nmcli, hotspot, setup page
  hardware.py           rules for pins, case, fan
  status.py             the status answer
  web/                  server, routes, sign-in
  helper/               the part that runs as root: a fixed list of actions
  setup/                installer engine, its steps, questions, versions
  updates.py            Soloist and system packages
  cli.py                the "dac" command
hardware/               nespi-power, nespi-fan: small programs that work when everything else is stopped
units/                  systemd, PipeWire, WirePlumber and NetworkManager files
web/static/             the app, unchanged
radio/                  catalogs and starter list, unchanged
tests/                  one file for each module
```

Rule for imports: `web` uses `player`, `player` uses `sources`, `sources` use `audio` and `settings`. Never the other way.

## 3. Services

| Service | Runs as | What |
|---|---|---|
| `soloist` | `soloist` | as now; keeps its name, user and folder, because the Spotify login is there |
| `spotify-dac-web` | `soloist` (was root) | app, API, player, volume |
| `spotify-dac-helper` (new) | root | the actions below, and the hotspot watcher |
| `spotify-dac-radio` (new) | `soloist` session | the `mpv` of the station: music goes on when the web service restarts (13) |
| `spotify-dac-airplay` | `soloist` session | as now, never at boot |
| `nespi-power`, `nespi-fan` | root | as now |
| the two boot update services | root | as now |

`spotify-dac-volume` and `spotify-dac-netwatch` are not needed any more: `audio.py` sets the DAC each time it appears, also a
USB DAC that is switched on late (4), and the helper watches the network.

**How root actions run.** The web service sends a named action to the helper over a local socket that only the user `soloist` can
open. The helper checks every value again with the same rules, and there is no action "run this command". The actions: save settings,
save a key or password, turn a source on or off, the Wi-Fi actions, apply case and fan, check and start an update, go back to the
previous version. No sudo and no password is involved.

## 4. Settings and state

| Kind | Where | Who writes |
|---|---|---|
| Settings | `/etc/spotify-dac/config`, **same file and format** | helper, installer |
| Secrets | `soloist.env`, `hotspot.env`, `web.json`, certificate: same files | helper, installer |
| My stations | `/var/lib/spotify-dac/app/stations.json` (copied from `radio.json`), last 10 backups | web service |
| Volume | `/var/lib/spotify-dac/app/volume.json` | web service |
| Updates | `/var/lib/spotify-dac/updates.json`: one record for each of app, Soloist, packages | installer engine |
| Until the next boot | `/run/spotify-dac/` | its one owner |

`settings.py` has for each key: default, rule, hint text, who may change it (app or installer), and which service restarts. The
installer's questions, the answer of `/api/config`, the checks and `config.example` all come from it. A test fails when a key is
used anywhere that is not in the list.

**Choice: keep the config format.** JSON would be a little cleaner, but systemd reads today's file directly, nothing has to be
converted on the two boxes, and the old version can still read it when we go back.

## 5. Player

- One long connection to Soloist's events gives song, state, position and volume. A slow check every 30 s covers a lost event.
  PipeWire and `mpv` also report by themselves.
- `/api/now` then answers from memory and starts no process. Connections stay open between requests, so there is not a new TLS
  handshake every 2 seconds.
- The rules between sources (2.5 in the inventory) and for the volume (2.6) become one table in `player.py`. They are tested without
  a Pi, with the special cases of today: start guard, five tries, "the newest choice wins", failback.
- A station counts as started when `mpv` says so, not after 4 s (14).

## 6. API

**All 35 routes that the app uses stay, with the same answers.** The 7 unused ones go. New: `POST /api/code/rollback`.

The server refuses a change that comes from another website (17), with a check of the `Origin` and `Host` headers. The app needs no
change for it.

### Changes in the app

1. Updates: names for the new steps ("Installing packages", "Checking the new version", "Going back").
2. Updates: the text "run this on the Pi" goes away, or says "restart the box" when the boot config changed.
3. Updates: a button "Go back to the previous version". *Optional.*
4. Appearance: the accent colours come from the server, not from a second list. Looks the same.

## 7. Installation

### Folders

```
/opt/spotify-dac/versions/<commit>/    a complete version
/opt/spotify-dac/current               points to the version in use
/opt/spotify-dac/previous              the one before
```

### Steps

Each step has a name, a **check** ("is it already so?") and an **action**. A step that is fine is skipped, so a second run is quick,
restarts nothing that did not change, and continues where the last one stopped.

| # | Step | Runs again only when |
|---|---|---|
| 1 | Check the system: OS, 64 bit, free space, internet | always, quick |
| 2 | Save a backup | something will change |
| 3 | Packages | one is missing |
| 4 | User and sound session | missing |
| 5 | Settings and secrets | changed |
| 6 | Copy the new version and test that it starts | new version |
| 7 | System files: services, sound, network | one differs |
| 8 | Boot config | differs; then a reboot is needed |
| 9 | Soloist | missing or too old |
| 10 | Switch to the new version, restart what changed | something changed |
| 11 | Check that everything runs | always |

### Progress and errors

In the terminal:

```
Spotify DAC installer                                     log: /var/log/spotify-dac-install.log
 [ 1/11] Check the system                 ok
 [ 2/11] Save a backup                    ok
 [ 3/11] Packages                         installing mpv (2 of 3) ... 0:41
```

- Raw output goes to the log. The current step shows what it does and for how long.
- On an error: which step, the reason in plain words, the last lines of the log, and what to do. Nothing is switched before step 10,
  so the old version goes on playing.
- At the end: the address of the app, what was changed, and whether a restart is needed.
- The same progress is written to a file, and the app shows it on Settings > Updates.

### Questions

As now, in the same dialogs, but only on the first installation. Later runs show the summary, with "Install" and "Change
settings". `--config my.conf` stays. Rarely changed values (reset hold, sync time, fan temperatures) are not asked.

### Update, going back, uninstalling

- **Update:** the button, or `sudo dac update`. It runs all steps in its own service, so it survives the restart of the app.
- **Goes back by itself** when step 11 does not succeed within 60 s: app, helper, and Soloist when it is on. By hand: the button, or
  `sudo dac rollback`. New packages stay installed; that does no harm.
- **A power cut** in the middle: before step 10 nothing has changed. After it, the helper finishes the work at the next boot.
- **The power switch** during an update waits for it (30 minutes at most, as now).
- **Soloist:** asks Spotify's server for the mark of the file (one small request) and downloads only a new one (15). A build that does
  not start is replaced by the previous one.
- **Uninstall:** the same steps backwards. Keeps settings and login; `--purge` removes them. Packages stay, as now.

**Choice: an engine in Python, not in Bash.** The steps, the checks and the progress can be tested without a Pi, and the app uses the
same code. Python is part of Raspberry Pi OS. `install.sh` stays as the command to run.

## 8. Tests

1. **Before the first change:** a test for each of the 35 routes that records the form of its answer. It must pass on the old and the
   new code.
2. **The special cases** in the inventory: the tests of today move to the file of their module. None is deleted without a reason in the commit.
3. **Installer:** runs into an empty folder with fake `apt`, `systemctl` and `nmcli`: first run, second run (must change nothing), an
   error in each step, power cut, going back, uninstall.
4. **On rpi-2:** a script for each phase, and a list to try by hand (phone, AirPlay, power switch, hotspot).
5. **Measured before and after:** CPU while idle, today about 25% of one core for our two services. Target: under 3%.
   `/api/status` under 0.3 s.

## 9. Phases

Each phase is one branch: test on rpi-2, review, merge after a yes.

| # | Phase | What you notice | Test on rpi-2 |
|---|---|---|---|
| 0 | **Safety net.** Route tests, a backup command, and the hotspot faults (1) and (2) | the hotspot stays on, and the setup page opens by itself | hotspot with a phone; backup and restore |
| 1 | **Installer and versions.** Engine, steps, progress, going back, uninstall. The backend code only moves | progress display; the button updates everything | install, install again, update, break it on purpose, go back |
| 2 | **Settings.** One list, one reader and writer | nothing; case and fan can be turned on later (3) | all settings, case and pins |
| 3 | **Player.** Events, sources, volume, the radio in its own service | faster start of a station, a cooler box, no gap in the radio during an update | every row of 2.5 and 2.6, a long evening of music |
| 4 | **Helper.** The web server without root, network code, origin check, API key off the command line | Wi-Fi screen opens faster | Wi-Fi, hotspot, sign-in, updates |
| 5 | **Updates and cleaning up.** Soloist and packages in Python, old files removed, docs | the Soloist check takes a moment, not a minute | updates at power off and from the app |
| 6 | **rpi-1** | the same as on rpi-2 | see section 18: a new installation instead |

The order is chosen for safety: versions and going back come first, so each later phase can be undone with one command.

## 10. Moving the two boxes

(The plan of then. rpi-1 was installed from nothing instead, see section 18, and the way back in step 5 is gone, see section 19.)

**What stays without any conversion:** settings, API key, password, certificate and address of the app, hotspot password, Wi-Fi
networks (NetworkManager has them; the installer does not touch them), Spotify login (`/var/lib/soloist`). Stations and volume are copied; the
old files stay.

**For each box:**

1. Backup into `/var/backups/spotify-dac/`, readable by root only: `/etc/spotify-dac`, `/var/lib/spotify-dac`, `/var/lib/soloist`, the
   Wi-Fi profiles, the boot config, the installed programs and services.
2. `sudo bash install.sh` once in a terminal. You type the password. It is the last time sudo is needed for an update.
3. The installer finds the old installation, asks nothing, and shows what it will do.
4. Check: same name in Spotify without a new login, same stations, same Wi-Fi order, level 25% after a boot.
5. If something is wrong: `sudo dac rollback` puts the old files and services back from the backup.

**rpi-2** moves in phase 1 and gets each phase. **rpi-1** stays on today's version until phase 6 and moves once.

- Its old Update button cannot half-install the new structure: it first tests that `web/server.py` starts, and that file is gone from
  phase 1 on, so it answers "The new version does not start on this device". A test in phase 1 proves this with the old code.
- rpi-1 has the only USB DAC and is a Pi 4, so rpi-2 cannot test that part. Its settings must be read before phase 1 ends, and its move
  needs a quiet hour with you there.

## 11. Decisions

| # | Question | Recommendation |
|---|---|---|
| 1 | Start with this design and these phases? | Yes |
| 2 | Web server without root, with a helper? | **Yes.** It is open to the whole home network. It costs one more service and phase 4 |
| 3 | When does rpi-1 move? | **Last, once.** Moving it with every phase would test the USB DAC earlier, but puts the box you use each day at risk six times |
| 4 | Button "Go back to the previous version" in the app? | **Yes,** small. Without it, only `sudo dac rollback` |
| 5 | Drop the installation without the web interface (`WEB_UI=no`)? | **Yes.** The radio, the shared volume and the hotspot setup need it |
| 6 | Drop the 7 unused routes and the "graceful" power-off mode? | **Yes.** Nothing uses them |
| 7 | System packages at most once a week by default? | **Yes,** from `fix/apt-upgrade-interval`. A box with its own value keeps it |

Not in this redesign: Bluetooth. It can follow as one new source, from the branch `bluetooth-receiver`.

## 12. Not known yet

- ~~Whether `soloist setup-api-key` works without a person typing.~~ It does: it reads the key from its input, also without internet.

Answered since: Soloist reports every change as an event, within milliseconds (a recording on rpi-2). The hotspot stays on and the setup page opens by itself (tested with a phone in phase 0). rpi-1 is a Pi 4B with a
Topping E30 on USB, a NESPi case with a fan on GPIO 21, and all three sources on.

What phase 1 does differently from the text above:

- System files belong to a version: it has a list of them, and step 7 only prepares that list. Step 10 writes them. So going back
  brings the old services too, and really nothing is touched before step 10.
- There is no helper service yet (phase 4). The switch after a power cut is finished by `spotify-dac-setup.service`. It also finishes a
  restore of `dac-backup` that was cut off.
- Settings are written in step 5, and boot settings in step 8. When a later step fails, or the box does not work with them, they go back.
- The web interface and the network watcher restart at every update, because they read files of their version while they run.
- The cleanup of services from before Soloist (raspotify, librespot) is gone: neither box has them.
- The box as it was before it had versions came back only with `sudo dac rollback` in a terminal, not with the button, because its
  settings and stations went back too. (Gone since section 19.)

What phase 3 does differently from the text above:

- The remote control of `mpv` is the only way to change the radio: its level in PipeWire stays at 100%, and nothing reads it back.
- `spotify-dac-volume.service` stayed until phase 5, although the app also sets the DAC to 100% when it appears.
- The stations stay in `/etc/spotify-dac/radio.json`, see section 15.
- The routes stay in `dac/api/`; `api/playing.py` has those of the player.
- For 3 seconds after Spotify starts here, its own level is still answered with the saved one: Soloist reports that level like any other.

Measured on rpi-2 (Pi 3B+), before and after phase 3:

| | before | after |
|---|---|---|
| a station starts | 4.2 s (one station) | 1.1 to 1.9 s |
| the status page | 1.2 s | 0.2 s |
| `/api/now` | 170 ms | 10 ms on an open connection, 30 ms on a new one |
| the web server, app open | 17% of one core | 2 to 3% |
| the web server, nobody asks | 11% and 31% (measured twice) | below 1% |

## 13. One volume for AirPlay too

Asked for after phase 3. Before, the volume of the iPhone and the level of the box worked on top of each other.

Recorded with an iPhone (AirPlay/1005.13) and shairport-sync 4.3.7:

- It reports every change at once.
- It ignores a command for a certain level, and obeys "volume up" and "volume down". One step is 1/16 (6.25%).
- When it connects, it sends its own level. It does not ask for ours.
- The receiver reports only what changed: nothing when a device connects with the level that it has already, and nothing when a
  device leaves.

So:

| what happens | what follows |
|---|---|
| a device connects, or plays again after a pause | the box keeps its level, and moves the device to it. For 2 seconds, or 1 second when it was the last one too, nothing the device sends counts as a choice |
| the level changes while the device does not play | the device follows when it plays again |
| the user changes the volume on the device | the box takes that level, for all sources |
| the level changes in the app or in Spotify | the device is moved to the nearest step, so it may show up to 3% more or less |
| a device does not obey | three tries for each level. The box still follows the device; while the device is the louder one, only in proportion, so "a bit less" there is never louder here |

Each step waits for the report of the one before. A row of steps sent at once would still be under way when the user already wants
something else, and its reports would look like choices.

The receiver itself does not turn the sound down any more (`files/airplay/shairport-sync.conf`); only the stream in PipeWire has the level.

## 14. The box tells, and the page does not ask

Asked for after the volume of AirPlay. Before, an open page asked `/api/now` every 2 seconds, `/api/status` every 30 and `/api/device`
every 60. Now it opens one connection, `GET /api/events` (Server-Sent Events, `dac/api/events.py`), and the box tells it what changes.

| | |
|---|---|
| nobody has the page open | nothing is read, nothing is sent, and no thread waits. A page that is hidden (another tab, a locked phone) has no connection either |
| a page opens | it gets the whole state |
| something changes | the state is read once for all pages, and only the part that really changed is sent. Fast changes are joined: 5 messages in a second at most. Each has the time of the box, so the position is right also when one comes late |
| the song plays on | nothing: the page moves the position by itself. A jump in the song is told |
| nothing changes | a short sign of life every 15 seconds. When it is missing for 40, the page knows that the box is gone |
| the status | read every 5 minutes for all pages together, and every minute while something is wrong. So a warning may come up to 5 minutes late. The line of the sound card follows the music within 3 seconds. The Status page still asks every 10 seconds while it is open |
| the session ends, or a password is set | the connection ends: at once after a sign-out, else within 15 seconds |
| the server ends | it says why, and waits a second at most for the pages to take it (section 17). They come back by themselves |
| the connection is refused (an older version, more than 8 pages) | the page asks every 5 or 10 seconds, and tries again once in a minute |

`/api/now`, `/api/status` and `/api/device` stay: for the page after an action of the user, for the slow way, and for a page of
another version.

What the requests cost on rpi-2: `/api/status` 175 ms of CPU, `/api/now` 9 ms, `/api/device` 3.5 ms. So the status, asked rarely, was more
than half of it. CPU of the web server in % of one core, nothing playing (a station that plays adds nothing):

| | before | after |
|---|---|---|
| nobody has the page open | about 0.1 | 0.05 to 0.06 |
| one page | about 1.2 | 0.12 to 0.14, and 0.06 for the status |
| more pages | about 1 more for each (4.4 with four) | almost nothing more |
| a change shows after | up to 2 s | 30 to 70 ms |

The values before are calculated from the cost of each request, except the one with four pages. The change was made with the app and over
Soloist's connection, and the time was taken on the box itself.

## 15. Phase 4: the web server is not root any more

Built as in section 3. What it can ask root for is the list in `dac/helper/actions.py`, and nothing else. An action checks its values
again, and takes no command, path or name of a service. For example, the app cannot change `SOURCE_DIR` (the folder that root installs
updates from) or the pin that keeps the case powered.

Different from the plan:

- **My stations stay in `/etc/spotify-dac/radio.json`**, saved by the helper. So nothing has to be moved, and going back keeps them.
- **The setup page of the hotspot is in the web server**, not in the helper: a page that strangers can reach should not be root.
- **`web.json` and the key of the certificate** can be read by the group `soloist`. When `web.json` is damaged or cannot be read, the app
  refuses everybody; before, that meant "no password".
- For updates from, and going back to, a version before the helper there were a `spotify-dac-netwatch.service` that did nothing, and
  `dac/takeover.py`. Both went with phase 5: rpi-2 has no such version any more. When rpi-1 moves, its level goes once to the default,
  as after a start of the box, and a station that plays stops.

What nobody notices, but should not be undone:

- `soloist.service` has steps that run as root, so it must not take an `EnvironmentFile` that the web server can write: `LD_PRELOAD` in it
  would make the web server root again. The level is a plain number, and the shell that starts Soloist, which is not root, reads it.
- Soloist gets its key through its input (`setup-api-key`), and it is not in its environment either. Before, every program on the box could
  see it in the command line.
- Requests are refused when they come from another website (`Origin`), or when the box was called by a name that is not its own (`Host`).
  Its own are the name of the box with any ending, `localhost`, and addresses in numbers.
- The network is asked for with one `nmcli` for the list and one for the names, instead of up to 15. The first look of the Wi-Fi page does not
  wait for a new scan; the page starts one after that.
- `dac-update` runs as root in `soloist.service`, but with the home folder of the user `soloist`. So it must be started with
  `python3 -I`: otherwise Python loads what that user has put there. The files of locks can be read by root only: who can read one can hold it.
- A backup is made by root from folders of the user `soloist`, so no link in them is followed, and a backup with a file "in" a link is refused.

Accepted: right after the update to this version, "previous" is one whose web server is root, and the button in the app can go back to
it. That ends with the next update.

Measured on rpi-2 (Pi 3B+), before and after phase 4:

| | before | after |
|---|---|---|
| `/api/network`, the first time | 5.0 s | 0.28 s |
| `/api/network`, after that | 1.4 s | 0.28 s |
| what watches the network | 9.5% of one core | 0.2%; 1.8% while the hotspot is on |
| NetworkManager | 2.0% | 0.06% |

The iPhone does not save a password without a username. The sign-in page has one that nobody sees: the name of the box. The server ignores it.

## 16. Phase 5: updates in Python, and cleaning up

`dac/updater.py` is the program `dac-update`, with the same options, files and answers for the app as the Bash program before.

- **A check is one small request.** Spotify's server tells the mark of its file (the `ETag`). The box saves the mark of the installed build
  in `soloist.mark`, and downloads only a file with another mark. The first check after this update downloads once, because the mark is not
  known yet. A build that is new is downloaded too, but once: only the program itself can tell its version.
- **A new build is on trial until it has run for a minute** (`soloist.trial`). When it does not run after "Update" in the app, or stops three
  times in its first minute after a start of the box, the build before comes back. The new one is remembered in `soloist.refused`: it is
  not installed by itself again, but the next build is, and "Update" in the app may try it again. The helper looks once a minute whether
  a trial has ended well: on a box without the case the plug is pulled, and nobody sees the end of Soloist. Without the internet nothing is judged,
  and a build that is too old to work (90 days) does not come back.
- **The age of a build is counted from the day it was built**, which its version tells, and no longer from the day it was installed: the
  90 days count from there.
- Starting and stopping Soloist does not start the updater any more, only the two cases that need it do.
- The system packages wait up to 10 minutes for another `apt`, instead of failing.

Gone: `dac-sink-volume` and `spotify-dac-volume.service` (the app sets the DAC), `dac/takeover.py` and the rest of
`spotify-dac-netwatch.service`, and the rules for the reset button in `dac/api/`, which nothing used.

Going back from here to the version before works. That one has `spotify-dac-volume.service`, which then stays off; its app sets the DAC too.

Tested on rpi-2 (Pi 3B+): a build that cannot start, installed as from the app, was replaced after 13 seconds; installed as at power off,
after its third failed start (65 seconds). A repeated check takes about 2 seconds, before it was the whole download of 14 MB. The service of
the station was not restarted by an update of the app, by going back, or by the broken builds.

## 17. The box says goodbye

Asked for after phase 5. When the box was switched off, an open page kept its buttons, and said "Spotify is not answering" and "Cannot
reach the Pi". Now the box says that it goes, and why, as the last message over the connection of section 14 (`leaving`,
`dac/api/leaving.py`).

| | how the web server knows it | what the page shows |
|---|---|---|
| the switch of the case | `nespi-power` stops nothing until the power is cut, so it leaves a note (`/run/spotify-dac-leaving`) and sends SIGUSR1. Just before the end it writes "off" and stops the web server | the whole screen: "Switching off", and at the end "Switched off" |
| a restart (the reset button, `reboot`), `poweroff` in a terminal | it is being stopped, and systemd tells what for (`systemctl list-jobs`) | the whole screen: "Restarting", and after 3 minutes that the box is not back yet; or "Switched off" |
| only the app restarts (an update, a setting) | it is being stopped, and nothing else is | one calm line above the page, for 30 seconds |
| the plug is pulled, the Wi-Fi is gone | nobody can tell it | "Cannot reach the Pi" as before |

- systemd stops the web server before the message bus and the network, because it starts after them. So the message still gets out.
- The page goes back to where it was as soon as the box answers. A form that was open is still there, with what was typed.
- A connection that is lost while the box is being switched off does not mean "off": the updates may still run, and nobody should pull the
  plug then. After two minutes without a word the page says that the box does not answer, and to look at its light.
- When `nespi-power` is restarted meanwhile (an installation does that) and the switch is on again, the box stays on. So it takes the note
  back when it starts (after it holds the pin of the power), and the page is free again.
- The web server gets 8 seconds to end (`TimeoutStopSec`), because Soloist is stopped only after it.
- SIGUSR1 ends a web server that has not set up its handler yet, in its first second. systemd starts it again, and it reads the note.
- A page that was hidden meanwhile has no connection, so it is not told.

Tested on rpi-2 with the user, who saw the right screens with the reset button and with the switch of the case. Switching off with no
update due: the page was told 1 second after the switch, the web server ended in 0.2 seconds and Soloist in 0.15, and the card was read-only
2.4 seconds after the switch. The sign-in worked after both starts.

## 18. Phase 6: rpi-1, installed from nothing

The user wiped the SD card of rpi-1 (a Pi 4 with a USB DAC, a Topping E30, in the NESPi case with a fan) instead of moving the old installation. So this
was the first real installation from nothing: Raspberry Pi OS Lite 64-bit (Debian 13), the installer, a restart, and the first login from the
Spotify app. rpi-2 had moved from its old installation in phase 1.

- **The command of the README did not work.** With `curl ... | sudo bash` the dialogs came, but no key reached them: sudo in Debian 13 runs a
  program in a terminal of its own, and passes on no keys when its input is a pipe. The README has another command now, and
  `bootstrap.sh` called in the old way ends with the command to type next.
- All 11 steps worked. Spotify, the radio and AirPlay play through the E30, at 44.1 kHz.
- The fan came on at 76 °C, and the box went from 77 to 67 °C in 30 seconds.
- The reset button and the switch of the case work, and the open page says so. The switch ran the first check of the system packages
  (10 seconds). There was nothing newer, so an update of packages at power off has still not been seen on a real box.
- The stations came from rpi-2.
- The voltage was too low for 4 seconds in two starts out of two that were looked at, never while music played.

Nobody has an installation from before the versions any more, so section 19 was possible.

## 19. The old installation is forgotten

Asked for by the user on 2026-12-26, when both boxes had the new one. Gone is everything that only knew the installation from before the
versions: the move from it, `sudo dac rollback` back to it (with `/opt/spotify-dac/previous-backup`), its services and programs in
`dac-backup`, its keys `WEB_UI` and `POWEROFF_MODE`, and the tests of the move. Going back to the version before is as it was.

- **A backup that has `dac-netwatch` or `dac-sink-volume` in it (made before phase 5 was installed) cannot be put back any more.**
  `dac-backup --restore` says so and changes nothing. A box keeps only its newest 5 backups (and 2 from before a restore), so these go with time.
- A power cut while a backup is put back: the next start of the box still goes on with it, now also when only the services were
  left to do. This was tested only with the way back to the old installation, so it has tests of its own now.
- The two old keys may still be in `/etc/spotify-dac/config` of rpi-2. Nothing reads them.

## 20. Versions have a number

Asked for by the user on 2026-12-27: a commit and the title of a merge told nobody what an update brings. How it works and how the number is
raised is in [versions.md](versions.md).

- The number is read from the files of a version, not from `version.json` and not from the record of the last update: both are read by older
  programs too, for example after going back.
- A box finds out which commits are releases from the history of the branch, not from tags. `git fetch origin main` does not bring tags, and a tag can be forgotten.
- "Went back to 1.1.0" is found out too: the last run ended at the installed version, and the one before it is the newer one. So it also works with a record that an older program wrote.
