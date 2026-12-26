"""The helper: a small service that runs as root, and does for the web interface the few things that need it.

The web interface is open to the whole network at home, so it runs as the user "soloist", who can change nothing of the system.
What it may ask for is the list in actions.py; there is no action "run this". This file is the side that asks.
"""
import json
import socket
import time

from .. import paths
from ..system import ApiError

ANSWER_SECONDS = 300     # the longest is a check for a new Soloist (180) or the search for a network
CONNECT_SECONDS = 8      # the helper restarts with every update; a request in that moment waits for it
MOST_BYTES = 1024 * 1024  # of one question or answer; all stations, with letters written as \u017c, must fit
GONE = "The helper of the app does not answer. Restart the box."


def call(action, **values):
    """Asks the helper. Returns its answer, or raises the ApiError that it has raised."""
    line = json.dumps({"action": action, "values": values}).encode("utf-8") + b"\n"
    with _connect() as link:
        try:
            link.settimeout(ANSWER_SECONDS)
            link.sendall(line)
            with link.makefile("rb") as reader:
                answer = json.loads(reader.readline(MOST_BYTES))
        except (OSError, ValueError) as err:  # it ended in the middle
            print(f"helper: {action}: {type(err).__name__}: {err}", flush=True)
            raise ApiError(503, GONE)
    if answer.get("ok"):
        return answer["data"]
    raise ApiError(answer["status"], answer["error"])


def _connect():
    end = time.monotonic() + CONNECT_SECONDS
    while True:
        link = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            link.connect(str(paths.HELPER_SOCKET))
            return link
        except OSError as err:
            link.close()
            if time.monotonic() >= end:
                print(f"helper: {err}", flush=True)
                raise ApiError(503, GONE)
        time.sleep(0.2)
