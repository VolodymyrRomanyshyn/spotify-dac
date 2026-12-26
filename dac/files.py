"""Writing files so that a power cut leaves the old one or the new one, never half of one."""
import contextlib
import fcntl
import os
import shutil

from . import paths


def write(path, content, mode=0o644, group=None):
    """content: text or bytes. The owner is root. The mode is right before the content is there: it may be a password."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    data = content.encode("utf-8") if isinstance(content, str) else content
    try:
        with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            if os.geteuid() == 0:
                os.fchown(handle.fileno(), 0, 0)
                if group:
                    shutil.chown(new, group=group)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(new, mode)
        os.replace(new, path)
    finally:
        new.unlink(missing_ok=True)


def link(path, target):
    """A symbolic link, also in the place of a file or of another link."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    os.symlink(target, new)
    os.replace(new, path)


def open_lock(path):
    """For root alone, from the first moment: who can read the file can hold the lock."""
    handle = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab")
    os.fchmod(handle.fileno(), 0o600)  # one from before
    return handle


@contextlib.contextmanager
def settings_lock():
    """Held around each read-change-write of the settings, by the app and by the setup."""
    paths.CONF.mkdir(parents=True, exist_ok=True)
    with open_lock(paths.CONFIG.with_name("config.lock")) as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def read(path):
    """The text, or None when there is no such file."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def is_installed():
    """Whether this box has an installation, with versions or from before them."""
    return paths.CONFIG.exists() and (paths.CURRENT.exists() or (paths.OPT / "web").exists() or (paths.UNITS / "soloist.service").exists())
