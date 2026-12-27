"""Where a version comes from: the project folder (a git clone), or the folder of an installed version."""
import contextlib
import hashlib
import json
import os
import pwd
import subprocess
import time
from collections import namedtuple
from pathlib import Path

from .. import files, paths, release, settings
from .engine import SetupError

# what a version consists of
PARTS = ("bin", "dac", "files", "radio", "web", "install.sh", "uninstall.sh", "config.example", release.NUMBER_FILE, release.NOTES_FILE)
VERSION_FILE = "version.json"  # older programs read it too, and take one with more keys for damaged: the number stays in its own file
RELEASE_BRANCHES = ("main", "stable")
TOO_LONG = "did not answer in"
# what git says when it does not get through to GitHub
NO_INTERNET = ("resolve host", "unable to access", "Could not connect", "onnection", "timed out", "early EOF", "RPC failed",
               "read from remote repository", TOO_LONG)
Version = namedtuple("Version", "id commit subject")


def git(folder, *args, timeout=60):
    """SetupError with git's own words."""
    return as_owner(folder, "git", "-C", str(folder), *args, timeout=timeout)


def as_owner(folder, *command, timeout=60):
    """Runs a program as the owner of the clone, so that root leaves no files behind there."""
    command = list(command)
    owner = pwd.getpwuid(os.stat(folder).st_uid)
    if os.geteuid() == 0 and owner.pw_uid != 0:
        command = ["runuser", "-u", owner.pw_name, "--"] + command
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False,
                              stdin=subprocess.DEVNULL, env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C.UTF-8"})
    except FileNotFoundError:
        raise SetupError(f"{command[0]} is not installed.") from None
    except subprocess.TimeoutExpired:
        raise SetupError(f"git {TOO_LONG} {timeout} s.") from None
    if done.returncode:
        raise SetupError("git: " + (done.stderr.strip() or done.stdout.strip() or "failed"))
    return done.stdout.rstrip("\n")


def clone_folder():
    """The project folder that updates come from. The installer writes it into the settings."""
    folder = settings.stored().get("SOURCE_DIR")
    if not folder or not (Path(folder) / ".git").exists():
        raise SetupError("The project folder is not known.", "Run the installer from the cloned project once.")
    return Path(folder)


def branch_of(folder):
    return git(folder, "rev-parse", "--abbrev-ref", "HEAD")


def fetch(folder, branch):
    """Asks GitHub, and remembers when it answered."""
    try:
        git(folder, "fetch", "-q", "origin", branch, timeout=120)
    except SetupError as err:
        if "couldn't find remote ref" in err.reason:
            raise SetupError(f'The branch "{branch}" is no longer on GitHub.') from None
        if any(text in err.reason for text in NO_INTERNET):
            raise SetupError("Could not reach GitHub. Check the internet connection.") from None
        raise SetupError("The project folder on the box cannot be updated. " + err.reason.splitlines()[-1], f"Look at it: git -C {folder} fetch") from None
    try:
        files.write(paths.CHECKED, f"{int(time.time())}\n")
    except OSError as err:
        print(f"the time of the check was not saved: {err}", flush=True)


def download(folder):
    """The newest commit of the branch into the clone. After a power cut in the middle, the next one repairs the clone first."""
    branch = branch_of(folder)
    if paths.DOWNLOADING.exists():
        repair(folder, branch)
        paths.DOWNLOADING.unlink()
    if not git(folder, "status", "--porcelain", "--untracked-files=no"):  # else a repair would undo what somebody has changed there
        with contextlib.suppress(OSError):  # it is only for a power cut
            files.write(paths.DOWNLOADING, "")
            os.sync()
    try:
        fetch(folder, branch)
        merge(folder, branch)
        os.sync()
    finally:  # only a power cut leaves it
        with contextlib.suppress(OSError):
            paths.DOWNLOADING.unlink()


def repair(folder, branch):
    """Ends what was cut off. Going back to the old commit is not enough: files that only the new one has would stay, and git
    does not write over a file that it does not know."""
    as_owner(folder, "find", str(folder / ".git"), "-name", "*.lock", "-type", "f", "-delete")
    try:
        git(folder, "merge-base", "--is-ancestor", "HEAD", f"origin/{branch}")
    except SetupError:  # the clone has commits of its own
        git(folder, "reset", "-q", "--hard")
    else:
        git(folder, "reset", "-q", "--hard", f"origin/{branch}")


def merge(folder, branch):
    try:
        git(folder, "merge", "-q", "--ff-only", f"origin/{branch}")
    except SetupError as err:
        raise SetupError("The project folder on the box has changes of its own, so the update cannot be applied.",
                         f"Look at it: git -C {folder} status") from err


def read_version(folder):
    """The version in a folder of /opt/spotify-dac/versions, or None."""
    try:
        return Version(**json.loads((Path(folder) / VERSION_FILE).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def number(folder):
    """The number of the version in a folder, or None: versions before 1.0.0 have none."""
    return release.number(_text(Path(folder) / release.NUMBER_FILE))


def notes(folder):
    """The text of its changelog, or None."""
    return _text(Path(folder) / release.NOTES_FILE)


def _text(path):
    try:
        return files.read(path)
    except (OSError, ValueError):
        return None


def at_commit(folder, commit, name):
    """The text of a file as it is in a commit that the clone knows, or None. Nothing in the project folder changes."""
    try:
        return git(folder, "show", f"{commit}:{name}")
    except (SetupError, ValueError):
        return None


def releases(folder):
    """The commits that brought a new number to a branch that boxes follow. For a merge that is the merge itself."""
    found = set()
    for branch in RELEASE_BRANCHES:
        with contextlib.suppress(SetupError):  # a clone does not have to know both
            found.update(git(folder, "log", "--first-parent", "--format=%H", f"origin/{branch}", "--", release.NUMBER_FILE).split())
    return found


def title(folder, version):
    """What the terminal calls a version: "1.2.0 (<id>)", or only its id."""
    known = number(folder)
    return f"{known} ({version.id})" if known else version.id


def installed():
    return read_version(paths.CURRENT)


def identify(folder):
    """The version that a folder would install. A clone with changes that are not committed gets an id of its own."""
    known = read_version(folder)
    if known:
        return known
    if not (Path(folder) / ".git").exists():
        raise SetupError("This folder is not a clone of the project.", "Install with bootstrap.sh, see the README.")
    commit, subject = git(folder, "log", "-1", "--format=%H%n%s").split("\n", 1)
    changes = git(folder, "status", "--porcelain", "--untracked-files=no", "--", *PARTS)
    if not changes:
        return Version(commit[:12], commit, subject)
    return Version(f"{commit[:12]}-{digest(folder, tracked(folder))[:6]}", commit, subject + " (with changes)")


def tracked(folder):
    """The files of the version, as names below the folder."""
    names = git(folder, "ls-files", "-z", "--", *PARTS).split("\0")
    return [name for name in names if name and (Path(folder) / name).is_file()]


def digest(folder, names):
    """Changes when the content of one of these files or folders changes. Compiled Python files do not count."""
    total = hashlib.sha256()
    for name in sorted(names):
        path = Path(folder) / name
        inner = sorted(p for p in path.rglob("*") if p.is_file() and "__pycache__" not in p.parts) if path.is_dir() else [path]
        for file in inner:
            if file.is_file():
                total.update(f"{file.relative_to(folder)}\0{file.stat().st_mode & 0o111}\0".encode() + file.read_bytes() + b"\0")
    return total.hexdigest()
