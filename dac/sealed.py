"""A file that only its password opens: the backup of the settings that the user downloads.

    first line   what the file is, and the number of this format
    16 bytes     salt
    32 bytes     HMAC-SHA256 of everything else in the file
    the rest     the content, encrypted by openssl with AES-256-CBC

Python itself has no cipher. openssl is on every box, it makes the certificate too. Both keys come from the password with scrypt, so that
guessing takes long. The check is done before openssl sees anything: a file that was changed, or a wrong password, is never decrypted.
"""
import hashlib
import hmac
import os
import secrets
import subprocess

HEAD = b"music box backup 1\n"
SALT, MAC = 16, 32
MOST_BYTES = 700 * 1024  # as base64 it must fit into one question to the helper
WORK = {"n": 2 ** 15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}  # a fixed amount: a file cannot ask for more
SECONDS = 30


class SealedError(Exception):
    """The text is for the user."""


def _keys(password, salt):
    if not hasattr(hashlib, "scrypt"):
        raise SealedError("This box cannot lock files")
    both = hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=64, **WORK)
    return both[:32], both[32:]


def _openssl(data, key, *how):
    """The key goes through a pipe: everybody on the box can see the words of a command."""
    reading, writing = os.pipe()
    try:
        os.write(writing, key.hex().encode() + b"\n")
        os.close(writing)
        writing = None
        done = subprocess.run(["openssl", "enc", *how, "-aes-256-cbc", "-pbkdf2", "-iter", "1", "-md", "sha256", "-pass", f"fd:{reading}"],
                              input=data, capture_output=True, pass_fds=(reading,), timeout=SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        raise SealedError("The box cannot encrypt: openssl does not work")
    finally:
        os.close(reading)
        if writing is not None:
            os.close(writing)
    if done.returncode != 0:
        raise SealedError("The box cannot encrypt: openssl does not work")
    return done.stdout


def _mac(key, salt, secret):
    return hmac.new(key, HEAD + salt + secret, hashlib.sha256).digest()


def seal(content, password):
    salt = secrets.token_bytes(SALT)
    key, check = _keys(password, salt)
    secret = _openssl(content, key, "-e", "-salt")
    if _openssl(secret, key, "-d") != content:  # a backup that cannot be read is worse than none
        raise SealedError("The box cannot encrypt: openssl does not work")
    file = HEAD + salt + _mac(check, salt, secret) + secret
    if len(file) > MOST_BYTES:
        raise SealedError("The backup is too big for a file")
    return file


def unseal(file, password):
    if not file.startswith(HEAD) or len(file) <= len(HEAD) + SALT + MAC or len(file) > MOST_BYTES:
        raise SealedError("This is not a backup of a music box")
    rest = file[len(HEAD):]
    salt, found, secret = rest[:SALT], rest[SALT:SALT + MAC], rest[SALT + MAC:]
    key, check = _keys(password, salt)
    if not hmac.compare_digest(found, _mac(check, salt, secret)):
        raise SealedError("Wrong password, or the file is damaged")
    return _openssl(secret, key, "-d")
