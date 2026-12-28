# Wi-Fi and hotspot: technical requirements

Status: the web page, backend (tested with a fake Wi-Fi), watcher, port-80 setup page, reset button rules and installer questions are written. Not yet tested on rpi-2 with the hotspot running. Branches: `network-settings` (web page and backend) and `installer-hotspot` (installer, watcher, reset button, and the rest).

## Modes

- **Ethernet:** a cable is connected. Ethernet wins; the hotspot is off.
- **Wi-Fi:** joined to a saved network. The hotspot is off.
- **Hotspot:** the Pi runs the `device` access point and the setup page on port 80.
- **None:** no network yet; the hotspot starts after the fallback time.

The hotspot starts in two ways:
- **Automatic:** no Wi-Fi and no Ethernet for `HOTSPOT_FALLBACK_SECONDS` (default 60, 60 to 300).
- **Reset button:** press and hold for 5 seconds.

It stops when Ethernet or Wi-Fi comes back. While it runs, saved networks are retried every 5 minutes, but not within 3 minutes after somebody used the setup page, and not when the user asked for the hotspot. After the user turns it off, the box has the whole fallback time to join a network before the hotspot starts again.

## Saved networks, priority and switching

- Saved networks are kept in priority order, highest first. The top one is marked "first".
- **Up / Down:** moves a saved network in the order. NetworkManager's `autoconnect-priority` is rewritten to match.
- **Connect:** joins a saved network now. If its password is refused, the Pi goes back to the network it was on (or stays on the hotspot).
- **Forget:** deletes a saved network.
- The Pi joins the highest-priority saved network it can see (NetworkManager's autoconnect).
- Names are shown as Wi-Fi names (SSID), not NetworkManager connection names.

## Wi-Fi page (web UI)

- Visible in every mode, from the menu on every page.
- **Connection:** the current network, Ethernet, hotspot, or nothing.
- **Saved networks:** priority order, Up, Down, Connect, Forget.
- **Nearby networks:** signal bars, secured or open, and a Save button. The box's own hotspot is left out while it is on. Save asks for the password on secured networks, checks it by connecting, and keeps the network if it is accepted. A refused password leaves the Pi where it was: a new network is forgotten again, and a saved one keeps the password it had.
- Passwords are 8 to 63 characters (WPA2 minimum is 8). Open networks need no password.

## Hotspot card (Wi-Fi page)

- **Hotspot functionality** switch: on or off, saved in the config (`HOTSPOT_ENABLED`). Turning it off asks for confirmation, stops the hotspot, and stops the watcher from starting it.
- While the functionality is off, only the switch is shown.
- While it is on: **Turn on hotspot / Turn off hotspot** (both ask for confirmation first, because the phone can lose the page), and **Change password**.
- **Turn on** starts the hotspot within a few seconds and shows a popup with how to join it: the hotspot name, the password you set, and the addresses for when the page does not open by itself: the name the app was opened with, such as `http://<name>.local`, or `http://10.42.0.1`.
- **Change password** opens a dialog that asks for the new password twice. The password applies the next time the hotspot starts; if it is running, it restarts with the new one. A hotspot that came on by itself still ends by itself when a saved network is there.
- The hotspot name is the device name (`DEVICE_NAME`).

## Port 80

The setup page, for guests of the hotspot only:

- Serves the Wi-Fi page and every Wi-Fi API route (the same list as on the main web server, `dac/api/wifi.py` ROUTES), without a login. The hotspot password protects the link.
- Every other address redirects to `http://10.42.0.1/network.html`, so a phone that joins the hotspot opens the page by itself. For this, every name must lead to the box: the start of the hotspot writes `/etc/NetworkManager/dnsmasq-shared.d/dac-captive.conf` for NetworkManager's DNS server.
- The web server always listens on 10.42.0.1:80, an address the box has only while the hotspot is on. It answers only guests of the hotspot (10.42.0.0/24).

The short address, for everybody else: `http://<name>.local` leads to the app at `https://<name>.local:8443`. It is a server of its own in
`dac/api/captive.py`, which can only redirect: never the setup page, never a Wi-Fi route. When another program has port 80, both wait, and
the app runs without them.

## Reset button

- **Quick press (released before 5 s):** reboot.
- **Hold for 5 s:** start the hotspot. The LED goes solid for a moment, then the hotspot is requested.
- LED patterns: reboot blinks fast; holding blinks steadily; hotspot on shows two short flashes and a pause.

## Installer

- Asks whether to start the hotspot (default no).
- If yes: the fallback time (60 to 300 seconds) and the hotspot password (8 to 63 characters: letters without accents, digits, spaces and signs, but no double quotes; the same rule as in the app).
- The password is stored in `/etc/spotify-dac/hotspot.env`, readable by root only.
- The watcher is a part of the helper (`spotify-dac-helper`), which always runs. It waits for news from NetworkManager (`nmcli monitor`), and looks by itself every 60 seconds with a network, and every 5 seconds without one or with the hotspot. When the hotspot is not allowed it does nothing.
- The uninstaller removes the helper, the password file and the `device-hotspot` connection.

## Safety

- The Pi must never be left unreachable. A failed connect always goes back to the previous network, or to the hotspot if there was none.
- Test on rpi-2 with an Ethernet cable plugged in, so SSH survives a Wi-Fi change.
- rpi-2 has one Wi-Fi radio. Scanning while the hotspot runs is still to be verified on the hardware.

## Tests

- Unit tests (`tests/test_wifi.py`, fake Wi-Fi and fake clock): mode rules, input checks, saving with revert, forgetting, priorities, switching, the watcher, nmcli output parsing, the reset button timing, port-80 routing, and the hotspot command.
- On the Pi (to do): scan while the hotspot runs; start and stop the hotspot; a wrong password reverts; Ethernet takes priority; a 5-second reset hold starts the hotspot; the iPhone hotspot test (join it, turn it off, the device hotspot starts, add a network again).

## Open decisions

- Hotspot name is the device name (`DEVICE_NAME`, for example `volodymyr-pi-dac-2`). Decided.
- Power script wiring for the reset button and the LED patterns: tested only on hardware.
