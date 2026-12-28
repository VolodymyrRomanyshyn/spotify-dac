# Our own system in Raspberry Pi Imager

Status: **plan, waiting for a decision** (2026-12-27). Nothing is built, uploaded or sent yet.

The wish: open Raspberry Pi Imager, choose "Media player OS", choose our entry, write the card, start the Pi, and have the music
box. No terminal.

## 1. In short

- **Yes, it can be done.** With an own list file, Imager 2 shows our entry at once. Nobody has to approve that.
- **The name "Spotify DAC" cannot be the public name.** Spotify's rules say that the name of an app should not include "Spotify".
  The words "for Spotify" in the description are allowed. So a public image needs a new name.
- **Soloist (Spotify's program) must not be in the image.** Spotify forbids passing it on. The box downloads it itself, as today.
- **One rule of Spotify is not clear for us:** a product with Spotify may not be "integrated with streams" of another service. Our box
  also plays radio and AirPlay. We should ask Spotify before we go public. Other players do the same today, but that is not a permission.
- **The official list is open to small projects.** There is a form. My guess: a fair chance, after the new name and a few stable versions.
  Nobody publishes how long it takes.
- **How to build:** take the official Raspberry Pi OS Lite image, add our packages and our project, and pack it again. On GitHub's
  computers, because macOS cannot do it alone.
- **First step (phase 1):** a private image for the spare card of rpi-2, opened in Imager with a local file. Nothing public.

## 2. What may be public? (question 3)

I am not a lawyer. This is what the texts say.

| What | What the rule says | For us |
|---|---|---|
| The name | "The app name should not include 'Spotify' or be similar" ([branding][design]); it also "should not begin with 'Spot'" ([policy][policy], VI.2) | **A new name.** This is also true for the GitHub project `spotify-dac`, which is public today |
| "for Spotify" | Saying that it is "for Spotify" "is acceptable" ([branding][design]) | Good for the description |
| Our icon | No Spotify logo, green, circle or waves in it ([branding][design]) | An own icon. The project has no Spotify logo today |
| Soloist in the image | "Do not redistribute Spotify Soloist archives or binaries directly" ([Soloist][soloist]) | **Not in the image.** Also useless there: a build stops after 90 days |
| Soloist downloaded by the box | Not mentioned. Spotify asks to link users to its download page | We do it today. Volumio's plugin and others work in a similar way. Part of the question to Spotify |
| The API key | "Each user must generate their own key" ([Soloist][soloist]) | Each user types an own key. Never one in the image |
| Money | "commercial uses are not permitted" for apps that stream ([policy][policy], IV.2) | Free only. No sale of cards or boxes |
| "Raspberry Pi" in the name | Not in the name of a product; "for Raspberry Pi" is allowed ([rules][rpi-tm]) | Not in our name |

**The unclear rule.** [Spotify's policy][policy] (the text that is valid from 7 January 2027) forbids:

- III.5: a product "integrated with streams or any other content from another service",
- III.4: a product that includes a "non-interactive internet webcasting service".

Our box plays Spotify, internet radio and AirPlay, one at a time, never mixed. The policy is for apps that use Spotify's developer tools.
Soloist is offered on the same website, but its own pages name only the normal [terms of use][tou]. So it is not clear whether the policy
counts for a box with Soloist. Read strictly, it could forbid the mix.

- Volumio also has radio, and [recommends a Soloist plugin][volumio] since 24 December 2026. There the user adds the plugin later.
- I found no answer of Spotify to this question, in the documentation or in the [Soloist project][soloist-gh].
- The safest form: the image is a **radio and AirPlay player**, and Spotify is something that the user turns on, with an own key. The plan
  below does it that way. It lowers the risk; it does not remove it.

**The rest of the image**

- The packages (PipeWire, mpv, shairport-sync ...) are free software from Debian and may be passed on. For some licences we must also say
  where the source code is. Each release gets a list of its packages and versions, and a link to the sources.
- **Our own project has no licence.** Without one, nobody else may use or copy it. It needs one before it is public as a system.
- **The 138 station logos** belong to the radio stations. We have no permission on file. I would leave them out of a public image; the box can
  show the first letters, or load the logo from the station's own address.

## 3. The way into Imager (question 1)

### At once: our own list

Imager reads its systems from a list file (JSON). In Imager 2 the user can give another one:

- **App Options > Content Repository > Edit**, then "Use custom URL" or "Use custom file", then "Apply & Restart" ([documentation][imager-doc]);
- or a double click on a file that ends with `.rpi-imager-manifest` ([description][local-json]).

I looked at the program code of version 2.0.12, the one in your picture:

- The address must end with `.json` or `.rpi-imager-manifest`. The file may point to an image on this Mac, so **a first test needs no upload.**
- **Our list replaces the official one** until the user sets it back. We can put our entry in a group "Media player OS", so it looks the same.
- The list must name the Pi models too, or the first page of Imager stays empty.
- "Use custom" with only the image file works as well, but then Imager does not ask for Wi-Fi and user.

### Later: the official list

[The form][form] "Request an addition to the Raspberry Pi Imager OS List" asks for:

| They want | Do we have it |
|---|---|
| Name, description, and the group ("Media player OS" is one of the choices) | after the new name |
| Icon, 40x40, PNG or SVG | to make |
| The address of our list file, tested, with sizes and sha256 values | phase 3 |
| **A person as contact, with name and email** (a second one is welcome) | **you decide** |
| The right Pi models | yes |
| A default password? | the best answer is "no": the user gives one in Imager |
| How updates come | yes: Debian's packages, and our own way for the app |
| A website | optional |

- **Who decides:** the Imager team of Raspberry Pi. They answer by email.
- **How likely:** no rules for quality or size are published. The [list of today][oslist] has many small free projects, and about a third of the
  images that are not Raspberry Pi OS come from GitHub, also moOde's. So I think the chance is fair. This is my guess, not a promise.
- **How long:** not published. Only for unclear security answers they say "within 20 UK working days".
- What could stop it: the name, or their doubts about Spotify's rules.
- We keep our list file at our own address, so a new version should not need a new form.

## 4. Building the image (question 2)

| | A. Change the official image | B. pi-gen | C. rpi-image-gen |
|---|---|---|---|
| What it is | open Raspberry Pi OS Lite, add our things, pack it again | the tool that [makes Raspberry Pi OS][pigen] | the [newer tool][rig] for own images |
| The base | exactly the system that rpi-1 was installed on | the same system, built again from its packages | another, smaller system: everything must be tested again |
| Imager's questions (Wi-Fi, user) | work already | work already | we must add this |
| Work for us | a script; we clean up ourselves | a "stage" in their layout; the build is heavy | new way of describing a system |
| Used by | [OctoPi's tool][custompios] works this way | the usual way | few so far in the official list, as far as I can see |

**I recommend A.** The base is a file with a known sha256, tested by Raspberry Pi, and the same on each build. It is the smallest step from the
installer that works today. If we need more later (a much smaller system, for example), B is the next choice.

**On GitHub Actions:** GitHub has [computers with the same processor type as the Pi][runners] (`ubuntu-24.04-arm`), free for public projects. They have
14 GB of disk; the unpacked image is about 3 to 4 GB, so this fits.

**On this Mac:** it can write the scripts, make and check the list file, and run Imager. It cannot open the Linux disk in the image, so it cannot
build it. That would need a Linux machine inside the Mac (Docker, for example), and none is installed.

**Repeatable** means here: the same base file, a fixed commit of our project, and a list of all packages in the release. The packages
are those that Debian has on that day, so two builds are not equal bit by bit. I think this is good enough.

## 5. What is in the image, and the first start (question 4)

**In the image:** Raspberry Pi OS Lite, all packages (also those for radio and AirPlay), the project as a git clone, and one small new service for the
first start. Our installer is **not** run while the image is built. It runs on the box at the first start, as on rpi-1, only with an answers file
instead of questions. So nearly all of it is code that is tested already.

**Never in the image.** The build stops when it finds one of these:

| | How each box gets its own |
|---|---|
| SSH keys of the box, machine id | Raspberry Pi OS makes them at the first start; its image has none |
| HTTPS certificate | our installer makes it at the first start |
| passwords, API key, Wi-Fi, Spotify login | from the user |

**Where the answers come from**

| Question of the installer | With the image |
|---|---|
| User, Wi-Fi, country, computer name, SSH | Imager asks, as for Raspberry Pi OS |
| Name of the box | the computer name; can be changed in the app |
| What it plays | **radio and AirPlay on, Spotify off** until there is a key |
| API key | the app. Turning Spotify on downloads Soloist |
| Sound card | USB DAC first. The setup page asks, and restarts the box for a card on the pins. Many cards tell their name to the Pi, so the page can suggest it |
| Case, fan | none; Settings in the app |
| Password of the app | the setup page asks first. Until then the app shows only this page |
| Hotspot | see below |
| Updates, volume, port | the defaults of today |

**The setup page** (phase 2) asks these questions in the app: [web-ui/setup.md](web-ui/setup.md). It also says what a stranger in the home network
could do before it is finished. The hotspot for a box without Wi-Fi is not built yet.

**A box without Wi-Fi**

1. **The normal way:** Wi-Fi is typed in Imager. Then nothing else is needed.
2. **A network cable** works too.
3. **The hotspot**, with the setup page that exists. Two problems:
   - Raspberry Pi OS keeps Wi-Fi **switched off until a country is set**. Without Imager's settings our hotspot could not start. The first-start service
     must turn it on in a mode that is allowed everywhere, and the page must ask for the country.
   - It needs a password, but the box has no screen to show one, and one password for all boxes is bad. My proposal: an **open hotspot only
     for the setup**, only while the box was never set up, for 30 minutes after each start. The risk: somebody very near could read
     the Wi-Fi password while it is typed. The page says so, and names Imager as the better way. After the setup the normal rule counts:
     hotspot off, or with an own password.

**For phase 1** there is a simpler way: a text file on the card (`spotify-dac.conf`, the same as `config.example`) that you can fill in on the Mac after writing.
The box reads it once and deletes it. (Deleting is not perfect: traces of a key can stay on a card.)

## 6. Updates and releases (question 5)

**A box from the image updates itself as today.** The image has a real git clone, and `SOURCE_DIR` points to it. The button in the app, `sudo dac update`
and going back work without a change. Two differences:

- The clone follows a branch **`stable`**, not `main`. A merge to `main` then does not reach strangers' boxes before a release.
- When the GitHub project gets a new name, GitHub sends the old address on, also for `git fetch` ([source][rename]). So rpi-1 and rpi-2 go on
  working. The old name must never be used for a new project.

A new image is needed only now and then, so that new boxes do not start with old packages. Nobody has to write a card again for an update.

**A release has:**

| File | |
|---|---|
| `<name>-<date>.img.xz` | GitHub allows [less than 2 GB for a file][gh-release], with no limit for downloads. The base has 556 MB; I expect 0.7 to 0.9 GB. moOde has 1.9 GB |
| `os-list.json` | the list for Imager: address, sizes, sha256 of the unpacked and of the packed image, date, models (`pi3-64bit`, `pi4-64bit`, `pi5-64bit`), `cloudinit-rpi` |
| list of packages, sha256 file | for the licences, and for checking |

The address `.../releases/latest/download/os-list.json` always leads to the newest release, so users set it only once.

## 7. Models and tests (question 6)

| Model | State |
|---|---|
| Pi 3B+, Pi 4 | we have them, the project runs there |
| Pi 3A+, 3B, 400 | should work, not tested. Spotify tests Soloist mainly on a 3A+ |
| Pi 5 | should work, **not tested**: nobody here has one. The NESPi case does not fit it |
| Zero 2 W | Imager cannot separate it from the Pi 3, so it will be offered. 512 MB of memory, not tested |
| older, 32 bit | no |

**Tests**

1. **Without a Pi, at each build:** the checks for forbidden files; the list file against [Imager's own rules][schema]; a first start in a container
   on GitHub's computer. Sound, Wi-Fi and boot settings cannot be tested there.
2. **On rpi-2, with a spare card (8 GB or more).** You take out the present card, put in the new one, and later change back. The present system is not touched.
   I do the rest over the network, as usual.
3. rpi-2 has the IQaudIO card, so the restart for a card on the pins and the hotspot are tested. **A USB DAC is not:** the Topping is on rpi-1, which stays alone.

## 8. Phases

Each phase is one branch: test on rpi-2, independent review, your yes, merge. I give the size of the work in new code. Writing is the short part;
the test rounds with builds and cards take most of the time, and I cannot say yet how many there will be.

| # | Phase | What you get | Size | What you do |
|---|---|---|---|---|
| 1 | **A private image.** Build script, first-start service, answers file on the card, list file for Imager on this Mac | our entry in your Imager; a card that becomes a music box without a terminal | small: about 400 lines, and tests | write the spare card, change cards in rpi-2 |
| 2 | **Setup in the browser.** Sound card, password of the app, API key; hotspot for a box without Wi-Fi | nobody has to edit a file | the biggest: about 1000 lines in helper, app and tests | try it with a phone |
| 3 | **Public, own list.** New name and icon, licence, `stable` branch, releases, page with instructions | everybody can use it with our address | medium: little code, many small changes | choose name and licence; ask Spotify; yes for each release |
| 4 | **The official list.** The form | our entry for everybody | small | send the form with your name and email |

- Phase 1 is useful alone: a broken card is replaced in minutes.
- Phase 2 touches the app (`web/static/`), where another session works on Settings now. It starts when that is merged.
- In phase 3 the new name goes everywhere a user sees it. Folders and services on the box (`/opt/spotify-dac`, `spotify-dac-web`) can keep theirs at
  first: a change there is risky for boxes that are in use, and has no use for anybody.
- The question to Spotify can be sent now, because the answer may take long. Phases 1 and 2 do not wait for it. **Phase 3 should.**
- I would wait with phase 4 until some releases have worked for other people too.

**About phase 1 on GitHub:** the project is public. To build there, the branch must be pushed, and everybody with a GitHub account can download the result of a build
until it is deleted. The file has nothing private in it and no Soloist. I would keep it for one day. The other way is to install a Linux machine on this
Mac; then nothing leaves the Mac.

## 9. Decisions

| # | Question | Recommendation |
|---|---|---|
| 1 | Start with phase 1? | **Yes** |
| 2 | Where to build in phase 1? | **GitHub Actions**, result kept for one day. It is needed later anyway. Needs your yes for the push and for each run |
| 3 | A new public name? | **Yes, it is needed for phase 3.** "Spotify DAC" can stay on your own two boxes. The name must be free and must not sound like "Spotify" or have "Raspberry Pi" in it. Ideas, not checked yet: "Tonbox", "DAC Player", "Hearth Audio" |
| 4 | Ask Spotify about radio and AirPlay next to Soloist, and about the download by the box? | **Yes, now.** I write the text, you send it in their forum |
| 5 | If Spotify says no, or never answers? | Decide then. Without Spotify in the public image, radio and AirPlay remain, and the private image goes on as it is |
| 6 | Spotify off until the user adds a key? | **Yes** |
| 7 | An open hotspot for the first setup? | **Yes**, with the limits of section 5. Safer, but harder for users: only Imager's Wi-Fi settings or a cable |
| 8 | Licence of the project? | Later, in phase 3. **MIT** if everybody may do everything with it, **GPL-3.0** if changed versions must stay open |
| 9 | Your name and email in the form of Raspberry Pi? | Only for phase 4. Better a private address, or one only for this project |

**To start I need only 1 and 2.** 3 and 4 are good to think about now.

## 10. Not known yet

- Spotify's answer (section 2).
- What Raspberry Pi OS does without a user from Imager. It has a question for a screen and keyboard; whether it holds up our box must be tried.
- Whether the first download of Soloist from the app is quick enough. The app waits 60 seconds for the service at most, so it may need a progress display.
- Whether every step of the installer works so early in the first start, right after Imager's settings.
- How long the first start takes on a Pi 3B+, and the real size of the image.
- Imager 2.1.0 came out on 14 December 2026. I looked at the code of 2.0.12; the test should be done with both.

## 11. Sources

All read on 2026-12-27. Spotify: [branding rules][design], [developer policy][policy], [developer terms](https://developer.spotify.com/terms),
[Soloist][soloist], [terms of use][tou]. Raspberry Pi: [how to add your own images](https://www.raspberrypi.com/news/how-to-add-your-own-images-to-imager/),
[rules for the list file, with the way into the official list][schema], [the form][form], [formats of Imager's settings](https://github.com/raspberrypi/rpi-imager/blob/main/doc/os_customisation_formats.md),
[settings at the first start](https://www.raspberrypi.com/news/cloud-init-on-raspberry-pi-os/), [Wi-Fi country](https://www.raspberrypi.com/documentation/computers/configuration.html),
[rules for the name Raspberry Pi][rpi-tm]. Another project that took Soloist out of its image for the same reason: [piondes](https://github.com/piondes/piondes-app/pull/81).

[design]: https://developer.spotify.com/documentation/design
[policy]: https://developer.spotify.com/policy
[soloist]: https://developer.spotify.com/documentation/soloist
[soloist-gh]: https://github.com/spotify/soloist
[tou]: https://www.spotify.com/us/legal/end-user-agreement/
[volumio]: https://community.volumio.com/t/spotify-on-volumio-soloist-is-now-the-recommended-plugin/78369
[rpi-tm]: https://www.raspberrypi.com/trademark-rules/
[imager-doc]: https://www.raspberrypi.com/documentation/computers/imager.html
[local-json]: https://github.com/raspberrypi/rpi-imager/tree/main/doc/local_json
[schema]: https://github.com/raspberrypi/rpi-imager/blob/main/doc/schema-notes.md
[form]: https://forms.gle/U6JkxVfhHkn5ok2X7
[oslist]: https://downloads.raspberrypi.com/os_list_imagingutility_v4.json
[pigen]: https://github.com/RPi-Distro/pi-gen
[rig]: https://github.com/raspberrypi/rpi-image-gen
[custompios]: https://github.com/guysoft/CustomPiOS
[runners]: https://docs.github.com/en/actions/reference/runners/github-hosted-runners
[gh-release]: https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases
[rename]: https://docs.github.com/en/repositories/creating-and-managing-repositories/renaming-a-repository
