# Tests

**Unit tests** (no Pi needed):

    python3 -m unittest discover -s tests -p "test_*.py"

`contract.py` lists what the app gets from each of the 35 routes it uses. `test_api_contract.py` asks the real server
for all of them, on the fake box in `fakebox/`. A new backend changes `fakebox/launch.py`, but not `contract.py`.
The same list can be checked on a running box without a password for the web page; this only reads:

    python3 tests/contract.py https://<hostname>.local:8443

**Checks on a Pi** (changes the device name and volume briefly, and puts them back; needs the Pi's sudo password once):

    DAC_HOST=rpi-2 tests/run_on_pi.sh

`DAC_HOST` is the SSH alias or address of the Pi. Other settings for the Pi checks are the
environment variables `DAC_API`, `DAC_CONFIG` and `DAC_OPT` (see the top of `rpi_checks.sh`).
