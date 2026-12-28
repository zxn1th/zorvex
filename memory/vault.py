"""Authenticated encryption with an owner-readable local key.

Protects stored content from casual inspection, not an attacker who can read
both this user's files and key. Keep the key when backing up encrypted data.
"""
import os
from pathlib import Path
from memory.durable_files import locked_directory, protect_private_path, write_private_file
from cryptography.fernet import Fernet

PREFIX = 'zorvex:v1:'


def cipher(directory):
    directory = Path(directory).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == 'posix':
        directory.chmod(0o700)
    path = directory / '.vault.key'
    try:
        return _read_key(path)
    except FileNotFoundError:
        # First use is rare. Publish the complete key before another process
        # can encrypt data with it and flush its directory before returning.
        with locked_directory(directory):
            try:
                return _read_key(path)
            except FileNotFoundError:
                key = Fernet.generate_key()
                write_private_file(path, key)
                return Fernet(key)


def _read_key(path):
    if path.is_symlink():
        raise RuntimeError('Vault key must not be a symbolic link')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as stream:
        if os.name == 'nt':
            protect_private_path(path)
        elif os.fstat(fd).st_mode & 0o777 != 0o600:
            os.fchmod(fd, 0o600)
        return Fernet(stream.read())


def seal(text, directory):
    return PREFIX + cipher(directory).encrypt(text.encode('utf-8')).decode('ascii')


def make_unsealer(directory):
    """Reuse one key for a read operation, loading it on the first encrypted row."""
    path = Path(directory) / '.vault.key'
    vault = None

    def decrypt(text):
        nonlocal vault
        if not text.startswith(PREFIX):
            return text  # legacy plaintext; migration is explicit
        if vault is None:
            try:
                vault = _read_key(path)
            except FileNotFoundError as exc:
                raise RuntimeError('Vault key missing: restore the matching key from backup') from exc
        return vault.decrypt(text[len(PREFIX):].encode('ascii')).decode('utf-8')

    return decrypt


def unseal(text, directory):
    return make_unsealer(directory)(text)
