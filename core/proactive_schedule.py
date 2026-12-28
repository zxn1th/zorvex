"""Find due reminders and planned schedule blocks for the owner check-in."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime

from core.local_time import INDIA


_EVENT_LIMIT = 32
_REASON_TEXT_LIMIT = 180


def _local(stamp: datetime) -> datetime:
    return stamp.replace(tzinfo=INDIA) if stamp.tzinfo is None else stamp.astimezone(INDIA)


def _excerpt(text: str) -> str:
    return " ".join(text.split())[:_REASON_TEXT_LIMIT].strip() if isinstance(text, str) else ""


def _reminders(db, since: datetime, now: datetime):
    rows = db.execute(
        "SELECT id,due,message FROM reminders WHERE status='scheduled_event' "
        "AND julianday(due) >= julianday(?) AND julianday(due) <= julianday(?) "
        "ORDER BY julianday(due),id LIMIT ?",
        (since.isoformat(), now.isoformat(), _EVENT_LIMIT),
    )
    for identifier, due, message in rows:
        try:
            due_at = datetime.fromisoformat(due)
        except (TypeError, ValueError):
            continue
        if due_at.tzinfo is None:
            continue
        due_at = _local(due_at)
        if since < due_at <= now and (text := _excerpt(message)):
            key = f"reminder:{identifier}:{due_at.isoformat(timespec='seconds')}"
            yield due_at, key, f"Reminder due at {due_at:%H:%M} IST. Reminder text is {text}"


def _planned_blocks(db, directory, since: datetime, now: datetime):
    from cryptography.fernet import InvalidToken
    from memory.vault import unseal

    rows = db.execute(
        "SELECT id,service_date,start_time,activity FROM daily_schedule_v1 "
        "WHERE status='planned' AND (service_date,start_time) >= (?,?) "
        "AND (service_date,start_time) <= (?,?) ORDER BY service_date,start_time,id LIMIT ?",
        (since.date().isoformat(), since.strftime("%H:%M"),
         now.date().isoformat(), now.strftime("%H:%M"), _EVENT_LIMIT),
    )
    for identifier, day, start, activity in rows:
        try:
            due_at = _local(datetime.fromisoformat(f"{day}T{start}"))
            if not since < due_at <= now:
                continue
            text = _excerpt(unseal(activity, directory))
        except (AttributeError, InvalidToken, OSError, RuntimeError, TypeError, ValueError):
            continue
        if text:
            key = f"daily_schedule:{identifier}:{due_at.isoformat(timespec='seconds')}"
            yield due_at, key, f"Schedule lists {text} at {due_at:%H:%M} IST as planned."


def collect_due_events(since: datetime, now: datetime) -> list[tuple[str, str]]:
    """Return event keys and reasons for the interval (since, now]."""
    from memory import history

    since, now = _local(since), _local(now)
    if since >= now:
        return []
    path = history.DB_PATH.resolve()
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.25)) as db:
            tables = {name for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name IN ('reminders','daily_schedule_v1')"
            )}
            events = []
            if "reminders" in tables:
                events.extend(_reminders(db, since, now))
            if "daily_schedule_v1" in tables:
                events.extend(_planned_blocks(db, path.parent, since, now))
    except sqlite3.Error:
        return []
    return [(key, reason) for _, key, reason in sorted(events)[:_EVENT_LIMIT]]
