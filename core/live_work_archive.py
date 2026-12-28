"""Private, expiring snapshots from an explicitly started live work session."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import stat
import threading
import time
import uuid


if os.name == "nt":
    _LOCAL_DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    ROOT = _LOCAL_DATA / "AURVYN" / "Zorvex" / "live_work"
else:
    ROOT = Path(__file__).resolve().parents[1] / "memory" / "live_work"
_DAY_NS = 86_400 * 10**9
_MAX_FRAME_BYTES = 1024**2
_MAX_ARCHIVE_BYTES = 512 * 1024**2
_SCAN_INTERVAL_NS = 300 * 10**9
_DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FRAME_NAME = re.compile(
    r"work-\d{8}T\d{6}Z-(\d{19})-([17])-[0-9a-f]{32}-[0-9a-f]{8}\.jpg(?P<partial>\.part)?"
)


class LiveWorkArchive:
    """Store only approved frames supplied by the existing live capture loop.

    The archive performs no capture of its own. A single instance is shared
    across connections so cleanup and publication cannot overlap.
    """

    def __init__(self, root=ROOT, *, max_bytes=_MAX_ARCHIVE_BYTES):
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("Archive capacity must be a positive number of bytes")
        self.root = Path(root).absolute()
        self._max_bytes = max_bytes
        self._bytes = 0
        self._scanned_at = None
        self._lock = threading.Lock()

    def begin(self, retention_days=7) -> LiveWorkRecording:
        if type(retention_days) is not int or retention_days not in (1, 7):
            raise ValueError("Choose 1 or 7 days for live work recording retention")
        return LiveWorkRecording(self, retention_days)

    def _open_root(self, *, create=False):
        if os.name == "nt":
            if self.root.is_symlink() or self.root.parent.is_symlink():
                raise PermissionError("Live work archive directories must not be symbolic links")
            if create:
                self.root.mkdir(parents=True, exist_ok=True)
            if self.root.is_symlink() or not self.root.is_dir():
                raise PermissionError("Live work archive directory is unavailable")
            return self.root
        parent = os.open(self.root.parent, _DIRECTORY_FLAGS)
        try:
            if create:
                try:
                    os.mkdir(self.root.name, 0o700, dir_fd=parent)
                except FileExistsError:
                    pass
            directory = os.open(self.root.name, _DIRECTORY_FLAGS, dir_fd=parent)
        finally:
            os.close(parent)
        try:
            observed = os.fstat(directory)
            if observed.st_uid != os.geteuid():
                raise PermissionError("Live work archive must belong to the current OS user")
            if stat.S_IMODE(observed.st_mode) != 0o700:
                os.fchmod(directory, 0o700)
            return directory
        except BaseException:
            os.close(directory)
            raise

    def folder_for_viewing(self) -> Path:
        """Validate the local archive directory before opening it in the file browser."""
        with self._lock:
            directory = self._open_root(create=True)
            if os.name != "nt":
                os.close(directory)
        return self.root

    def cleanup(self) -> int:
        """Delete expired snapshots and stale partial files from this archive."""
        with self._lock:
            try:
                directory = self._open_root()
            except FileNotFoundError:
                return 0
            try:
                return self._prune(directory, time.time_ns())
            finally:
                if os.name != "nt":
                    os.close(directory)

    def _prune(self, directory, now, *, incoming=0):
        expired = []
        retained = []
        with os.scandir(directory) as files:
            for entry in files:
                match = _FRAME_NAME.fullmatch(entry.name)
                if not match:
                    continue
                try:
                    observed = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(observed.st_mode):
                    continue
                captured = int(match[1])
                retention = _SCAN_INTERVAL_NS if match["partial"] else int(match[2]) * _DAY_NS
                if now >= captured + retention:
                    expired.append(entry.name)
                else:
                    retained.append((captured, entry.name, observed.st_size))
        removed = 0
        for name in expired:
            try:
                if os.name == "nt":
                    (directory / name).unlink()
                else:
                    os.unlink(name, dir_fd=directory)
                removed += 1
            except FileNotFoundError:
                pass
        total = sum(size for _, _, size in retained)
        if total + incoming > self._max_bytes:
            # Make room in batches so an archive at capacity need not rescan
            # thousands of items for each newly captured frame.
            reserve = min(self._max_bytes, max(incoming, self._max_bytes // 8))
            for _, name, size in sorted(retained):
                try:
                    if os.name == "nt":
                        (directory / name).unlink()
                    else:
                        os.unlink(name, dir_fd=directory)
                    removed += 1
                except FileNotFoundError:
                    pass
                total -= size
                if total <= self._max_bytes - reserve:
                    break
        self._bytes = total
        self._scanned_at = now
        return removed

    def _save(self, recording, frame, digest):
        with self._lock:
            if recording.closed or recording._last_digest == digest:
                return False
            size = len(frame)
            if size > self._max_bytes:
                raise ValueError("Screen frame exceeds the live work archive capacity")
            now = time.time_ns()
            timestamp = datetime.fromtimestamp(now // 10**9, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            recording._sequence += 1
            name = (f"work-{timestamp}-{now:019d}-{recording.retention_days}-"
                    f"{recording._id}-{recording._sequence:08x}.jpg")
            partial = name + ".part"
            directory = self._open_root(create=True)
            try:
                if (self._scanned_at is None or now - self._scanned_at >= _SCAN_INTERVAL_NS
                        or self._bytes + size > self._max_bytes):
                    self._prune(directory, now, incoming=size)
                if recording.closed:
                    return False
                if os.name == "nt":
                    partial_path, final_path = directory / partial, directory / name
                    fd = os.open(partial_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                else:
                    partial_path = final_path = None
                    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(frame)
                        stream.flush()
                        os.fsync(stream.fileno())
                    if recording.closed:
                        return False
                    if os.name == "nt":
                        os.replace(partial_path, final_path)
                    else:
                        os.replace(partial, name, src_dir_fd=directory, dst_dir_fd=directory)
                    if recording.closed:
                        if os.name == "nt":
                            final_path.unlink()
                        else:
                            os.unlink(name, dir_fd=directory)
                        return False
                finally:
                    try:
                        if os.name == "nt":
                            partial_path.unlink()
                        else:
                            os.unlink(partial, dir_fd=directory)
                    except FileNotFoundError:
                        pass
                self._bytes += size
                recording._last_digest = digest
                return True
            finally:
                if os.name != "nt":
                    os.close(directory)


class LiveWorkRecording:
    """One consented capture interval. Stop never waits for filesystem I/O."""

    def __init__(self, archive, retention_days):
        self._archive = archive
        self.retention_days = retention_days
        self._id = uuid.uuid4().hex
        self._sequence = 0
        self._closed = threading.Event()
        self._last_digest = None

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def stop(self) -> None:
        self._closed.set()

    def save(self, frame: bytes) -> bool:
        if self.closed:
            return False
        if (not isinstance(frame, bytes) or not 4 <= len(frame) <= _MAX_FRAME_BYTES
                or not frame.startswith(b"\xff\xd8") or not frame.endswith(b"\xff\xd9")):
            raise ValueError("Live work archive needs a JPEG frame up to 1 MiB")
        digest = hashlib.blake2s(frame).digest()
        return self._archive._save(self, frame, digest)
