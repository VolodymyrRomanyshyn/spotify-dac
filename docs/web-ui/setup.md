# The setup

A box from the SD card image does not know its sound card, its password or what it plays. The app asks: it opens with the setup until the
questions are answered. Later the same pages are in **Settings > Setup and backup > Set up again**, with the answers of today filled in.

| Page | Address | What it does |
|---|---|---|
| Welcome | `#/setup` | only on a new box |
| Six questions | `#/setup/name`, `sound`, `sources`, `password`, `look`, `extras` | each page asks the box whether its answers are possible before the next one opens |
| Is this right? | `#/setup/check` | all answers; a tap changes one. "Set up again" begins here |
| Setting up your box | `#/setup/work` | what the box does now. It goes on by itself, also after the restart |
| Now listen, Do you hear it?, No sound? | `#/setup/listen`, `hear`, `silent` | a short, quiet melody through the chosen card |
| The sound card does not answer | `#/setup/no-card` | everything else is saved. Look again, choose another card, or go on without it |
| Ready | `#/setup/ready` | the short address, and the full one in case it does not open |

The port is not asked, and neither are updates and the volume: they keep their values and are in Settings.

## Which boxes open with it

`/var/lib/spotify-dac-setup/wizard.json` says how far a box is: `new` (nobody has answered yet) or `listen` (the box is set up, and the question
whether the music can be heard is open; every phone is asked it then). **Without this file the box is set up.** Only the first start of the image writes `new`. An installation,
an update and going back never do. "Set up again" does not write it either: only the page that did it plays the melody, no other phone is
led into the setup. So a box that was installed before does not get the setup by an update.

`sudo dac settings` answers the same questions in the terminal, and ends the setup of the app too.

## How it works

The rules are those of the installer; the page has none of its own. `dac/wizard.py` runs in the helper (root) and checks every value again.
Then it starts `dac setup` as a service of its own, like an update: the 11 steps, only what is needed, a backup first, and the way back when
something does not work. The box restarts only when a card on the pins comes, goes or becomes another one.

- **The sound card** (`dac/soundcard.py`): a card on the pins tells its name in its own chip, a USB card is in `/proc/asound/cards`. Not all cards
  have such a chip: then the user chooses.
- **The answers** go to the service in `/run/spotify-dac-setup-answers.json`. Only root can read it, it is in memory, and the service deletes it before it does anything else.
  They are never in a command, a log, a progress text or an error text.
- **In the browser** the answers are kept until the box is set up, because the way to the Spotify key leads to another website. Passwords and the key
  are not among them: after a reload they must be typed again. On a box that is set up they are dropped when its settings have changed meanwhile.

What can happen in the middle:

| | |
|---|---|
| the browser is closed | the box goes on. The next page that opens shows how far it is |
| power cut | the next start finishes the work or goes back, as after an update. The page waits for the end of it. When the old boot settings came back, the box restarts once more |
| a second phone | sees the same progress. It cannot start a second setup. When the settings have changed since it opened the page, it must load the page again |
| a wrong key for Spotify | everything else is set up. The last page says that Spotify does not run |
| a service that did not run before | does not stop the setup, unless its own settings are changed |
| something else does not work | the box has its old settings again, stays reachable, and the page says what was wrong |
| a new password | ends every sign-in. The page that has set it signs in again by itself; other phones are asked |

## Saved settings

Before each setup and each update the box saves itself with `dac-backup --auto`. The newest 5 of these are kept, and they never push out the 5 that
somebody made with `sudo dac-backup`. Settings > Setup and backup lists both kinds.

**Save a backup now** does the same as `sudo dac-backup`, without the setup and without a restart, and asks for a name, such as "sound card e30". It may
stay empty. A tap on a backup shows the settings in it, and which ones are others today. Of a key or a password it only says whether there is one.
**Rename** gives it a name later, also one that the box has made. A backup with a name is never deleted by the box itself; there can be 20 of them.
**Delete** deletes one for good, after a question. The names are in `titles.json` next to the backups. If that
file is damaged, every backup that is there then is called "name lost" and stays, because nobody knows which ones had a name. A version from before the names does not
know them, and deletes old backups by its own count.

While the box is being set up or updated, saving and deleting are refused (409): a backup would be a mixture of two states, and the
deleted one may be the way back. Also refused is deleting while a restore was cut off.

**Go back** brings back name, sound card, sources, passwords, case and
pins. It does not touch the programs, the stations or the Spotify login; for all of it there is `sudo dac-backup --restore`. Going back is a run
like the setup, with a backup of its own first, so it can be undone too. Where updates come from and the port are never taken from a backup. A backup without a
password file, from a box that never had one, leaves the password of today: going back must not open a box by accident.

The backup before an update has no "-auto" in its name. So the version before finds it too, after `sudo dac rollback`.

## The file for a new card

