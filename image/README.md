# The image for the SD card

A ready Raspberry Pi OS Lite with the music box in it. You write it with Raspberry Pi Imager, start the Pi, and need no terminal.
It is for the Pi 3, 4 and 5 (64 bit), and private for now: see [the plan](../docs/image-design.md).

## Write a card

1. Unpack the download into a folder of its own. It has the image (`.img.xz`), its data (`.json`) and the list of packages.
2. Make the list for Imager on your computer:

   ```bash
   python3 image/make_list.py local ~/Downloads/dac-image/NAME.img.xz
   ```

3. Open the new file `spotify-dac.rpi-imager-manifest` with a double click. Imager shows only this list then.
4. Choose your Pi, then "Media player OS", then "Spotify DAC", and the card. In the settings, enter the computer name, a user, and your Wi-Fi.
   Do not leave out the user: without one the box waits 10 minutes before it sets itself up.
5. Put the card into the Pi and start it. After about 3 minutes, open `http://COMPUTER-NAME.local`.
   It leads to the full address, `https://COMPUTER-NAME.local:8443`.
6. The app asks six short questions: name, sound card, what you want to play, password, look and extras. Then the box is ready.

You can also answer before the first start: `spotify-dac.conf` on the card has the same settings. A password there closes the app from the
first moment; without it, everybody in your network can open the questions before you do ([more](../docs/web-ui/setup.md#security)).

All this is also on the card, in `OPEN-ME.txt`, for somebody who has only the card.

Does it not come up? A connected screen shows the address and what is wrong. Or put the card into your computer: `spotify-dac-problem.txt`
says what is wrong. No such file: the box did not get that far.
The box reads `spotify-dac.conf` at the first start only. One that you put on the card later is deleted, not used.

## How it works

| File | What it does |
|---|---|
| `build.sh` | makes the image from the official one (`base-image.sh`), on Linux with an ARM processor |
| `check.sh` | stops the build when a key, a password or Soloist is in the image |
| `try-first-start.sh` | starts the image in two containers, as two new boxes |
| `first-start` | runs on the box: the installer, with the answers of `box.answers` and of the card (`card.answers`) |
| `open-me.txt` | the note on the card, `OPEN-ME.txt`: how to open the app. The box never changes it: its owner knows the name, or finds it in Imager's `user-data` |
| `make_list.py` | the list for Imager |

The text on a connected screen is not a part of the image: `dac/console.py` belongs to every installation, and `first-start` uses it.
So the branch that the image takes the project from (`PROJECT_BRANCH`) must have it; `check.sh` looks.

GitHub builds it (`.github/workflows/image.yml`) when the last commit of a push has `[build image]` in its message.
