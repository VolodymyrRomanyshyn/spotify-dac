"""The sources of music: Spotify, internet radio and AirPlay. player.py decides which one has the DAC."""
import shutil

from .. import paths, settings

FEATURE_KEYS = {"spotify": "SPOTIFY_ENABLED", "radio": "RADIO_ENABLED", "airplay": "AIRPLAY_ENABLED"}
# A source is only offered when the installer put its parts on this device.
INSTALLED_CHECKS = {
    "spotify": lambda: paths.SOLOIST.exists() and (paths.UNITS / "soloist.service").exists(),
    "radio": lambda: shutil.which("mpv") is not None,
    "airplay": lambda: shutil.which("shairport-sync") is not None and (paths.UNITS / "spotify-dac-airplay.service").exists(),
}


def installed(name):
    """Whether the installer put this source's parts on the device."""
    return INSTALLED_CHECKS[name]()


def feature_on(name):
    """Whether a source is installed and turned on."""
    return installed(name) and settings.is_on(FEATURE_KEYS[name])
