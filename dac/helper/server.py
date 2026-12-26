"""The service "spotify-dac-helper": answers the web interface, and watches the network for the hotspot.

Only the user "soloist" and root can open its socket. A question and its answer are one line of JSON each:
    {"action": "airplay", "values": {"on": true}}     {"ok": true, "data": {}}  or  {"ok": false, "status": 409, "error": "..."}
"""
import json
import os
import shutil
import signal
import socketserver
import sys
import threading
import traceback

from .. import network, paths, settings, updater
from ..system import ApiError
from . import MOST_BYTES, actions

LOOK_SECONDS = 60
QUESTION_SECONDS = 10  # the question is there at once


class Handler(socketserver.StreamRequestHandler):
    timeout = QUESTION_SECONDS

    def handle(self):
        action = None
        try:
            line = self.rfile.readline(MOST_BYTES)
            try:
                question = json.loads(line)
                action, values = question["action"], question["values"]
            except (ValueError, KeyError, TypeError):
                raise ApiError(400, "a question is one line of JSON")
            answer = {"ok": True, "data": actions.do(action, values)}
        except ApiError as err:
            answer = {"ok": False, "status": err.status, "error": err.message}
        except OSError as err:  # nobody asks any more, or the disk is full
            print(f"helper: {action}: {err}", flush=True)
            answer = {"ok": False, "status": 500, "error": "internal error, see the journal"}
        except Exception:
            traceback.print_exc()
            answer = {"ok": False, "status": 500, "error": "internal error, see the journal"}
        try:
            self.wfile.write(json.dumps(answer).encode("utf-8") + b"\n")
        except OSError:
            pass  # the web interface was restarted meanwhile


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32

    def server_bind(self):
        """The socket is for root alone until it belongs to the group."""
        path = paths.HELPER_SOCKET
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        before = os.umask(0o177)
        try:
            super().server_bind()
        finally:
            os.umask(before)
        if os.geteuid() == 0:
            shutil.chown(path, group=paths.SOLOIST_USER)
        path.chmod(0o660)


def look_after_soloist(closed):
    while not closed.wait(LOOK_SECONDS):
        updater.end_trial()


def main():
    if sys.argv[1:] == ["--check"]:  # every module is loaded by now: this version can start (the installer asks)
        return
    signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(0))  # so that "finally" runs
    try:  # a certificate of the user's own, or one that was just made when the power went: without its key there is no app
        settings.open_to_the_app()
    except OSError as err:
        print(f"helper: the app may not be able to read its password: {err}", flush=True)
    watcher = network.Watcher(actions.wifi, fallback_seconds=int(settings.current()["HOTSPOT_FALLBACK_SECONDS"]))
    watcher.setup_page_used = actions.setup_page_used
    watch = network.Watch(actions.wifi, watcher, actions.changing)
    with Server(str(paths.HELPER_SOCKET), Handler) as server:
        watch.start()
        closed = threading.Event()
        threading.Thread(target=look_after_soloist, args=(closed,), daemon=True).start()
        try:
            server.serve_forever()
        finally:
            closed.set()
            watch.close()
