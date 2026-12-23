"""The installer's check of the hotspot password, run from install.sh itself."""
import os
import re
import subprocess
import tempfile
import unittest

INSTALLER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "install.sh")


class HotspotPasswordTests(unittest.TestCase):
    def check(self, password, stored):
        """Run the hotspot part of validate(). Returns what die() said, or "" when the answer is accepted."""
        with open(INSTALLER, encoding="utf-8") as fh:
            block = re.search(r'^  if \[ "\$HOTSPOT_ENABLED" = yes \].*?^  fi$', fh.read().split("validate() {")[1], re.S | re.M)
        with tempfile.TemporaryDirectory() as conf:
            if stored:
                with open(os.path.join(conf, "hotspot.env"), "w", encoding="utf-8") as fh:
                    fh.write('HOTSPOT_PASSWORD="stored-one"\n')
            script = 'set -euo pipefail\ndie() { echo "$1"; exit 1; }\n' + block.group(0)
            run = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False,
                                 env={"PATH": os.environ["PATH"], "CONF_DIR": conf, "HOTSPOT_ENABLED": "yes",
                                      "HOTSPOT_PASSWORD": password})
        self.assertEqual(run.stderr, "")
        self.assertEqual(run.returncode, 1 if run.stdout else 0)
        return run.stdout

    def test_empty_answer_keeps_the_stored_password(self):
        self.assertEqual(self.check("", stored=True), "")

    def test_first_install_needs_a_password(self):
        self.assertIn("8 to 63", self.check("", stored=False))

    def test_a_new_password_is_still_checked(self):
        self.assertIn("8 to 63", self.check("short", stored=True))
        self.assertIn("quotes", self.check('with"quote', stored=True))
        self.assertEqual(self.check("long-enough", stored=True), "")


if __name__ == "__main__":
    unittest.main()
