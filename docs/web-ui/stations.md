# Stations

The Stations tab has two parts: **My stations** and **Find new**. It is hidden while the radio is off.

```
+----------------------------------+
|  Stations           Reorder   +  |
|  ( My stations  |  Find new )    |
|  [logo] RMF Rock            ...  |   a tap plays the station
|         Rock                     |
|  [logo] Radio Krakow        ...  |   "..." opens Edit and Delete
|         Playing                  |
+----------------------------------+
```

## My stations

- **A tap** plays the station. Spotify and AirPlay stop. The row says "Connecting...", then "Playing".
- **"..."** opens a sheet with Edit and Delete. Delete asks first.
- **Reorder** shows a handle on each row: drag it (the whole right end of the row takes the
  finger), or use the arrow keys. The list has one column meanwhile, also on a wide screen. **Done** saves the order once. The order is
  also used on the Playing screen.
- **+** opens the form for a station that is not in the catalog.

| Field | Rule |
|---|---|
| Name | required |
| Stream address | required, `http://` or `https://` |
| Genre | optional |
| Logo address | optional; without it the initials are shown |
| Backup addresses | optional, one on each line, 10 at most; tried in turn when the stream address does not answer |

The server checks the list before it saves it, and the form shows its message.

## Find new

Search in the catalogs of RMF ON and Eska. The search starts 0.3 s after the last letter. **Add** puts a station at the
end of My stations. The first 60 results are shown.

## Requests

`GET` and `PUT /api/radio/stations` (the whole list), `GET /api/radio/catalog`, `POST /api/radio/play`,
`POST /api/radio/stop`. The list is stored in `/etc/spotify-dac/radio.json`:

```json
{
  "id": "jazz-fm",
  "name": "Jazz FM",
  "url": "https://example.com/jazz.mp3",
  "genre": "Jazz",
  "logo": ""
}
```

## Notes

- The stream plays through `mpv` to the PipeWire DAC sink. One station plays at a time.
- The level is set in `mpv` only. WirePlumber must not restore a level for its stream (`state.restore-props`): it
  remembers levels by role, so the radio would also be turned down by Spotify's last level.

## When a stream drops

The web service notices within a few seconds that `mpv` has ended and starts the same station again, on its
addresses in turn: the first try at once, then every 15 seconds, 6 tries in all. A stream that then plays for
2 minutes counts as recovered, and the next drop gets all tries again. Each step is in the journal of
`spotify-dac-web`.

The station is not started again after **Stop**, when the radio is turned off, when Spotify or AirPlay plays, or
when the case's power switch stopped it. A restart of the web service (for example an update) also ends `mpv`;
the station then starts again by itself.
