# Tests

**Unit tests** (no Pi needed):

    python3 -m unittest discover -s tests -p "test_*.py"

`contract.py` lists what the app gets from each of the 43 routes it uses. `test_api_contract.py` asks the real server
for all of them, on the fake box in `fakebox/`. A new backend changes `fakebox/launch.py`, but not `contract.py`.
The same list can be checked on a running box without a password for the web page; this only reads:

    python3 tests/contract.py https://<hostname>.local:8443

`fakes.py` has a Soloist and an mpv that speak the real protocols. `test_airplay.py` has an iPhone that behaves as recorded. `test_player.py` runs the whole player with them:
sources that take over from each other, the level, streams that drop, restarts.

`test_events.py` opens the long answer that tells the page every change: what it says, who gets it, and that nothing happens
without an open page. `test_live_page.py` runs the page's side of it (`web/static/live.js`) in a small browser made for the test, with the
JavaScript engine of macOS or Node; without one of them it is skipped.

`test_about.py` is about Settings > About: the address of the project without a password in it, and the names of sound cards. It runs the
page (`about.js`) in the same JavaScript engine, with the text that `about_page.js` collects.

`test_version.py` is about the version number: what the files `VERSION` and `CHANGELOG.md` say, and the command that raises the number, in
git folders made for the test. It also runs the page (`updates.js`) with the answers of several boxes, which are in `updates_page.js`.

`test_helper.py` checks what the web server can ask root for, and what keeps other websites out. In the other tests `fakes.ask_directly`
stands for the socket; the fake box has the real one.

`test_setup.py` runs the real installer into a temporary folder, with the system programs of `fakeroot/`: first and second
installation, update, errors in each step, power cuts, going back, updating from a version before the numbers with its own old programs, putting a backup back, and uninstalling. It takes some minutes; one part alone: `-p test_setup.py -k PowerCut`.

`test_wizard.py` is about the setup page: which answers it takes, which sound card it finds, and a whole run on the box of `test_setup.py`, with
errors, a power cut and going back to saved settings. `setup_page.js` looks at what the page says meanwhile. To see the pages of a new box
in a browser, without a Pi (it prints the port):

    python3 tests/fakebox/launch.py /tmp/new-box new

`test_console.py` checks what a connected screen shows, and who writes it. `test_wifi.py` has the two servers of port 80.

**Checks on a Pi** (changes the device name and volume briefly, and puts them back; needs the Pi's sudo password once):

    DAC_HOST=rpi-2 tests/run_on_pi.sh

`DAC_HOST` is the SSH alias or address of the Pi. Other settings for the Pi checks are the
environment variables `DAC_API`, `DAC_CONFIG` and `DAC_OPT` (see the top of `rpi_checks.sh`).
