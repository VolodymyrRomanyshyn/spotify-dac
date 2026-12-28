# What the box does today

An inventory of every feature and behaviour of the backend and the installer, taken from the code at `b1b4ce5`
(2026-12-24), and the list of what is weak. It is the checklist for the redesign in
[backend-design.md](backend-design.md): a feature on this page may not disappear without a decision.

"Special case" means: it was fixed or chosen on purpose, and a new backend must do the same.

The paths are those of that time: `web/server.py` and `web/api/` are now `dac/server.py` and `dac/api/`, and `install.sh` and `lib/`
became `dac/setup/`, see [structure.md](structure.md). `dac-netwatch` is now a part of `dac-helper`, `dac-sink-volume` is in
`dac/audio.py`, and `dac-update` is `dac/updater.py`.

## 1. The parts

| Part | Runs as | Started by | What it does |
|---|---|---|---|
| `soloist` (Spotify's program) | `soloist` | `soloist.service` | Spotify Connect; local API on `127.0.0.1:9090` |
| `web/server.py` | root | `spotify-dac-web.service` | the app, the API, the radio, the shared volume, the rules between sources |
| `mpv` | `soloist` | child of the web service | plays a station |
| `shairport-sync` | `soloist` | `spotify-dac-airplay.service`, only from the app | AirPlay |
| PipeWire, WirePlumber | `soloist` | the user session of `soloist` (linger) | sound to the DAC |
| `dac-sink-volume` | `soloist` | `spotify-dac-volume.service`, once at boot | DAC is the default output, at 100% |
| `dac-netwatch` | root | `spotify-dac-netwatch.service`, when the hotspot is allowed | hotspot without a network; setup page on port 80 |
| `dac-update` | root | power switch, boot, the app, Soloist's own unit | Soloist and system packages |
| `nespi-power`, `nespi-fan` | root | their services | case buttons, LED, power cut; fan |
| `dac-status` | root | by hand | status in the terminal |

## 2. Features

### 2.1 Spotify Connect (Soloist)

- **Does:** the box is a speaker in the Spotify app. The app shows the song, cover, artists, position, queue, and has play,
  pause, next, previous, seek.
- **Uses:** `soloist.service`, `dac/sources/spotify.py`, `/etc/spotify-dac/soloist.env` (API key, `root:soloist` 640),
  `/var/lib/soloist` (**the Spotify login**), `/var/cache/soloist`. Keys: `SPOTIFY_ENABLED`, `DEVICE_NAME`, `SOLOIST_WS_PORT`,
  `DEFAULT_VOLUME`.
- **Screens:** Playing, mini player, Settings > Sources, Settings > Name and volume, Status.
- **Special cases**
  - `Restart=always` without a start limit, 30 s apart.
  - Exit code 10 means "build expired": a new build is fetched, at most once an hour, and then it starts again.
  - A missing program is downloaded before the start. A network problem there must not make the unit fail.
  - A level that is not 0-100 in the config becomes 25, because Soloist does not start with a wrong one.
  - The name in the journal stays `soloist`, not `sh`.
  - A new device name or API key restarts Soloist, but only when a key is stored.
  - Without a key, Spotify is on but not started.
  - The API key is never sent to the browser; an empty field keeps the stored key.

### 2.2 Queue ("Up next")

- **Does:** the next 10 songs; a tap plays one and keeps the playlist.
- **Uses:** `GET /api/spotify/queue`, `POST /api/spotify/jump`. **Screen:** Playing.
- **Special cases:** Soloist cannot jump, so songs are skipped one by one, and the queue is read again after each skip. One
  jump at a time; 15 s in all. A newer choice (pause, next, station, AirPlay) ends it. A pause from the phone is kept. Works
  on a playlist on repeat, and when songs are added at the end. An error when the song is gone. 18 tests.

### 2.3 Internet radio

- **Does:** plays one station from my list, with backup addresses.
- **Uses:** `dac/sources/radio.py`, `spotify-dac-radio.service`, `mpv`, `/etc/spotify-dac/radio.json` (my stations), `/opt/spotify-dac/radio/`
  (catalogs of RMF ON and Eska, starter list), `/run/spotify-dac-radio.json` (what should play). Key: `RADIO_ENABLED`.
- **Screens:** Stations (my list, find new, add, edit, reorder, delete), Playing.
- **Special cases**
  - Addresses are tried in turn at the start.
  - **Failback:** a dropped stream is started again at once, then every 15 s, 6 tries, over all addresses. After 2 minutes of
    steady play the tries count from zero. It is shown as "Reconnecting" and can be stopped.
  - It is not started again after Stop, when the radio is off, when another source plays, or when the power switch stopped it.
  - It comes back after a restart of the web service, not after a boot.
  - `mpv` starts at the shared level, never at its own. WirePlumber may not restore a level for it (`state.restore-props`).
  - The list is checked before it is saved: id, name 1-60, `http(s)`, at most 10 backups, 200 stations, unique ids; a backup
    of the old file is kept.
  - "Added" in the search is found by id, address or stream name. At most 60 results.
  - Logos are local (`/logos/`) or a web address.

### 2.4 AirPlay

- **Does:** the box is an AirPlay speaker named "(device name) AirPlay".
- **Uses:** `dac/sources/airplay.py`, `shairport-sync`, `avahi-daemon`. Key: `AIRPLAY_ENABLED` (off unless chosen).
- **Screens:** Playing (on / off), Settings > Sources, Status.
- **Special cases:** Settings only allows it; it is turned on in the app and **never at boot**. The service that the package
  installs is disabled. "Playing" means a stream of shairport that is not paused.

### 2.5 One source at a time

| When this starts | this happens |
|---|---|
| a station | Spotify pauses, AirPlay is turned off, a queue jump ends |
| Spotify (app or phone) | the radio stops for good, AirPlay is turned off |
| AirPlay is turned on | the radio stops, Spotify pauses, a queue jump ends |
| an Apple device plays | the radio stops |
| a source is turned off in Settings | it stops; at least one source stays on |

A source that is not installed is not offered.

### 2.6 One volume

- **Does:** one level for all sources, from the app, the Spotify app or the volume of an iPhone that plays over AirPlay.
- **Uses:** `dac/volume.py`, `/var/lib/spotify-dac/volume.json`, `/run/spotify-dac-level.env` (read by `soloist.service`),
  `/run/spotify-dac-volume-started`. Key: `DEFAULT_VOLUME`. **Screens:** Playing, Settings > Name and volume.
- **Special cases**
  - Every **boot** starts at the default level. A restart of the web service or of Soloist keeps the level in use.
  - Soloist starts at the right level itself (`--initial-volume`), not at its own 40%.
  - **Start guard:** when playback comes to this device, Spotify sends an old level about 0.1 s later. For 3 seconds every other
    level is answered with the saved one, at most 10 times. The app's own slider works all the time. When playback comes paused, Spotify
    sends its level only with the first sound (100% was seen): so the first Play after that begins the 3 seconds again.
  - After that a change from the phone wins at once, and is saved.
  - A refused level is sent again up to 5 times, and again after Soloist comes back.
  - An iPhone that connects over AirPlay is moved to the level of the box, in steps of 6.25%. After that its volume keys change the level.
  - The DAC itself stays at 100%, so nothing is turned down digitally twice.

### 2.7 Sound card

- **Does:** USB DAC or a HAT: IQaudIO DAC+, HiFiBerry DAC+ / DAC / Digi+ (also PiFi). Onboard and HDMI sound are off.
- **Uses:** a managed block in `/boot/firmware/config.txt`, `files/pipewire/`, `files/wireplumber/`, `DAC_SINK_PATTERN`.
  Keys: `AUDIO_OUTPUT`, `AUDIO_HAT_OVERLAY`. **Screens:** none to change it; About, Status and Playing show the card.
- **Special cases:** the graph runs at 44.1 kHz and follows the stream, so nothing is resampled. The DAC never goes to sleep
  (no clicks). The onboard card is hidden, because it once took the Spotify stream. The first boot config is kept as a backup.
  A change needs a reboot.

### 2.8 Wi-Fi and hotspot

- **Does:** saved networks in order of preference, connect, forget, scan, join a new one; a hotspot when there is no network.
- **Uses:** `web/api/wifi.py`, `captive.py`, `dac-netwatch`, NetworkManager (it stores the networks and passwords),
  `/etc/spotify-dac/hotspot.env` (root only), `/run/spotify-dac-hotspot-request`, Wi-Fi power saving off.
  Keys: `HOTSPOT_ENABLED`, `HOTSPOT_FALLBACK_SECONDS` (60-300), `WIFI_POWERSAVE_OFF`.
- **Screens:** Settings > Wi-Fi; the setup page `http://10.42.0.1` on the hotspot (no sign-in, 4 files and the Wi-Fi routes).
- **Special cases**
  - Joining tests the password; on failure the box goes back to the network before, or to the hotspot. Never unreachable.
  - A saved network is joined with its own profile, so its password is not changed.
  - A change of order is all or nothing. A profile without key management gets one; WPA3 is left alone.
  - Names are Wi-Fi names, not profile names. The box's own hotspot is never in the list.
  - The first load uses the last scan, because a new scan takes seconds.
  - A hotspot started by the reset button or the app stays on until a network is saved.
  - While the hotspot is on, saved networks are tried every 5 minutes.
  - The hotspot cannot be allowed without a password. An empty answer in the installer keeps the stored one.

### 2.9 NESPi case and fan

- **Does:** power switch, reset button, LED, power cut; fan by temperature.
- **Uses:** `nespi-power`, `nespi-fan`, `web/api/hardware.py`. Keys: `CASE`, `SAFE_SHUTDOWN`, `POWER_PIN`, `RESET_PIN`, `LED_PIN`,
  `POWER_EN_PIN`, `HOLD_SECONDS`, `SYNC_SECONDS`, `ENABLE_RESET`, `FAN_*`, `GPIO_CHIP`, `POWEROFF_MODE`, `UPDATE_TIMEOUT_MINUTES`.
- **Screen:** Settings > Case and pins.
- **Special cases**
  - Switch off, held for 1 s: LED blinks, only the source that plays is stopped, updates run (30 minutes at most), the app and Soloist stop,
    files are written, the card becomes read-only, power is cut. A short tap does nothing.
  - If the power is not cut, the box reboots.
  - Reset: a short press reboots; 5 s asks for the hotspot.
  - `SAFE_SHUTDOWN=no` only keeps the case powered.
  - Pins 0-27, each used once, none of the HAT's (2, 3, 18-21). With a HAT the free defaults are 17, 27 and 22.
  - The fan spins 5 s at the start, is on at 75 °C and off at 55 °C, and on when the temperature cannot be read.

### 2.10 Updates

| What | When | Special cases |
|---|---|---|
| Soloist | power off, boot, or only when expired (`UPDATE_TRIGGER`); from the app | only when the build is old enough (`SOLOIST_UPDATE_AFTER_DAYS`, 1-89); a new build must run before it replaces the old; done only when Soloist runs again; stages, result and reason are recorded; one update at a time; no deadlock with the start of Soloist |
| System packages | same trigger, at most every `APT_UPGRADE_AFTER_DAYS` (0 = every time) | repairs an upgrade that was interrupted; at boot in the background with low priority |
| The app from GitHub | only from the app | GitHub is asked only on the button; the new version must start before it is copied; the result survives the restart, a power cut and a full disk; says when the installer must run; changes made on the Pi are never lost; files keep their owner |

Screen: Settings > Updates. Files: `/var/lib/spotify-dac/{soloist.*,apt.last,code.update,code.check}`, `/var/log/spotify-dac-update.log`,
`/run/spotify-dac-update.lock`. Services at boot: `spotify-dac-boot-update` (before Soloist starts), `spotify-dac-boot-apt` (after it).
Key: `SOURCE_DIR`, the clone the app is updated from.

### 2.11 Settings, name, look

- All settings are in `/etc/spotify-dac/config` (38 keys, `KEY="value"`, read by Bash, systemd and Python).
- `GET/POST /api/config` changes 8 keys (among them `ACCENT_COLOR`) and the API key; `GET /api/device` gives name, accent colour, "has a password" and the
  version of the files (an open app reloads itself after an update); `GET /api/features` tells what is on and installed.
- **Special cases:** a save keeps every other line, is written in one step and under a lock. Values that a shell could misread are
  refused. The answer says what was really done ("Spotify restart failed: ..."), not only "saved".

### 2.12 Password and HTTPS

- Password optional (`/etc/spotify-dac/web.json`, scrypt hash), sessions of 12 hours in memory, 1 s wait after a wrong one.
- Keys: `WEB_UI`, `WEB_PORT`. HTTPS on 8443 with the box's own certificate (10 years), kept on every new installation.
- **Special cases:** a silent connection may not stop the server (the TLS handshake is in the thread of the connection; 128 may wait).
  Strict security headers. Files are never cached except logos, so an update never mixes old and new. Old page addresses open
  the matching screen.

### 2.13 Status

Services, Soloist, sound card and rate, power and heat, disk, CPU, network rates, AirPlay, the last update lines.
`GET /api/status`, screen Settings > Status, the dot on the tab, the line on Playing; `dac-status` in the terminal.
A stream that Spotify only holds open is shown as idle.

### 2.14 Installation

- `bootstrap.sh`: one command from GitHub; gets git, clones or updates `~/spotify-dac` (owned by the user), runs the installer.
- `install.sh`: up to about 25 questions, or an answers file; a summary to confirm; runs again safely with the old answers as defaults.
- `uninstall.sh`: removes the parts; keeps settings, key and login unless `--purge`; packages stay.
- **Special cases:** an empty key or password keeps the stored one. Is started with `sudo bash -c "$(curl ...)"`: with `curl | sudo bash` no key would reach it (Debian 13). Old librespot services and
  a forced `/etc/asound.conf` are moved out of the way. Warns on another OS or 32 bit. Reboots only when the boot config changed.

## 3. The API

42 routes. The app uses 35 of them.

| Routes | Used by |
|---|---|
| `GET /api/now`, `POST /api/volume` | Playing, mini player |
| `POST /api/spotify/control`, `GET /api/spotify/queue`, `POST /api/spotify/jump` | Playing |
| `GET, PUT /api/radio/stations`, `POST /api/radio/play`, `POST /api/radio/stop`, `GET /api/radio/catalog` | Stations, Playing |
| `POST /api/airplay` | Playing |
| `GET /api/status` | Status, Playing, Sources |
| `GET /api/device`, `POST /api/login`, `POST /api/logout` | the frame of the app |
| `GET, POST /api/config`, `GET /api/features`, `GET, POST /api/hardware` | Settings |
| `GET /api/soloist`, `POST /api/soloist/check`, `POST /api/soloist/update` | Updates |
| `GET /api/code/status`, `GET, POST /api/code/update` | Updates |
| `GET /api/network`, `POST /api/network/{scan,save,forget,move,switch,hotspot,hotspot-allowed,hotspot-password}` | Wi-Fi, setup page |
| **not used:** `GET /api/spotify/now`, `GET /api/radio/now`, `GET /api/volume`, `GET /api/airplay`, `GET, POST /api/spotify/update`, `POST /api/config/apply` | nobody |

## 4. What is weak

Measured on rpi-2 (Pi 3B+) on 2026-12-24, with no app open:

| | |
|---|---|
| CPU of `spotify-dac-web` | 11.4% of one core |
| CPU of `spotify-dac-netwatch` | 13.8% of one core |
| CPU of Soloist, for comparison | 1.1% of one core |
| Processes and threads started on the whole box | about 20 each second |
| `GET /api/status` | 1.1 s |
| `GET /api/network` | 1.2 s |
| `GET /api/now` | 0.15 s |

### Faults found while reading

1. **The automatic hotspot turns itself off after 5 seconds.** The watcher takes the box's own hotspot for a joined Wi-Fi
   network, stops it, waits 60 s and starts again, for ever. Seen by running the real code with simulated `nmcli` answers; not
   tried on a Pi. A hotspot started with the reset button or in the app is not stopped. In both cases the Wi-Fi screen says
   "Connected" instead of "Hotspot is on".
2. **The setup page does not open by itself.** The DNS setting for it exists in the code, but nothing writes it.
3. **Case or fan turned on later does not work.** The app offers both, but their programs are installed only when the case was
   chosen in the installer. A fan without the case has the same problem.
4. **A USB DAC that is switched on late is not set up.** The 100% level is set once, in the first minute after the boot.

### The structure

5. **The app's update button installs half of an update.** It copies `web/` and `radio/`. Changes in `bin/`, `files/`, `lib/` and
   `install.sh` need a terminal and sudo.
6. **No way back.** The app and the installer write over the old version. If an installation stops in the middle, the box is
   between two versions.
7. **Installer without progress.** Long steps show raw `apt` text; there is no step count, no log file and no summary of what failed.
8. **Everything runs again each time:** package lists, all files, all services. Music stops even when nothing changed.
9. **The same rule in several places.** Default values are in `install.sh`, `config.example`, `config.py`, `hardware.py`,
   `nespi-power`, `nespi-fan`, `wifi.py`, `dac-update` and `volume.py`. The checks are written twice, in Bash and in Python, and
   differ (the installer accepts device names that the app refuses). Accent colours are in the server and in the page.
10. **State in many small files:** 9 in `/var/lib`, 5 in `/run`, plus variables in the web service. Programs signal each other
    with files ("the radio's file is gone, so it was stopped on purpose").
11. **Polling instead of listening.** Every 2 s the web service starts Soloist's tool twice, although Soloist reports changes by
    itself. The watcher asks NetworkManager many questions every 5 s.
12. **Modules reach into each other.** `radio.py` holds the player, the rules between sources and half of the volume; several
    imports are inside functions because the modules need each other.
13. **The music belongs to the web service.** Restarting it stops the radio for a moment.
14. **Starting a station always waits 4 s** for each address, and blocks other changes meanwhile.
15. **The Soloist check downloads the whole archive** (14 MB) to learn whether it is new.

### Security

16. The web server runs as root and is open to the home network.
17. It does not check where a request comes from. When no password is set, a web page open in a browser at home could change settings.
18. The API key is on Soloist's command line, so every user on the box can see it.

### Tests and docs

19. 204 tests, all passing, but 118 are in `test_wifi.py`, which also tests volume, radio and Soloist. The installer has 3.
20. Outdated: `docs/structure.md` (a plan that was not followed), the reset button in `README.md`, the notes on HATs in `config.example`.
21. Unused: 7 routes, the "graceful" power-off mode, the LED patterns in `resetbutton.py`.

## 5. Other branches

| Branch | What is in it | In the redesign |
|---|---|---|
| `bluetooth-receiver` | Bluetooth speaker: pairing with a code, song name, controls | not part of it, but a source becomes one file with a fixed set of functions, so it can be added |
| `fix/apt-upgrade-interval` | packages at most once a week by default | taken over |
| `soloist-update-ui`, `wifi-page-layout` | already in `main` | nothing to take over |
