# Playing

The player, and the first screen of the app.

```
+----------------------------------+
|        device name               |
|  ( Spotify | Radio | AirPlay )   |   the name of the source that plays is lit, like a key of a car radio
|        +----------------+        |
|        |                |        |
|        |     cover      |        |
|        +----------------+        |
|  Song                      [=>]  |   Up next, or My stations
|  Artist                          |
|  ----------o-------------------  |
|  1:21                     -1:16  |
|        |<     ( || )     >|      |
|  <)  -------o--------------  25% |   one level for every source
|  [ ] [ ] [*] [ ] [ ] [ ] [ ]     |   radio: the stations; Spotify: the next song
|         IQaudIODAC - 44.1 kHz    |   a tap opens Status
|  Playing    Stations    Settings |
+----------------------------------+
```

**One frame for every source.** The cover, the two lines of text, the main button and the volume are at the same place for
Spotify, radio and AirPlay, so nothing moves when the source is changed. A part a source does not need keeps its place.

The player is always exactly one screen high and does not scroll. Every part keeps its height, and the cover takes the space
that is left. On a phone the parts are closer together and the device name is hidden; when there is little height, the line
with the sound card and then the row below the volume are hidden too.
Text that is too long for its line slides to its end and back.

On a computer, a tablet that is wide enough, and a phone held sideways, the controls are beside the cover.

## Sources

- The switch shows the sources that are on in Settings. With one source it is hidden.
- It changes only what the screen shows. What plays changes when a play button is pressed: starting one source
  stops the others.
- When the screen opens, from another tab or from another app, it shows the source that plays, or the one that
  played last. While the screen is open, only the user changes the source.

| Place | Spotify | Radio | AirPlay |
|---|---|---|---|
| Cover | the cover of the song | the logo, or the initials | the AirPlay sign |
| Text | song, artists | station, the title the station sends | the name to choose on the Apple device, on / off / playing |
| Button beside the text | Up next: a tap plays a song | My stations: a tap plays one | |
| Line | position, seek, times | full and "Live" while it plays, genre | how to connect |
| Controls | previous, play / pause, next | play / stop | on / off |
| Row below the volume | the next song; a tap opens Up next | the stations: swipe, a tap plays one | |

A logo that is not square is shown whole on a blurred copy of itself. Without a picture the cover has the accent colour.

A title that is only a file name (`playlist.m3u8`) is shown as "Live".

## Up next

The next 10 songs. A tap plays a song and keeps the playlist: Soloist has no command to jump to a song of the queue, so
the Pi skips the songs before it, one by one. That takes a moment for a song further down, and the skipped songs
can be heard for a very short time. Songs before the chosen one are gone from the queue, as with the next button.
Another choice on the way (pause, next, a station, AirPlay) ends it: the newest choice wins.

## Volume

There is one level for Spotify and the radio. It can also change from the Spotify app, and the slider follows. The
level is sent 0.3 s after the last move, and answers of the Pi do not move the slider while it is used.

When playback comes to this device, Spotify sends an old level of its own just after the start. The saved level is put
back at once, and for the first 3 seconds a change in the Spotify app is undone in the same way. The slider on this
page works all the time.

## States

| State | What the user sees |
|---|---|
| Nothing plays | "Nothing playing", and how to start |
| A station was tapped | "Connecting...", with Stop |
| The stream dropped | "Reconnecting...", with Stop; see [stations.md](stations.md) |
| Spotify does not answer | "Spotify is not answering", no controls |
| A service has a problem | a line under the switch with the reason; a tap opens Status |

## Requests

`GET /api/now`, `POST /api/spotify/control` (`play`, `pause`, `next`, `prev`, `seek`), `GET /api/spotify/queue` (once for every song),
`POST /api/spotify/jump` (`uid` of a song in the queue), `POST /api/radio/play`, `POST /api/radio/stop`, `POST /api/airplay`, `POST /api/volume`.
