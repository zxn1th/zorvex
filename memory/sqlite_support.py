"""SQLite connection settings shared by history and owner task storage."""
from __future__ import annotations

import threading
from pathlib import Path

_lock = threading.Lock()
_wal_ready: set[str] = set()


def configure_connection(db, path) -> None:
    """Apply bounded lock waits and WAL defaults to a SQLite connection.

    WAL mode is persistent per database, so set it once per process and apply
    connection-local settings to every handle. The busy timeout is installed
    first so concurrent first opens wait briefly instead of failing at setup.
    """
    db.execute("PRAGMA busy_timeout=5000")
    key = str(Path(path).resolve())
    if key not in _wal_ready:
        with _lock:
            if key not in _wal_ready:
                db.execute("PRAGMA journal_mode=WAL")
                _wal_ready.add(key)
    # In WAL mode NORMAL can acknowledge transactions still in the OS cache.
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA fullfsync=ON")
