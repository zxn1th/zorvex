"""Time and revision checks for the optional desktop follow-up window."""
from __future__ import annotations

import math
from threading import Lock


_DEFAULT_SECONDS = 12
_MIN_SECONDS = 3
_MAX_SECONDS = 30


def bounded_follow_up_seconds(value) -> int:
    """Read a configured duration, using the default for invalid values."""
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return _DEFAULT_SECONDS
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return _DEFAULT_SECONDS
    if isinstance(value, float) and not math.isfinite(value):
        return _DEFAULT_SECONDS
    return int(min(_MAX_SECONDS, max(_MIN_SECONDS, value)))


class FollowUpWindow:
    """Track a window opened by a completed reply in the current session state."""

    def __init__(self, seconds):
        self._seconds = bounded_follow_up_seconds(seconds)
        self._lock = Lock()
        self._revision = 0
        self._mute_revision: int | None = None
        self._opened_at = 0.0
        self._expires_at = 0.0

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def invalidate(self) -> None:
        """Close the current window and reject completion from earlier replies."""
        with self._lock:
            self._revision += 1
            self._mute_revision = None
            self._opened_at = self._expires_at = 0.0

    def open_after_reply(self, now: float, reply_revision: int, mute_revision: int) -> bool:
        with self._lock:
            if reply_revision != self._revision:
                return False
            self._mute_revision = mute_revision
            self._opened_at = now
            self._expires_at = now + self._seconds
            return True

    def _is_active(self, now: float, mute_revision: int) -> bool:
        return self._mute_revision == mute_revision and self._opened_at <= now < self._expires_at

    def active(self, now: float, mute_revision: int) -> bool:
        with self._lock:
            return self._is_active(now, mute_revision)

    def refresh(self, now: float, mute_revision: int) -> bool:
        """Extend an active window after microphone activity."""
        with self._lock:
            if not self._is_active(now, mute_revision):
                return False
            self._expires_at = max(self._expires_at, now + self._seconds)
            return True
