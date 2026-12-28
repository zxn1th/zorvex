"""Exercise the reminder and daily schedule adapters with disposable storage."""
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from actions import daily_schedule, reminder
from core.local_time import INDIA
from core.proactive_schedule import collect_due_events
from memory import history


def _at(hour, minute):
    return datetime(2026, 11, 25, hour, minute, tzinfo=INDIA)


@pytest.fixture
def store(tmp_path, monkeypatch):
    db_path = tmp_path / "isolated.sqlite3"
    scripts = tmp_path / "reminders"
    scripts.mkdir()
    monkeypatch.setattr(history, "DB_PATH", db_path)
    monkeypatch.setattr(daily_schedule, "DB_PATH", db_path)
    monkeypatch.setattr(reminder, "_scripts_dir", lambda: scripts)
    monkeypatch.setattr(reminder, "now_india", lambda: _at(9, 0))
    monkeypatch.setattr(reminder, "_get_os", lambda: "mac")
    monkeypatch.setattr(reminder, "_schedule_mac", lambda *_: "fake.launchctl.job")
    return db_path


def _reminder(title, *, time="10:00", **context):
    return reminder.reminder({"date": "2026-11-25", "time": time, "message": title}, **context)


def test_only_trusted_new_mac_reminders_route_speech_through_app(store, monkeypatch):
    assert "event_speech" not in reminder.TOOL["parameters"]["properties"]
    assert "will be spoken aloud" in _reminder("Legacy voice")
    assert "may speak it" in _reminder("Gated voice", event_speech=True)
    assert "will be spoken aloud" in reminder.reminder({
        "date": "2026-11-25", "time": "10:00", "message": "Tool parameter", "event_speech": True,
    })
    monkeypatch.setattr(reminder, "_get_os", lambda: "linux")
    monkeypatch.setattr(reminder, "_schedule_linux", lambda *_: "fake.systemd.job")
    assert "will be spoken aloud" in _reminder("Built-in Linux voice", event_speech=True)

    with history.connect() as db:
        rows = db.execute("SELECT id,message,script,status FROM reminders").fetchall()
    assert {message: status for _, message, _, status in rows} == {
        "Legacy voice": "scheduled",
        "Gated voice": "scheduled_event",
        "Tool parameter": "scheduled",
        "Built-in Linux voice": "scheduled",
    }
    assert {row["status"] for row in json.loads(reminder.reminder({"action": "list"}))} == {"scheduled"}
    by_message = {message: (identifier, Path(script)) for identifier, message, script, _ in rows}
    _, visual_only = by_message["Gated voice"]
    assert "/usr/bin/say" not in visual_only.read_text()
    assert "osascript" in visual_only.read_text()
    assert "/usr/bin/say" in by_message["Legacy voice"][1].read_text()
    event = collect_due_events(_at(9, 59), _at(10, 0))
    assert len(event) == 1 and "Gated voice" in event[0][1]

    event_id, _ = by_message["Gated voice"]
    visual_only.unlink()
    rows = {row["id"]: row for row in json.loads(reminder.reminder({"action": "list"}))}
    assert rows[event_id]["status"] == "finished_or_removed"
    assert collect_due_events(_at(9, 59), _at(10, 0)) == event
    assert "Reminder cancelled" in reminder.reminder({"action": "cancel", "id": event_id})
    assert visual_only.with_suffix(".cancelled").exists()
    assert collect_due_events(_at(9, 59), _at(10, 0)) == []


def _plan(activity, start, end):
    return json.loads(daily_schedule.daily_schedule({
        "action": "add", "date": "2026-11-25", "start_time": start,
        "end_time": end, "activity": activity,
    }))["id"]


def test_planned_items_and_reminders_are_read_only_bounded_and_sorted_by_instant(store):
    due_id = _plan("Review the brief", "10:00", "10:30")
    completed = _plan("Old completed item", "10:01", "10:15")
    cancelled = _plan("Canceled item", "10:02", "10:15")
    _plan("Boundary item", "09:45", "10:15")
    _plan("Future item", "10:04", "10:15")
    daily_schedule.daily_schedule({"action": "complete", "id": completed})
    daily_schedule.daily_schedule({"action": "cancel", "id": cancelled})
    reminder.reminder({"action": "list"})
    with history.connect() as db:
        db.executemany("INSERT INTO reminders VALUES (?,?,?,?,?)", [
            ("older", "2026-11-25T09:45:00+05:30", "Start boundary", "", "scheduled_event"),
            ("offset", "2026-11-25T04:20:00+00:00", "A reminder with another offset", "", "scheduled_event"),
            ("new", "2026-11-25T10:03:00+05:30", "  " + "x" * 300 + "  ", "", "scheduled_event"),
            ("bad", "invalid time", "Broken timestamp", "", "scheduled_event"),
        ])
    before = store.read_bytes()
    collected = collect_due_events(_at(9, 45), _at(10, 3))
    assert [key for key, _ in collected] == [
        "reminder:offset:2026-11-25T09:50:00+05:30",
        f"daily_schedule:{due_id}:2026-11-25T10:00:00+05:30",
        "reminder:new:2026-11-25T10:03:00+05:30",
    ]
    assert "09:50 IST" in collected[0][1]
    assert "Review the brief" in collected[1][1] and "as planned" in collected[1][1]
    assert collected[2][1].endswith("x" * 180)
    assert store.read_bytes() == before
    assert collect_due_events(_at(10, 3), _at(10, 3)) == []


def test_missing_store_or_tables_do_not_create_storage(store):
    assert collect_due_events(_at(9, 45), _at(10, 3)) == []
    assert not store.exists()
    with sqlite3.connect(store) as db:
        db.execute("CREATE TABLE unrelated (value TEXT)")
    assert collect_due_events(_at(9, 45), _at(10, 3)) == []
    with sqlite3.connect(store) as db:
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == [("unrelated",)]
