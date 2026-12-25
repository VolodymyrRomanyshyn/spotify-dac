"""Running programs, and the error that the user sees. Used by the sources of music and by the web interface."""
import pwd
import subprocess

from . import paths


class ApiError(Exception):
    """An error with an HTTP status code. The message is shown to the user."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def run(args, timeout=10):
    """Run a command with an argument list (never a shell). Returns (returncode, stdout, stderr)."""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        raise ApiError(503, f"{args[0]} is not installed")
    except subprocess.TimeoutExpired:
        raise ApiError(504, f"{args[0]} did not answer in {timeout} s")
    return done.returncode, done.stdout, done.stderr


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
    """The command as the user "soloist", in the session that plays the sound."""
    folder = session_folder()
    if folder is None:
        raise ApiError(503, f"user '{paths.SOLOIST_USER}' does not exist; the installer creates it")
    return ["runuser", "-u", paths.SOLOIST_USER, "--", "env", f"XDG_RUNTIME_DIR={folder}", *command]


def service_runs(name):
    """Whether a service has a running process. Asks the kernel, so it costs nothing, unlike "systemctl is-active"."""
    try:
        text = paths.real(f"/sys/fs/cgroup/system.slice/{name}.service/cgroup.events").read_text(encoding="utf-8")
    except OSError:
        return False
    return "populated 1" in text.splitlines()
