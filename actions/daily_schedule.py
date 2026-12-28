"""Encrypted, timestamped daily schedule entries supplied by the owner."""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, time, timedelta

from core.local_time import INDIA, now_india
from memory.history import DB_PATH, connect
from memory.vault import seal, unseal


def _date(value: str, default: date) -> date:
    text = str(value or "").strip().casefold()
    if text in ("", "today"):
        return default
    if text == "tomorrow":
        return default + timedelta(days=1)
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("Date must be YYYY-MM-DD, today, or tomorrow") from exc


def _time(value: str, *, allow_end_of_day: bool = False) -> time:
    text = str(value or "").strip()
    if allow_end_of_day and text == "24:00":
        return time(0, 0)
    try:
        return datetime.strptime(text, "%H:%M").time()
    except ValueError as exc:
        raise ValueError("Time must use 24-hour HH:MM format") from exc


def _ensure_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS daily_schedule_v1 ("
        "id TEXT PRIMARY KEY, service_date TEXT NOT NULL, start_time TEXT NOT NULL, "
        "end_date TEXT NOT NULL, end_time TEXT NOT NULL, activity TEXT NOT NULL, "
        "status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )


def _decode(row):
    return {
        "id": row[0], "date": row[1], "start_time": row[2],
        "end_date": row[3], "end_time": row[4],
        "activity": unseal(row[5], DB_PATH.parent), "status": row[6],
        "created_at": row[7], "updated_at": row[8],
    }


def _validate_interval(day: date, start: time, end_day: date, end: time) -> None:
    start_dt = datetime.combine(day, start, tzinfo=INDIA)
    end_dt = datetime.combine(end_day, end, tzinfo=INDIA)
    if end_dt <= start_dt:
        raise ValueError("The end time must be after the start time")
    if end_dt - start_dt > timedelta(hours=24):
        raise ValueError("A schedule block cannot be longer than 24 hours")


def daily_schedule(parameters, **kwargs):
    action = str(parameters.get("action", "list")).strip().lower()
    today = now_india().date()
    identifier = str(parameters.get("id", "")).strip()

    with connect() as db:
        _ensure_table(db)
        if action == "list":
            date_filter = str(parameters.get("date", "")).strip().casefold()
            if date_filter == "all":
                rows = db.execute(
                    "SELECT id,service_date,start_time,end_date,end_time,activity,status,created_at,updated_at "
                    "FROM daily_schedule_v1 ORDER BY service_date,start_time"
                ).fetchall()
            else:
                day = _date(date_filter, today)
                rows = db.execute(
                    "SELECT id,service_date,start_time,end_date,end_time,activity,status,created_at,updated_at "
                    "FROM daily_schedule_v1 WHERE service_date=? OR end_date=? "
                    "ORDER BY service_date,start_time", (day.isoformat(), day.isoformat())
                ).fetchall()
            return json.dumps([_decode(row) for row in rows], ensure_ascii=False)

        if action == "add":
            activity = str(parameters.get("activity", "")).strip()
            if not activity or len(activity) > 320:
                raise ValueError("Provide a schedule item of 1–320 characters")
            day = _date(parameters.get("date", ""), today)
            end_day = _date(parameters.get("end_date", ""), day)
            start = _time(parameters.get("start_time", ""))
            end = _time(parameters.get("end_time", ""), allow_end_of_day=True)
            if str(parameters.get("end_time", "")).strip() == "24:00" and end_day == day:
                end_day = day + timedelta(days=1)
            _validate_interval(day, start, end_day, end)
            identifier = uuid.uuid4().hex[:12]
            now = now_india().isoformat(timespec="seconds")
            db.execute(
                "INSERT INTO daily_schedule_v1 VALUES(?,?,?,?,?,?,?,?,?)",
                (identifier, day.isoformat(), start.strftime("%H:%M"),
                 end_day.isoformat(), str(parameters.get("end_time")).strip(),
                 seal(activity, DB_PATH.parent), "planned", now, now),
            )
            return json.dumps({"id": identifier, "date": day.isoformat(),
                               "start_time": start.strftime("%H:%M"),
                               "end_date": end_day.isoformat(),
                               "end_time": str(parameters.get("end_time")).strip(),
                               "activity": activity, "status": "planned"},
                              ensure_ascii=False)

        if not identifier or len(identifier) > 32:
            raise ValueError("Provide the schedule item ID")
        row = db.execute(
            "SELECT id,service_date,start_time,end_date,end_time,activity,status,created_at,updated_at "
            "FROM daily_schedule_v1 WHERE id=?", (identifier,)
        ).fetchone()
        if row is None:
            raise ValueError("Schedule item not found")
        current = _decode(row)

        if action in ("cancel", "complete"):
            status = "cancelled" if action == "cancel" else "completed"
            now = now_india().isoformat(timespec="seconds")
            db.execute("UPDATE daily_schedule_v1 SET status=?,updated_at=? WHERE id=?",
                       (status, now, identifier))
            current.update({"status": status, "updated_at": now})
            return json.dumps(current, ensure_ascii=False)

        if action != "update":
            raise ValueError("Use list, add, update, cancel, or complete")
        original_day = date.fromisoformat(current["date"])
        day = _date(parameters.get("date", current["date"]), original_day)
        if parameters.get("end_date"):
            end_day = _date(parameters["end_date"], day)
        else:
            end_day = day + (date.fromisoformat(current["end_date"]) - original_day)
        start = _time(parameters.get("start_time", current["start_time"]))
        end_text = str(parameters.get("end_time", current["end_time"])).strip()
        end = _time(end_text, allow_end_of_day=True)
        if end_text == "24:00" and end_day == day:
            end_day = day + timedelta(days=1)
        _validate_interval(day, start, end_day, end)
        activity = str(parameters.get("activity", current["activity"])).strip()
        if not activity or len(activity) > 320:
            raise ValueError("Provide a schedule item of 1–320 characters")
        now = now_india().isoformat(timespec="seconds")
        db.execute(
            "UPDATE daily_schedule_v1 SET service_date=?,start_time=?,end_date=?,end_time=?,activity=?,updated_at=? WHERE id=?",
            (day.isoformat(), start.strftime("%H:%M"), end_day.isoformat(),
             end_text, seal(activity, DB_PATH.parent), now, identifier),
        )
        current.update({"date": day.isoformat(), "start_time": start.strftime("%H:%M"),
                        "end_date": end_day.isoformat(), "end_time": end_text,
                        "activity": activity, "updated_at": now})
        return json.dumps(current, ensure_ascii=False)


TOOL = {
    "name": "daily_schedule",
    "tier": "core",
    "brief": "Save and manage the user's dated 24-hour schedule in local time.",
    "description": (
        "Save or retrieve the user's explicitly provided daily timetable with "
        "dates and 24-hour local times. Store each supplied time block separately "
        "and preserve its wording. Use list, add, update, cancel, or complete. "
        "This is a planned schedule, not passive activity tracking; use life_log "
        "for activities the user says actually happened."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["list", "add", "update", "cancel", "complete"]},
            "id": {"type": "STRING", "description": "Schedule item ID for update/cancel/complete."},
            "date": {"type": "STRING", "description": "YYYY-MM-DD, today, tomorrow, or all for list."},
            "end_date": {"type": "STRING", "description": "Optional YYYY-MM-DD for an overnight block."},
            "start_time": {"type": "STRING", "description": "24-hour HH:MM local time."},
            "end_time": {"type": "STRING", "description": "24-hour HH:MM local time; 24:00 is allowed for an end."},
            "activity": {"type": "STRING", "description": "The user's schedule item."},
        },
        "required": ["action"],
    },
    "handler": daily_schedule,
}
