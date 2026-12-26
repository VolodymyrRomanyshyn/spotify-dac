"""bootstrap.sh: how the installer is started on a new box."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKES = {
    "id": "echo 0",
    "getent": "echo root:x:0:0::/root:/bin/sh",
    "git": 'for folder in "$@"; do :; done; mkdir -p "$folder"; echo \'echo "installer: $*"; [ -t 0 ] && echo "with keys"\' > "$folder/install.sh"',
}


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name, text in FAKES.items():
            (self.folder / name).write_text(f"#!/bin/sh\n{text}\n")
            (self.folder / name).chmod(0o755)

    def run_it(self, *command, **options):
        env = {"PATH": f"{self.folder}:{os.environ['PATH']}", "SPOTIFY_DAC_DIR": str(self.folder / "clone")}
        done = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=20, check=False, **options)
        return done.stdout

    def test_the_command_of_the_readme(self):
        text = (ROOT / "bootstrap.sh").read_text()
        self.assertIn('sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/', (ROOT / "README.md").read_text())
        ours, its = os.openpty()
        self.addCleanup(os.close, ours)
        self.addCleanup(os.close, its)
        output = self.run_it("bash", "-c", text, stdin=its)
        self.assertIn("installer: \nwith keys\n", output)

    def test_no_dialog_without_keys(self):
        output = self.run_it("bash", input=(ROOT / "bootstrap.sh").read_text())  # curl ... | sudo bash
        self.assertNotIn("installer: ", output)
        self.assertIn(f"sudo bash {self.folder / 'clone'}/install.sh", output)

    def test_answers_from_a_file_need_no_keys(self):
        output = self.run_it("bash", "-s", "--", "--config", "my.conf", input=(ROOT / "bootstrap.sh").read_text())
        self.assertIn("installer: --config my.conf\n", output)


if __name__ == "__main__":
    unittest.main()
