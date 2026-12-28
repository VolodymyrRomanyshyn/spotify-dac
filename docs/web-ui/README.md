# The web app

The web interface is one app with three tabs. It is made for a phone first, and uses the space of a tablet or a
computer when there is more. How the server works: [../web-ui-plan.md](../web-ui-plan.md).

| Screen | Address | File |
|---|---|---|
| Playing: the player for Spotify, radio and AirPlay | `#/playing` | [playing.md](playing.md) |
| Stations: my stations, and finding new ones | `#/stations`, `#/stations/find` | [stations.md](stations.md) |
| Settings: a list, and one screen for each part | `#/settings`, `#/settings/<part>` | [config.md](config.md) |
| Status, inside Settings | `#/settings/status` | [status.md](status.md) |
| Setup: the questions of a new box | `#/setup`, `#/setup/<page>` | [setup.md](setup.md) |
| Sign-in, only with a password | any | [sign-in.md](sign-in.md) |
| Wi-Fi setup on the hotspot, a page of its own | `http://10.42.0.1` | [../network-settings.md](../network-settings.md) |

## The frame

```
+----------------------------------+
|                                  |
|            the screen            |
|                                  |
|  +----------------------------+  |
|  | [cover] Song - Artist   || |  |   mini player: on every tab but Playing
|  +----------------------------+  |
|  Playing    Stations    Settings |   tabs
+----------------------------------+
```

- **Text is not selectable**, so that a finger that rests on the screen does not start a selection. Text fields and
  the installer command in Updates are: there people copy and paste.
- **Tabs** are at the bottom on a phone. From 768 px wide they are a column at the side, and from 1000 px the
  Settings list and the open part are next to each other.
- **The mini player** shows what plays, with its main button. A tap opens the Playing screen.
- **Sheets and questions** open inside the app, never as a browser window. Esc closes them. A question that deletes
  something starts on Cancel.
- **The address** has the open screen, so Back works and a screen can be bookmarked. The pages of the old interface
  (`/radio.html`, `/status.html`, `/settings.html`, `/network.html`) open the matching screen.
- **The setup** has the screen for itself: no tabs, one question on each page. A new box opens with it, whatever the address says.
- The Stations tab is hidden while the radio is off.

## Shared rules

- **Light and dark** follow the system, or the choice in Settings > Appearance, which is kept in the browser.
- **The accent colour** is a setting of the box. Each colour has a light and a dark version.
- **Touch:** controls are at least 44 px. The focus frame is drawn only while the keyboard is used. The app keeps clear of the notch and the home bar.
- **Errors** of an action are shown for a few seconds at the bottom, in the words of the server. A form shows them
  under its fields and keeps what was typed.
- **The Pi does not answer:** a note at the top says so. The last values stay, and the app keeps trying.

## What the app asks from the Pi

Every request is a new TLS connection, which is work for a Pi 3. So there is one request for the whole player.

| Request | How often |
|---|---|
| `GET /api/now`: what plays on each source, and the volume | 2 s on Playing, 5 s on the other screens |
| `GET /api/status` | 30 s on Playing, 10 s on Status, 15 s on Sources |
| `GET /api/device`: name, colour, version of the files | 60 s |
| everything else | when a screen opens, or after an action |

Nothing is asked while the page is hidden. When the version of the files changes, an open app reloads itself.
GitHub and Spotify are asked for updates only when the user presses "Check for updates".

## The files

In `web/static/`: plain HTML, CSS and JavaScript, no framework and no build step.

| File | What it has |
|---|---|
| `index.html` | the frame, and the scripts in their order |
| `common.js` | requests, light and dark, icons, buttons, rows, sheets, questions, forms |
| `live.js` | the shared state, the polling, and the actions of the player |
| `playing.js`, `stations.js`, `settings.js`, `status.js`, `network.js`, `updates.js`, `about.js` | one screen each |
| `setup.js` | the setup, and Settings > Setup and backup |
| `app.js` | tabs, addresses, mini player, sign-in |
| `network.html` | the setup page on the hotspot; it uses only `network.js`, `common.js` and `style.css` |
