"""How the page follows the box (web/static/live.js), in the JavaScript engine of macOS or in Node. See live_page.js."""
import re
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

    @unittest.skipUnless(ENGINE, "needs Node or macOS")
    def test_the_addresses_of_the_hotspot(self):
        """At home the page may be open by a number that means nothing on the hotspot."""
        code = re.search(r"^function hotspotAddresses\(.*?^}$", (HERE.parent / "web/static/network.js").read_text(encoding="utf-8"), re.M | re.S)
        self.assertIsNotNone(code)
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as script:
            script.write("if (typeof print === 'undefined') globalThis.print = console.log;\n" + code.group(0))
            script.write('\nfor (const host of ["kitchen.local", "192.0.2.7"]) print(hotspotAddresses(host).join(" "));\n')
            script.flush()
            done = subprocess.run([ENGINE, script.name], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout + done.stderr).splitlines(), ["http://kitchen.local http://10.42.0.1", "http://10.42.0.1"])


if __name__ == "__main__":
    unittest.main()
