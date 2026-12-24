#!/usr/bin/env bash
# install.sh - Spotify DAC for Raspberry Pi OS Lite (Trixie, 64-bit)
#
#   sudo bash install.sh                     asks its questions the first time; later it keeps your settings
#   sudo bash install.sh --config my.conf    takes the answers from a file (see config.example)
#
# Safe to run again: it does only what is needed. The steps are in dac/setup/steps.py.
if [ -z "${BASH_VERSION:-}" ]; then exec /usr/bin/env bash "$0" "$@"; fi
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ "$(id -u)" -ne 0 ] && [ -z "${SPOTIFY_DAC_ROOT:-}" ]; then echo "Run it with sudo: sudo bash install.sh" >&2; exit 1; fi
if ! command -v python3 >/dev/null; then apt-get update -q && apt-get install -y -q python3; fi
exec python3 -B "$HERE/bin/dac" install "$@"
