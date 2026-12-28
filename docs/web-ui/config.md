# Settings

A list, and one screen for each part. On a phone the part opens over the list; from 1000 px wide both are side by side.
Switches, colours and the volume are saved at once. Text and numbers open a small form with Save.

| Part | Address | What it has |
|---|---|---|
| Status | `#/settings/status` | see [status.md](status.md); its line in the list says whether everything runs |
| Sources | `#/settings/sources` | Spotify, radio and AirPlay on or off; the Spotify API key |
| Name and volume | `#/settings/device` | device name, default volume |
| Appearance | `#/settings/look` | light or dark, accent colour |
| Wi-Fi and hotspot | `#/settings/wifi` | see [../network-settings.md](../network-settings.md) |
| Updates | `#/settings/updates` | Spotify DAC (the software of the box), Soloist, automatic updates |
| Case and pins | `#/settings/pins` | case, its pins, the fan |
| About | `#/settings/about` | what the project is and its page on GitHub, the installed version, the sound card |
| Sign out | | only when the web interface uses a password |

## Sources

- A source that is off is hidden in the app and its service is stopped. At least one stays on. Turning off the source
  that plays asks first. A source that is not installed is not in the list.
- Under Spotify: online, not logged in, or offline.
- **API key:** "Saved" or "Not set". It can be replaced, and is never shown.

## Name and volume

- **Device name** (`DEVICE_NAME`): 1-32 characters (one with an accent counts as two), but no double quotes, backslashes, `$` or backticks. Spotify restarts after a change.
- **Default volume** (`DEFAULT_VOLUME`, 0-100): the level after every start of the box. It does not change the level now.
  Soloist itself starts at this level; when only Soloist restarts (an update), it starts at the level in use.

## Appearance

- **Light or dark:** System, Light or Dark. Kept in this browser only.
- **Accent colour** (`ACCENT_COLOR`): for everyone who uses the box.

## Updates

**Spotify DAC** and **Soloist** work the same way. The screen shows the installed version and the last known answer.
**Check for updates** asks GitHub or Spotify; opening the screen does not. When there is a newer version, **Update to
(version)** appears and asks first. While it runs the screen shows each step, then "Updated to (version)", or the reason
it failed with **Try again**.

Spotify DAC:

- A version is called by its number, "1.2.0". One that is no release has its commit too, "1.2.0 (test version a1b2c3d)", and one from
  before the numbers has only its commit. An update with the same number is offered too. See [../versions.md](../versions.md).
- **What is new** has the notes of the new version, and after the update those of the installed one. With more than 8 notes it is folded.
  A version without notes has **Show changes** instead, with the titles of its commits; that is always folded.
- When the box follows another branch than `main` or `stable`, the screen says which one.
- An update installs everything: programs, services, packages and the app. The screen shows the step, the same ones as the
  installer in a terminal. Until the step "Switching to the new version" nothing that runs is touched.
- When the new version does not work, the box goes back by itself, and the screen says why.
- **Go back to (version)** returns to the version before. After that the screen says "Went back to (version)", and the other one is offered again. Settings and stations stay.
- When a boot setting was changed, the screen asks for a restart of the box until it happened.
- The result is kept in `/var/lib/spotify-dac/code.update`, and the time of the last check that GitHub answered in
  `/var/lib/spotify-dac/code.check`.

Soloist:

- Shown when Spotify is on. The check asks Spotify's server for the mark of the newest build, and downloads that build only when
  it is another one, to show its version. Builds expire after 90 days.
- An update counts as done only when Soloist runs again. When it does not, the build before comes back. The updater records it in `/var/lib/spotify-dac/soloist.update`.

**Automatic updates:** Soloist after 1-89 days (`SOLOIST_UPDATE_AFTER_DAYS`), system packages after 0-365 days
(`APT_UPGRADE_AFTER_DAYS`). When they run (at power off, at boot, never) is chosen in the installer. Without a case
they run at boot, because there is no switch that could start them; a case that is turned on brings them back to power off.

## Case and pins

- **Case:** RetroFlag NESPi Case+, or none. With the case: the pins of the power switch, the reset button and the LED.
  Power enable is shown only; the setup sets it.
- **Fan** on a GPIO pin: on or off, and its pin.
- Both can be turned on at any time: their programs are on every box.
- Pins are 0-27, each used once, and not one of the pins of the sound card. They are saved together with **Save**, because
  they are checked against each other. The services that use them restart. When one does not start, for example because
  something else uses the pin, the settings from before come back and the screen says so.
- **No case:** the program of the case goes on until the box is switched off, because it holds the pin that keeps the case powered.
- The sound card is changed in **Setup and backup**, or with `sudo dac settings`.

## Setup and backup

The questions of a new box again, **Save a backup now**, and the list of all backups. A tap on one shows what is in it, with **Go back**, **Rename** and **Delete**. **Download a backup** and **Restore a file** are for a new card: [setup.md](setup.md).

## About

Only tells what is there; nothing is changed here, and nothing is asked from the internet. Links lead to Updates and Status for the rest.
The values come with `GET /api/code/status`, `GET /api/config` and the status of the box. What did not come (the box does not answer, or an update
runs) is asked again every 10 s, and so is the status when the page has no open connection for the changes.

- **Spotify DAC:** what the project is, and its page. The address is the one that the project folder of the box downloads from
  (`git config remote.origin.url`), always as `https://`, and without a name or a password that is in it. It opens in a new tab. A box
  whose project folder comes from another folder has no page.
- **Installed version:** its number, and as a detail the commit and the branch that updates come from. The repository has no licence file, so none is shown.
- **Sound card (DAC):**
  - **Name:** a card on the pins says it in its own chip (`/proc/device-tree/hat`), with its maker. That can be another name than the one in
    the shop: the IQaudIO DAC+ says "Pi-DAC PRO". A board that does not speak of sound (power over the network cable) is not taken. Otherwise the name from `/proc/asound/cards`.
  - **Connection:** USB, or a HAT on the pins (`AUDIO_OUTPUT`). HDMI and the headphone jack are not shown, because the box does not use them.
  - **Output:** rate, bits and channels that the card gets now (`hw_params`). A card that is closed has none: "Off until music plays".

## Where a setting is defined

`dac/settings.py` has the one list: default, what is allowed, and the part of the app that changes it. It is the only code that
reads and writes `/etc/spotify-dac/config`. `dac/setup/services.py` says which service follows which setting; the app
(`dac/apply.py`, run by the helper) and the installer both use it.

A new setting is added in the list, and in `USES` when a running service has to be restarted for it. `tests/test_settings_app.py`
fails when a program uses a key that is not in the list, or another default.

## Requests

`GET` and `POST /api/config`, `GET /api/features`, `GET /api/device`, `GET` and `POST /api/hardware`, `GET /api/code/status`,
`GET` and `POST /api/code/update`, `GET /api/soloist`, `POST /api/soloist/check`, `POST /api/soloist/update`, `/api/network` and
the addresses under it.
