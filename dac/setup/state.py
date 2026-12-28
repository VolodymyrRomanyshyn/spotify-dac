"""Whether the owner has set up the box in the app.

"new": a box from the image that nobody has set up yet (image/first-start says so). "listen": it is set up, and the question whether
the music can be heard is left. None: it is set up. That is also the answer when there is no file, so an update never leads into the setup.
"""
import json
import os

from .. import files, paths

NEW, LISTEN = "new", "listen"


def read():
    try:
        found = json.loads(files.read(paths.WIZARD) or "{}")
        return found["state"] if found.get("state") in (NEW, LISTEN) else None
    except (OSError, ValueError, AttributeError):
        return None


def write(state):
    """None: the box is set up."""
    if state:
        files.write(paths.WIZARD, json.dumps({"state": state}))
    else:
        paths.WIZARD.unlink(missing_ok=True)
    os.sync()
