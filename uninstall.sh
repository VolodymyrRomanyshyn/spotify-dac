#!/usr/bin/env bash
# uninstall.sh - removes everything install.sh set up.
#   sudo bash uninstall.sh           keeps the settings, the API key and the Spotify login
#   sudo bash uninstall.sh --purge   removes those too
if [ -z "${BASH_VERSION:-}" ]; then exec /usr/bin/env bash "$0" "$@"; fi
set -euo pipefail

exec python3 -B "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/bin/dac" uninstall "$@"
