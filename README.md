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
curl -fsSL https://raw.githubusercontent.com/VolodymyrRomanyshyn/spotify-dac/main/bootstrap.sh | sudo bash
```

To update later, run the same script from the project folder: `sudo bash bootstrap.sh`.
It pulls the newest code and runs the installer again, keeping your settings.

Or do it by hand:

```bash
sudo apt-get install -y git
git clone https://github.com/VolodymyrRomanyshyn/spotify-dac.git
cd spotify-dac
sudo bash install.sh
```

The installer asks whether to turn on Spotify and radio, the device name, sound card,
case, update policy and API key (Spotify only),
then downloads Soloist straight from Spotify. It reboots if the boot config changed.
Then open Spotify on your phone, tap the devices icon and pick your device.

Unattended or repeat installs: copy `config.example` to `my.conf`, fill it in, then run
`sudo bash install.sh --config my.conf`. Running the installer again keeps your
current settings as defaults.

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

1. Switch **off** -> LED blinks slowly -> `dac-update` runs
2. Soloist is stopped, `sync`, then all filesystems are remounted **read-only** (sysrq `u`)
3. GPIO4 is pulled low -> the case cuts power. The SD card is read-only by then, so it can't be corrupted.

Reset button: the LED blinks fast for 5 s, then the Pi reboots.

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
interface's Settings page; the sound card, case and boot changes need the installer again.

## Backup

`sudo dac-backup` saves everything that belongs to this project in `/var/backups/spotify-dac`: the settings, the
passwords, the Spotify login, the stations, the Wi-Fi networks, the programs and the services. The newest 5 backups
are kept. They hold the API key and the Wi-Fi passwords, so only root can read them.

```bash
sudo dac-backup --list
sudo dac-backup --restore latest          # asks first; the present state is saved too, so it can be undone
sudo dac-backup --restore latest --wifi   # the Wi-Fi networks too
```

A backup is on the same SD card as the box, so it does not help when the card breaks, and it can only be put back
on the box it was made on. System packages are not part of it.

## Web interface

The installer turns it on (`WEB_UI`, default yes) and serves it over HTTPS on port 8443
(`WEB_PORT`). Open `https://<hostname>.local:8443`; the browser warns about the
self-signed certificate once. With `WEB_USE_PASSWORD=yes` (default) the installer asks for a password,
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
- Keep your API key private. Don't commit `my.conf`; it is gitignored.
