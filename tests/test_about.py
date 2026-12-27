"""Settings > About: the address of the project, what the sound card says about itself, and the page (about_page.js)."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
os.environ.setdefault("SPOTIFY_DAC_ROOT", "/nonexistent/root-for-tests")

from dac import updates  # noqa: E402
from dac.api import status  # noqa: E402
from test_live_page import ENGINE  # noqa: E402

PAGE = "https://github.com/example/spotify-dac"
USB = """ 0 [vc4hdmi0       ]: vc4-hdmi - vc4-hdmi-0
                      vc4-hdmi-0
 1 [E30            ]: USB-Audio - E30
                      Topping E30 at usb-0000:01:00.0-1.3, high speed
"""


class AddressTests(unittest.TestCase):
    def test_every_way_to_clone_leads_to_the_page(self):
        for remote in (PAGE, PAGE + ".git", PAGE + "/", "http://github.com/example/spotify-dac.git", "git@github.com:example/spotify-dac.git",
                       "ssh://git@github.com:22/example/spotify-dac.git", "git://github.com/example/spotify-dac.git"):
            self.assertEqual(updates.web_address(remote), PAGE, remote)
        self.assertEqual(updates.web_address("https://git.example.com:8443/a/b.git"), "https://git.example.com:8443/a/b")

    def test_a_password_in_the_address_is_not_told(self):
        for remote in ("https://somebody:secret@github.com/example/spotify-dac.git", "https://secret@github.com/example/spotify-dac.git",
                       PAGE + ".git?token=secret", PAGE + ".git#secret"):
            self.assertEqual(updates.web_address(remote), PAGE, remote)

    def test_what_is_no_page(self):
        for remote in ("", "/home/pi/spotify-dac", "../spotify-dac", "file:///home/pi/spotify-dac", "javascript://github.com/alert", "work:example/spotify-dac",
                       "https://github.com", "https://github.com:port/example/x", 'https://github.com/"onclick="/x', "https://[broken/example/x"):
            self.assertIsNone(updates.web_address(remote), remote)


class CardTests(unittest.TestCase):
    def setUp(self):
        self.box = Path(tempfile.mkdtemp(prefix="about-"))
        self.addCleanup(shutil.rmtree, self.box)
        real = status.glob.glob
        for name, value in {"Path": lambda name: Path(str(name).replace("/proc", str(self.box), 1)), "HAT": self.box / "hat",
                            "glob": unittest.mock.Mock(glob=lambda pattern: real(pattern.replace("/proc", str(self.box), 1)))}.items():
            patch = unittest.mock.patch.object(status, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, name, text):
        (self.box / name).parent.mkdir(parents=True, exist_ok=True)
        (self.box / name).write_text(text, encoding="utf-8")

    def test_a_usb_card(self):
        self.write("asound/cards", USB)
        self.write("asound/card1/pcm0p/sub0/status", "state: RUNNING\n")
        self.write("asound/card1/pcm0p/sub0/hw_params", "access: MMAP_INTERLEAVED\nformat: S32_LE\nsubformat: STD\nchannels: 2\nrate: 96000 (96000/1)\n")
        found = status.card()
        self.assertEqual([(card["name"], card["driver"], card["title"]) for card in found["cards"]],
                         [("vc4hdmi0", "vc4-hdmi", "vc4-hdmi-0"), ("E30", "USB-Audio", "Topping E30")])
        self.assertEqual(found["streams"], [{"card": "E30", "state": "RUNNING", "rate": 96000, "channels": 2, "format": "S32_LE"}])
        self.assertEqual(found["hat"], {"product": None, "maker": None})

    def test_a_card_that_is_closed(self):
        self.write("asound/cards", USB)
        for name in ("status", "hw_params"):
            self.write("asound/card1/pcm0p/sub0/" + name, "closed\n")
        self.assertEqual(status.card()["streams"], [{"card": "E30", "state": "closed", "rate": None, "channels": None, "format": None}])

    def test_a_card_on_the_pins_says_its_name(self):
        self.write("hat/product", "Pi-DAC PRO\0")
        self.write("hat/vendor", "\0")
        self.assertEqual(status.card()["hat"], {"product": "Pi-DAC PRO", "maker": None})


class PageTests(unittest.TestCase):
    @unittest.skipUnless(ENGINE, "needs Node or macOS")
    def test_the_page(self):
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as script:
            script.write("if (typeof print === 'undefined') globalThis.print = console.log;\n")
            for path in (HERE.parent / "web/static/about.js", HERE / "about_page.js"):
                script.write(path.read_text(encoding="utf-8"))
            script.flush()
            done = subprocess.run([ENGINE, script.name], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout + done.stderr).strip(), "done")


if __name__ == "__main__":
    unittest.main()
