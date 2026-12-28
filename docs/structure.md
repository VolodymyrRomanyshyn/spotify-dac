# Folder structure

```
install.sh, uninstall.sh    short: they start bin/dac
bootstrap.sh                git, clone, install.sh
config.example              answers for an installation without questions
VERSION, CHANGELOG.md       the number of this version, and what is new in each one: see versions.md
bin/                        the programs of the box; /usr/local/sbin has links to them
  dac                       the command: update, rollback, settings, status, uninstall
  dac-update                updates of Soloist and of the system packages
  dac-backup                backup and restore of the whole box
  dac-status                how the box is doing, in the terminal
  dac-helper                the service that is root for the web server
  dac-console               writes the text for a connected screen
  nespi-power, nespi-fan    the case
dac/                        the backend, one Python package
  paths.py                  every path of an installed box
  release.py                reads the version number and the notes of the changelog
  settings.py               every setting: default and rule; the only code that reads and writes them
  files.py                  writing a file safely
  player.py                 which source has the DAC, and the one level of all sources
  sources/                  spotify.py (over websocket.py), radio.py, airplay.py: what each one plays, and how to control it
  audio.py                  PipeWire: the DAC as the output at 100%, and which streams play
  volume.py                 the level: kept over a restart, and guarded in the first seconds of Spotify
  stations.py               my stations and the catalogs
  system.py                 running programs, and the error that the user sees
  server.py, api/           the web server and its routes; it runs as the user soloist
  helper/                   what the web server asks root to do: actions.py is the whole list, server.py answers on a socket
  network.py                Wi-Fi, the hotspot, and what watches the network; this and the next three run in the helper
  apply.py                  makes the services follow a changed setting
  console.py                what a connected screen shows above the login line
  soundcard.py              which sound card the box has, and the melody of the setup
  backup_file.py            the backup that is downloaded for a new card: what is in it, and what is taken from one
  sealed.py                 locks that file with its password
  wizard.py                 the setup page of the app: checks its answers, starts the setup, goes back to saved settings
  updates.py, soloist.py    updates of the app and of Soloist, as the app shows them
  updater.py                the program dac-update: Soloist and the system packages
  cli.py                    the command "dac"
  setup/                    installing, updating, going back, uninstalling
    steps.py                the 11 steps
    box.py                  one run: its steps, its record, and the way back when it does not work
    engine.py               shows and logs the steps, starts programs
    versions.py             the folders of the versions, their system files, and the switch
    services.py             which services run, when they restart, and whether they work
    source.py               git, and what a version consists of
    questions.py            the dialogs
    state.py                whether the box waits for the setup page
    record.py               what the app shows about an update; one at a time
files/                      systemd, PipeWire, WirePlumber and NetworkManager files
web/static/                 the app
radio/                      station catalogs and the starter list
tools/                      for the developer, not on the box: bump_version.py raises the version number
tests/                      see tests/README.md
docs/
```

On a box:

```
/opt/spotify-dac/versions/<commit>/   a complete version; system.json lists its files outside of /opt
/opt/spotify-dac/current, previous    links to the version in use and to the one before
/etc/spotify-dac/                     settings, passwords, my stations, certificate
/var/lib/spotify-dac/                 state of updates
/var/lib/spotify-dac/app/             state of the web server: the volume
/run/spotify-dac/                     the same until the box restarts: what plays, the level Soloist starts with
/run/spotify-dac-helper/socket        where the web server asks the helper
/run/issue.d/spotify-dac.issue        the text for a connected screen; /run/spotify-dac-console/ has its lock and how far the first start is
/etc/NetworkManager/dispatcher.d/90-spotify-dac   looks at this text again when the network changes
/var/lib/spotify-dac-setup/           during a download or a switch: what to do, so that it can be repaired or finished after a power cut; wizard.json
                                      while the box waits for the setup page
/var/lib/soloist/                     the Spotify login
/var/backups/spotify-dac/             backups: 5 of a person, 5 of the box itself, and those with a title
/var/log/spotify-dac-install.log      what each installation and update did
```

The goal of the redesign is in [backend-design.md](backend-design.md), section 2. The plugin layout that this file described
before is replaced by it.