A backup on the box goes with its card. **Download a backup** makes a file for the computer, and **Restore a file**, or **Restore a backup** on the first page of
a new box, brings it back: name, sound card, sources, look, hotspot, case, pins, the volume at the start, the days between updates, the key for Spotify,
the passwords and the stations. Not in it: the Wi-Fi, the login of Spotify, the programs, and where updates come from.

The file is locked with a password of its own, because it leaves the box with the key and the passwords in it. `dac/sealed.py` does it with what the box has:
two keys come from the password with scrypt (32 MB, about half a second on a Pi 3), `openssl` encrypts with AES-256, and an HMAC over the whole file is checked
first. So a wrong password, or one changed byte, is found before anything is decrypted. The key goes to `openssl` through a pipe, never in a command. Without
the password nobody can open the file.

Without a password of the app everybody in the network can ask for this file, and choose its password. So the key for Spotify and the password of the
hotspot are only in it when the app has a password: the app never shows them, and the file must not be a way around that. The page says so.

A stranger could also set a password first, take the file, and remove the password again. So the box notes the secrets that it had before the app got its
password (`/etc/spotify-dac/not-for-a-file.json`, only for root), and leaves these out as well, until somebody types them again: who does that knows them.
It notes the values, as hashes, not the names: so a secret that comes back later, by "Go back" or after a run that failed, is still left out.
A key that "Go back" brings from a backup on the box is noted too. The page says what was left out. If the key and the password are set in the same
run of the setup, nothing is left out.

The download asks for the password of the app once more, and the helper checks it: a phone that is signed in may be a borrowed one.
This does not stop somebody who has taken over the web interface itself: that one sees the password when it is typed.

What is in a file is not believed, whoever has made it (`dac/backup_file.py`):

- only the settings in the list `SAVED` are taken, and each has to pass the same checks as an answer on a page;
- a password of the app is only taken as the hash that the app writes, a station only as the page for stations would save it;
- it can never say where updates come from, or which port the app has;
- it is at most 700 KB, and is read only after the sign-in, two at a time, each in at most 60 seconds.

Before the box gives a file away it checks it in the same way, so that nobody finds out on a new card that no box takes it.

The page first shows what is in the file, without the secrets. The rest is a run like "Go back", with a backup first. The list of stations is replaced;
the old one is in that backup, and comes back when the run fails or the power goes.

## Security

**Before the setup is done** a new box has no password, so everybody in the home network can open the setup, not only its owner. A stranger can

- answer the questions first: a name, a card, an own key for Spotify, an own password. The owner is then locked out, notices it at once, and writes
  the card again. Nothing of the owner is on the box at this time but the Wi-Fi password, and no page shows that;
- see, rename and delete the backups on the box. A new one has none, or only its own;
- restore a file of their own, which is the same as answering the questions;
- change what every app without a password lets everybody change, such as the volume and the Wi-Fi networks.

A stranger cannot read a key or a password (the box never sends one), run a program, or change where updates come from: these are not among the
answers, and the helper refuses every other name. Other websites cannot use the setup through the owner's browser: the server refuses them, as for every change.

To close this time: put a password in `spotify-dac.conf` on the card (`WEB_PASSWORD`). Then the box asks for it from the first moment.

**Once the box has a password** every address of the setup needs the sign-in, like the rest of the app. The setup is not a way around it: "forgotten"
does not exist here, only `sudo dac settings` on the box itself.

**With "No password"** everybody in the network can open the setup again and change everything, also set a password. The page says so where it is chosen.

The first connection is `https` with a certificate that the box has made itself. The browser cannot check it, so somebody who controls the home
network could stand in between. This is the same for the whole app.

## Requests

| Request | |
|---|---|
| `GET /api/setup` | how far the box is, the answers of today (no secrets), the cards it has found |
| `POST /api/setup/check` | `{answers}` of the pages so far; an error is a sentence for the user |
| `POST /api/setup/start` | `{answers, mark}`, with the mark of `GET /api/setup`; 409 when it is another one by now, or when the box already works |
| `POST /api/setup/sound` | plays the melody; answers when it is over |
| `POST /api/setup/done` | the last question has its answer |
| `GET /api/setup/backups` | the saved settings |
| `POST /api/setup/backups` | `{name, confirm: true}` goes back to one |
| `POST /api/setup/backups/save` | `{title}` makes a backup now; answers with the new list |
| `POST /api/setup/backups/look` | `{name}`: the settings in it, without the secrets |
| `POST /api/setup/backups/rename` | `{name, title}`; answers with the new list |
| `POST /api/setup/file` | `{password, app_password}`: `{name, file, without}`, the file as base64, and the secrets that are left out of it |
| `POST /api/setup/file/look` | `{file, password}`: what is in it, without the secrets; `missing`: those that it needs and has not |
| `POST /api/setup/file/restore` | `{file, password, mark, confirm: true}` starts the run |
| `POST /api/setup/backups/delete` | `{name, confirm: true}` deletes one; answers with the new list |
