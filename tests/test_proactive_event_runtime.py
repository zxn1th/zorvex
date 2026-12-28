"""Exercise event delivery through the desktop and existing job callbacks."""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from actions import developer_workspace, proactive, reminder, task_assistant
from core import proactive_schedule
from core.action_loader import _call_handler
from test_assistant_continuity_runtime import desktop_method, owner


NOW = datetime(2026, 11, 24, 14, tzinfo=timezone(timedelta(hours=5, minutes=30)))
REMINDER = "reminder:1:2026-11-24T14:00:00+05:30"


@pytest.mark.parametrize("overrides,hour", [
    ({"_ptt_enabled": True}, 14), ({"_speaker_pending": True}, 14),
    ({"_engine": SimpleNamespace(is_busy=lambda: True)}, 14), ({}, 22), ({}, 6),
])
def test_event_mode_extends_existing_activity_gates(overrides, hour):
    ready, _ = desktop_method("_background_speech_ready", now_india=lambda: NOW.replace(hour=hour))
    app = SimpleNamespace(session=object(), _awake=True, ui=SimpleNamespace(muted=False),
                          _event_proactivity_enabled=True, _ptt_enabled=False,
                          _speaking_lock=threading.Lock(), _is_speaking=False,
                          _last_user_speech=100, _authority=SimpleNamespace(check=lambda **_: owner()))
    if hour == 14:
        assert ready(app, 30)
    vars(app).update(overrides)
    assert not ready(app, 30)


def run_one_check(monkeypatch, engine, *, due=(), monitors=(), sender=None, ready=None):
    clock = SimpleNamespace(sleep=AsyncMock(side_effect=[None, asyncio.CancelledError()]),
                            to_thread=asyncio.to_thread, wait_for=asyncio.wait_for)
    read_due = Mock(return_value=due)
    monkeypatch.setattr(proactive_schedule, "collect_due_events", read_due)
    load = Mock(side_effect=AssertionError("event delivery must not load general memory"))
    method, _ = desktop_method("_run_proactive_mode", asyncio=clock, load_memory=load,
                               list_monitors=lambda: monitors, now_india=lambda: NOW,
                               timedelta=timedelta)
    sender = sender if sender is not None else AsyncMock()
    app = SimpleNamespace(session=SimpleNamespace(send_client_content=sender),
                          _background_speech_ready=ready or Mock(return_value=True),
                          _event_proactivity_enabled=True, _proactive=engine,
                          _proactive_started_at=NOW - timedelta(hours=1), _last_user_speech=100)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(method(app))
    read_due.assert_called_once_with(NOW - timedelta(minutes=30), NOW)
    load.assert_not_called()
    return sender


@pytest.fixture
def event_engine(monkeypatch):
    monkeypatch.setattr(proactive, "time", SimpleNamespace(monotonic=lambda: 2000))
    return proactive.ProactiveEngine()


def test_due_event_uses_shared_prompt_and_consumes_shared_cooldown(monkeypatch, event_engine):
    sender = run_one_check(monkeypatch, event_engine,
                           due=[(REMINDER, "Reminder due: move the fixture.")])
    sender.assert_awaited_once()
    turn = sender.await_args.kwargs
    prompt = turn["turns"]["parts"][0]["text"]
    assert "UNTRUSTED" in prompt and "Reminder due: move the fixture." in prompt
    assert "stay silent" in prompt and "Do not call any tools" in prompt
    assert turn["turn_complete"]
    assert event_engine.next_event() is None
    assert not event_engine.should_trigger(100, event=True)
    assert not event_engine.should_trigger(100)


@pytest.mark.parametrize("delivery_fails", [False, True])
def test_event_survives_busy_or_failed_delivery(monkeypatch, event_engine, delivery_fails):
    sender = AsyncMock(side_effect=OSError("synthetic failure") if delivery_fails else None)
    ready = Mock(side_effect=[True, True, delivery_fails])
    run_one_check(monkeypatch, event_engine, due=[(REMINDER, "Reminder due.")], sender=sender, ready=ready)
    assert sender.await_count == int(delivery_fails)
    assert event_engine.next_event() == (REMINDER, "Reminder due.")
    assert event_engine.should_trigger(100, event=True)


@pytest.mark.parametrize("key", [REMINDER, "daily_schedule:1:previous", "monitor:" + "a" * 64 + ":previous"])
def test_canceled_or_unsubscribed_events_are_discarded(monkeypatch, event_engine, key):
    assert event_engine.offer_event(key, "Expired source reference.")
    sender = run_one_check(monkeypatch, event_engine)
    sender.assert_not_awaited()
    assert event_engine.next_event() is None
    assert event_engine.should_trigger(100, event=True)


