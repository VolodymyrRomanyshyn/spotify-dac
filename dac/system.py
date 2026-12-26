"""Running programs, and the error that the user sees. Used by the sources of music and by the web interface."""
import os
import pwd
import signal
import subprocess

from . import paths


class ApiError(Exception):
    """An error with an HTTP status code. The message is shown to the user."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def in_english():
    """The environment for a program whose answer is read here: pactl, for example, translates "Volume" on a box in another language."""
    return {**os.environ, "LC_ALL": "C.UTF-8"}


def run(args, timeout=10):
    """Run a command with an argument list (never a shell). Returns (returncode, stdout, stderr), in English."""
    try:
        process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                                   env=in_english(), start_new_session=True)
    except FileNotFoundError:
        raise ApiError(503, f"{args[0]} is not installed")
    with process:
        try:
            out, err = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ApiError(504, f"{args[0]} did not answer in {timeout} s")
        finally:
            if process.returncode is None:
                kill(process)
    return process.returncode, out, err


def kill(process):
    """Ends a program that was started with start_new_session, and what it has started: runuser waits for its program, and a signal
    for runuser alone would leave that one behind."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        pass  # it has ended


def systemctl(*args, timeout=60):
    """Runs systemctl. Returns (True, "") on success, or (False, what systemctl said)."""
    rc, out, err = run(["systemctl", *args], timeout=timeout)
    return rc == 0, (err or out).strip() or f"exit code {rc}"


def session_folder():
    """The runtime folder of the user "soloist", whose session has PipeWire, or None when there is no such user."""
    try:
        return paths.real(f"/run/user/{pwd.getpwnam(paths.SOLOIST_USER).pw_uid}")
    except KeyError:
        return None


def in_session(*command):
    """The command as the user "soloist", in the session that plays the sound. The web interface runs as this user already."""
    folder = session_folder()
    if folder is None:
        raise ApiError(503, f"user '{paths.SOLOIST_USER}' does not exist; the installer creates it")
    become = ["runuser", "-u", paths.SOLOIST_USER, "--"] if os.geteuid() == 0 else []
    return [*become, "env", f"XDG_RUNTIME_DIR={folder}", *command]


def service_runs(name):
    """Whether a service has a running process. Asks the kernel, so it costs nothing, unlike "systemctl is-active"."""
    try:
        text = paths.real(f"/sys/fs/cgroup/system.slice/{name}.service/cgroup.events").read_text(encoding="utf-8")
    except OSError:
        return False
    return "populated 1" in text.splitlines()
