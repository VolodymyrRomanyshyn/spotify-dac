# Playing

The player, and the first screen of the app.

```
+----------------------------------+
|        device name               |
|  ( Spotify * | Radio | AirPlay ) |   the dot marks the source that plays
|        +----------------+        |
|        |                |        |
|        |     cover      |        |
|        +----------------+        |
|  Song                      [=>]  |   Up next (Spotify)
|  Artist                          |
|  ----------o-------------------  |
|  1:21                     -1:16  |
|        |<     ( || )     >|      |
|  <)  -------o--------------  25% |   one level for every source
|         IQaudIODAC - 44.1 kHz    |   a tap opens Status
|  Playing    Stations    Settings |
+----------------------------------+
```

The player is always exactly one screen high and does not scroll. Every part keeps its height, and the cover takes the space
that is left. On a small phone, or when Safari shows its bars, the parts are closer together and the device name is hidden.

On a computer, a tablet that is wide enough, and a phone held sideways, the controls are beside the cover. A phone held
sideways does not show the strip with the stations.

## Sources

- The switch shows the sources that are on in Settings. With one source it is hidden.
- It changes only what the screen shows. What plays changes when a play button is pressed: starting one source
  stops the others.
- When the app opens it shows Spotify or AirPlay if they play, else the source used last, else the radio or Spotify.

| Source | Shows | Controls |
|---|---|---|
| Spotify | cover, song, artists, position | previous, play / pause, next, seek, Up next |
| Radio | logo or initials, station, the title the station sends | stop, or play the last station again; a strip with all stations |
| AirPlay | the name to choose on the Apple device, on / off / playing | on / off |

A title that is only a file name (`playlist.m3u8`) is shown as "Live".

## Volume

There is one level for Spotify and the radio. It can also change from the Spotify app, and the slider follows. The
level is sent 0.3 s after the last move, and answers of the Pi do not move the slider while it is used.

## States

| State | What the user sees |
|---|---|
| Nothing plays | "Nothing playing", and how to start |
| A station was tapped | "Connecting...", with Stop |
| The stream dropped | "Reconnecting...", with Stop; see [stations.md](stations.md) |
| Spotify does not answer | "Spotify is not answering", no controls |
| A service has a problem | a line under the switch with the reason; a tap opens Status |

## Requests

`GET /api/now`, `POST /api/spotify/control` (`play`, `pause`, `next`, `prev`, `seek`), `GET /api/spotify/queue`,
`POST /api/radio/play`, `POST /api/radio/stop`, `POST /api/airplay`, `POST /api/volume`.