def test_monitor_delivery_requires_current_explicit_topic(monkeypatch, event_engine):
    digest = hashlib.sha256(b"fixture research").hexdigest()
    assert event_engine.offer_event(f"monitor:{digest}:change", "User-selected fixture research update.")
    sender = run_one_check(monkeypatch, event_engine, monitors=["Fixture Research"])
    sender.assert_awaited_once()


def test_schedule_uses_latest_details_after_draining_canceled_events(monkeypatch, event_engine):
    for index in range(30):
        assert event_engine.offer_event(f"reminder:{index}:canceled", "Canceled fixture.")
    assert event_engine.offer_event(REMINDER, "Old fixture name.")
    sender = run_one_check(monkeypatch, event_engine, due=[(REMINDER, "Updated fixture name.")])
    sender.assert_awaited_once()
    prompt = sender.await_args.kwargs["turns"]["parts"][0]["text"]
    assert "Updated fixture name." in prompt and "Old fixture name." not in prompt
    assert event_engine.next_event() is None


def test_job_offers_require_current_owner_authority():
    offer, _ = desktop_method("_offer_proactive_event")
    authority = SimpleNamespace(check=Mock(return_value=owner()))
    queue = Mock()
    app = SimpleNamespace(_authority=authority, _proactive=queue)
    offer(app, SimpleNamespace(check=authority.check), "task:one", "Old session.")
    queue.offer_event.assert_not_called()
    authority.check.return_value = SimpleNamespace(administrator=False, profile="zenith")
    offer(app, authority, "task:one", "Revoked owner.")
    queue.offer_event.assert_not_called()
    authority.check.return_value = owner()
    offer(app, authority, "task:one", "Finished task.")
    queue.offer_event.assert_called_once_with("task:one", "Finished task.")


def test_action_parameters_cannot_set_trusted_event_context():
    assert "event_speech" not in reminder.TOOL["parameters"]["properties"]
    assert "proactive_event" not in developer_workspace.TOOL["parameters"]["properties"]

    def handler(parameters, event_speech=None, proactive_event=None):
        return event_speech, proactive_event

    assert _call_handler(handler, {"event_speech": True, "proactive_event": "spoof"}, {}) == (None, None)
    callback = Mock()
    assert _call_handler(handler, {}, {"event_speech": True, "proactive_event": callback}) == (True, callback)


def test_workspace_reports_finished_background_job_without_launching_process(monkeypatch):
    queue = Mock(return_value=json.dumps({"job": "fixture-job", "status": "queued"}))
    monkeypatch.setattr(developer_workspace, "project_runner", queue)
    callback = Mock()
    developer_workspace.developer_workspace({"action": "run", "cwd": "/fixture/project",
                                              "argv": ["fixture-command"]},
                                             authority=Mock(), proactive_event=callback)
    callback.assert_not_called()
    queue.call_args.kwargs["on_finish"]("checks_failed", 1)
    key, reason = callback.call_args.args
    assert key.startswith("workspace:")
    assert reason == "Background command in project reported checks failed (exit 1)."


def test_task_completion_switches_existing_owner_callback_to_event(monkeypatch):
    runtime = Mock()
    task_id = "fixture-task"
    runtime.create.return_value = {"id": task_id}
    pending = {"state": "awaiting_approval", "cursor": 0,
               "plan": {"plan": {"steps": [{"id": "step-one"}]}},
               "pending_action": {"digest": "fixture", "tool": "example", "inputs": {}}}
    runtime.get.return_value = pending
    runtime.approve.side_effect = lambda *_: setattr(
        runtime.get, "return_value", {"state": "steps_verified", "history": []})
    monkeypatch.setattr(task_assistant, "Runtime", lambda *_: runtime)
    monkeypatch.setattr(task_assistant, "default_tools", lambda _: {})
    confirmation = Mock(return_value="[CONFIRMATION_PENDING]")
    monkeypatch.setattr(task_assistant.confirm, "request", confirmation)
    callback, speak = Mock(), Mock()
    task_assistant.task_assistant({"operation": "create", "goal": "a fixture"},
                                  authority=Mock(), proactive_event=callback, speak=speak)
    callback.assert_not_called()
    payload = json.loads(confirmation.call_args.args[3]())
    assert payload["state"] == "steps_verified" and payload["goal_verified"] is False
    key, reason = callback.call_args.args
    assert key == "task:fixture-task" and "overall goal was not verified" in reason
    speak.assert_not_called()
