# Pi Spotify DAC

Turns a Raspberry Pi into a zero-maintenance Spotify Connect streamer using
Spotify's official headless client, [Spotify Soloist](https://developer.spotify.com/documentation/soloist).

- Spotify Connect, internet radio, AirPlay, or any mix: the installer asks which ones to turn on
- Web interface on your network (HTTPS, optional password): Home, Radio, Status and Settings
- USB DAC (Topping E30, ...) or a HAT: IQaudIO DAC+, HiFiBerry DAC/DAC+/Digi+, PiFi DAC+/Digi+
- Optional RetroFlag NESPi Case+ support (USB DAC only): power switch, reset button, LED, GPIO fan
- Self-updating: Soloist builds expire after 90 days, so updates run when you
  switch the box off or on, once the build is old enough

## Requirements

- Raspberry Pi 3/4/5 with **Raspberry Pi OS Lite (64-bit)**, Debian Trixie based
- Wi-Fi/SSH set in Raspberry Pi Imager
- A Spotify Premium account and a **Soloist API key** from the
  [Spotify for Developers dashboard](https://developer.spotify.com/dashboard)

## Install

On a fresh Pi OS Lite, one command installs git, downloads the project and runs the installer:

```bash
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/VolodymyrRomanyshyn/spotify-dac/main/bootstrap.sh)"
```

To update later, use the app (Settings > Updates) or `sudo dac update`, see [Updates and going back](#updates-and-going-back).

Or do it by hand:

```bash
sudo apt-get install -y git
git clone https://github.com/VolodymyrRomanyshyn/spotify-dac.git
cd spotify-dac
sudo bash install.sh
```

The first time, the installer asks what the box plays, its name, sound card, case, update policy, passwords and
API key (Spotify only). Then it shows its 11 steps, what each one does and for how long. Soloist is downloaded straight from
Spotify. When the boot settings changed, it offers to restart the box at the end.
Then open Spotify on your phone, tap the devices icon and pick your device.

Unattended or repeat installs: copy `config.example` to `my.conf`, fill it in, then run
`sudo bash install.sh --config my.conf`. Running the installer again is safe: it keeps your settings, does only what is
needed, and first shows what that is. The details of each run are in `/var/log/spotify-dac-install.log`.

## Updates and going back

```bash
sudo dac update       # the newest version from GitHub; the same as the button in the app
sudo dac rollback     # back to the version before; your settings and stations stay
sudo dac settings     # answer the questions of the installer again
```

Each version has a number, such as 1.2.0. The app shows it, and what is new in it, before you update. What changed in each one is in
[CHANGELOG.md](CHANGELOG.md).

Each version is in its own folder in `/opt/spotify-dac/versions`. Until everything is downloaded, installed and tested, the
box goes on with the version it has. Then it switches, and checks that everything runs. When that does not work within a
minute, it goes back by itself and says why. After a power cut in the middle, the next start finishes the switch.

## How it works

| Box | Updates | Power off |
|---|---|---|
| NESPi Case+ + USB DAC | when the power switch is turned **off** | update, then hard cut via GPIO4 |
| DAC HAT, no case control | at **power on**, before Soloist starts | - |

Without the NESPi case there is no power switch to hook, so updates always run at
boot. That keeps a bare Pi zero-maintenance too: the `none` trigger (update only
when the build has expired) is available for the NESPi case only.

- **Soloist** is updated only when the installed build is at least
  `SOLOIST_UPDATE_AFTER_DAYS` old (default 45). If Soloist ever exits with
  code 10 (build expired), it fetches a new build and restarts automatically.
- **OS** `apt full-upgrade` runs at most every `APT_UPGRADE_AFTER_DAYS` (0 = every time).
  At boot it runs in the background after Soloist is up.
- **Audio** goes Soloist -> PipeWire -> DAC. PipeWire is locked to Spotify's 44.1 kHz,
  so there is no resampling. Onboard and HDMI audio are disabled, so the DAC is the
  only output.

### NESPi Case+ power switch

The case keeps the Pi powered until GPIO4 goes low. RetroFlag's own script is unreliable:
after a normal shutdown the case's buttons end up in the wrong state, and their fix
(`shutdown -r`) reboots and loses power during boot. Instead, `nespi-power` does:

1. Switch **off** -> LED blinks slowly, an open app says so -> `dac-update` runs
2. The app and Soloist are stopped, `sync`, then all filesystems are remounted **read-only** (sysrq `u`)
3. GPIO4 is pulled low -> the case cuts power. The SD card is read-only by then, so it can't be corrupted.

Reset button: a short press restarts the Pi. Held for 5 seconds, it starts the hotspot instead (when that is allowed), and the LED stays on.

### GPIO pins (BCM)

| Function | USB DAC default | HAT default (IQaudIO DAC+) |
|---|---|---|
| Power switch | 3 | 17 (header pin 11) |
| Reset button | 2 | 27 (header pin 13) |
| LED | 14 | 14 |
| Power enable (case) | 4 | 4 |
| Fan | 21 | 22 (if the fan is wired to GPIO 22) |

A HAT takes GPIO 2, 3 and 18-21 (I2C and I2S), so with a HAT the installer
asks for each case and fan pin, offers the free defaults above, and rejects
any HAT pin. Without a case, `CASE=none` and the fan is off.

The wiring for the NESPi with a HAT, and which cables to move, is in
[docs/nespi-wiring.md](docs/nespi-wiring.md).

Supported HAT overlays: `iqaudio-dacplus`, `hifiberry-dacplus` (also PiFi DAC+),
`hifiberry-dac`, `hifiberry-digi` (HiFiBerry Digi+ and PiFi Digi+, S/PDIF out).

## Everyday commands

```bash
sudo dac-status                     # services, Soloist build age, what the DAC receives
journalctl -u soloist -f            # Soloist log
journalctl -u nespi-power -b -1     # what happened at the last power off
sudo dac-update --force             # update Soloist + OS now
sudo dac-backup                     # save settings, login, stations, Wi-Fi networks and programs
soloist ctl -w 127.0.0.1:9090 now   # now playing
```

Settings live in `/etc/spotify-dac/config`. The API key is in
`/etc/spotify-dac/soloist.env`, mode 640. Most settings can be changed on the web
interface's Settings page; the sound card is changed there in Setup and backup, or with `sudo dac settings`.

## Backup

`sudo dac-backup` saves everything that belongs to this project in `/var/backups/spotify-dac`: the settings, the
passwords, the Spotify login, the stations, the Wi-Fi networks, the programs and the services. The newest 5 backups
are kept, and also the newest 5 that the box makes by itself before an update and before a setup in the app. They hold the API key and the Wi-Fi passwords, so only root can read them.

```bash
sudo dac-backup --list
sudo dac-backup --restore latest          # asks first, and says at the end how to undo it
sudo dac-backup --restore latest --wifi   # the Wi-Fi networks too
sudo dac-backup --title "sound card e30"  # one with a title stays until you delete it
sudo dac-backup --delete NAME             # deletes one for good
```

In the app, Settings > Setup and backup makes one, gives it a name, shows what is in it and deletes it. One with a name stays until you delete it. "Go back" there brings back the settings only, not the programs, the stations or the
Spotify login.

Such a backup is on the same SD card as the box, so it does not help when the card breaks, and it can only be put back
on the box it was made on. For that there is **Download a backup** in the app: a file with the settings and the stations, and the key and the passwords
when the app has a password, locked with a password that you choose. A new box takes it on the first page of its setup, "Restore a backup". System packages are not part of it.

## Web interface

Open `http://<hostname>.local` on a phone or computer in the same network. It leads to the full address,
`https://<hostname>.local:8443` (`WEB_PORT`), which works too, also when another program on the box has taken port 80.
The browser warns about the certificate once, because the box has made it itself. A name that is not found: use the
IP address of the box instead. A screen at the box shows the address above the login line, and says when the app cannot start or there is no network. With `WEB_USE_PASSWORD=yes` (default) the installer asks for a password,
stored as a salted hash. Pages: **Home** (sources, volume, AirPlay on/off, radio), **Radio**
(station list), **Status** (services, CPU, temperature, last update) and **Settings**.

## Wi-Fi and hotspot

The Wi-Fi page (menu: Wi-Fi) lists the saved networks in priority order, lets you connect to any of them, and saves new ones after checking the password.

If the box has no network for the fallback time (60 seconds by default), or you hold the reset button for 5 seconds, it starts a hotspot named after the device. Join it with the hotspot password, and the Wi-Fi page opens by itself. Hotspot functionality is off unless you turn it on in the installer or on the Wi-Fi page. Details: [docs/network-settings.md](docs/network-settings.md).

## AirPlay

With `AIRPLAY_ENABLED=yes` the installer adds an AirPlay receiver (shairport-sync, discovered
over Avahi) that plays into the same DAC. It is allowed in Settings and started from Home;
it is never started at boot. Starting AirPlay stops radio and pauses Spotify, and the other
way round.

## Uninstall

```bash
sudo bash uninstall.sh            # keeps config, API key and pairing
sudo bash uninstall.sh --purge    # removes everything
```

## Notes

- Soloist binaries are never stored in this repo; Spotify's terms forbid redistribution.
  The installer always downloads them from `soloist-builds.spotifycdn.com`.
- For developers: each merge into `main` raises the version number with `tools/bump_version.py`, see
  [docs/versions.md](docs/versions.md).
- Keep your API key private. Don't commit `my.conf`; it is gitignored.
