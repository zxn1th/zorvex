"""Durable, owner-private file commits for local Zorvex stores."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat

_IS_WINDOWS = os.name == "nt"

if not _IS_WINDOWS:
    import fcntl


def protect_private_path(path: Path) -> None:
    """Restrict a Windows file to the current account; fail closed on ACL errors."""
    if not _IS_WINDOWS:
        return
    try:
        import win32api
        import win32con
        import win32security
        token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32con.TOKEN_QUERY,
        )
        try:
            user_sid = win32security.GetTokenInformation(
                token, win32security.TokenUser,
            )[0]
        finally:
            win32api.CloseHandle(token)
        acl = win32security.ACL()
        acl.AddAccessAllowedAce(
            win32security.ACL_REVISION, win32con.FILE_ALL_ACCESS, user_sid,
        )
        security_info = (win32security.DACL_SECURITY_INFORMATION
                         | win32security.PROTECTED_DACL_SECURITY_INFORMATION)
        win32security.SetNamedSecurityInfo(
            os.fspath(path), win32security.SE_FILE_OBJECT, security_info,
            None, None, acl, None,
        )
    except Exception as exc:
        raise PermissionError("Could not restrict this private file to the current Windows account") from exc


def _sync(fd: int) -> None:
    if not _IS_WINDOWS and hasattr(fcntl, "F_FULLFSYNC"):
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    else:
        os.fsync(fd)


@contextmanager
def locked_directory(directory: Path):
    """Serialize a directory's writers using a process lock on both platforms."""
    directory = Path(directory)
    if _IS_WINDOWS:
        import msvcrt

        lock_path = directory / ".zorvex.lock"
        if lock_path.is_symlink():
            raise PermissionError("Private storage lock must not be a symbolic link")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600)
        locked = False
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise PermissionError("Private storage lock is not a regular file")
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
                os.fsync(fd)
            protect_private_path(lock_path)
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            locked = True
            yield
        finally:
            if locked:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                finally:
                    os.close(fd)
            else:
                os.close(fd)
        return

    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def write_private_file(path: Path, data: bytes) -> None:
    """Publish a complete private file atomically and durably."""
    path = Path(path)
    temporary = path.with_name(f".{path.name}.zorvex-pending")
    # Reclaim a staging file left by a killed writer. Exclusive creation below
    # refuses symlinks and ensures no existing inode is ever modified.
    temporary.unlink(missing_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    if _IS_WINDOWS:
        flags |= getattr(os, "O_BINARY", 0)
    fd = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            _sync(stream.fileno())
        protect_private_path(temporary)
        os.replace(temporary, path)
        if not _IS_WINDOWS:
            directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                _sync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)
