# Status

Answers "is everything OK?". It is a part of Settings; the Settings tab has a dot while something is wrong, and the
Playing screen shows the reason.

At the top is the overall mark, with the problems and warnings in words. Below is one line for each group. A group that
is fine is folded and opens with a tap. A group with a problem is open and says what is wrong.

## Groups and marks

| Group | Warning | Problem |
|---|---|---|
| Services | a service runs but is not enabled at boot | an enabled service does not run |
| Soloist (Spotify) | not logged in | not installed, or it does not answer |
| Sound card | | not found |
| Power and heat | throttled or short of power earlier | undervoltage now |
| System | disk or CPU above 80 % | disk or CPU above 90 % |
| AirPlay (when it is installed) | | |
| Last update log | | |

The overall mark comes from the server: a problem when an enabled service does not run, a warning for undervoltage now or
80 °C and more. It does not follow the marks of the groups.

The values are read again every 10 s while the screen is open, and with the button at the top. When the Pi does not
answer, the last values stay with their time.

Request: `GET /api/status`. The same values on the Pi: `sudo dac-status`.
