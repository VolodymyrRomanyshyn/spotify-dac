"""How the page follows the box (web/static/live.js), in the JavaScript engine of macOS or in Node. See live_page.js."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
ENGINE = shutil.which("node") or (JSC if Path(JSC).exists() else None)


class LivePageTests(unittest.TestCase):
    @unittest.skipUnless(ENGINE, "needs Node or macOS")
    def test_the_page(self):
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as script:
            script.write("if (typeof print === 'undefined') globalThis.print = console.log;\n")
            for path in (HERE / "live_browser.js", HERE.parent / "web/static/live.js", HERE / "live_page.js"):
                script.write(path.read_text(encoding="utf-8"))
            script.flush()
            done = subprocess.run([ENGINE, script.name], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout + done.stderr).strip(), "done")


if __name__ == "__main__":
    unittest.main()
