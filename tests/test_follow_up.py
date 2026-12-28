from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from core.follow_up import FollowUpWindow, bounded_follow_up_seconds
from memory import config_manager


@pytest.mark.parametrize(
    ("value", "seconds"),
    [(None, 12), (True, 12), (False, 12), ("bad", 12), (b"7", 12),
     (float("nan"), 12), (float("inf"), 12), (-4, 3), ("2", 3), ("9", 9),
     (12.9, 12), (31, 30), (10 ** 400, 30)],
)
def test_follow_up_duration_is_bounded(value, seconds):
    assert bounded_follow_up_seconds(value) == seconds


def test_follow_up_requires_completed_reply_and_current_mute_revision():
    window = FollowUpWindow(12)
    assert not window.active(10.0, 0)
    assert window.open_after_reply(10.0, window.revision, 0)
    assert not window.active(9.9, 0)
    assert window.active(10.0, 0)
    assert window.active(21.99, 0)
    assert not window.active(22.0, 0)
    assert not window.active(12.0, 1)
    assert not window.refresh(12.0, 1)


def test_new_activity_extends_window_until_it_expires():
    window = FollowUpWindow(12)
    assert window.open_after_reply(10.0, window.revision, 1)
    assert window.refresh(18.0, 1)
    assert window.refresh(17.0, 1)
    assert window.active(29.99, 1)
    assert not window.refresh(30.0, 1)
    assert not window.active(31.0, 1)


def test_invalidation_rejects_old_playback_completion_on_another_thread():
    window = FollowUpWindow(3)
    captured = Event()
    invalidated = Event()

    def playback_completion():
        reply_revision = window.revision
        captured.set()
        assert invalidated.wait(timeout=2)
        return window.open_after_reply(10.0, reply_revision, 0)

    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(playback_completion)
        assert captured.wait(timeout=2)
        window.invalidate()
        invalidated.set()
        assert pending.result(timeout=2) is False

    assert window.revision == 1
    assert not window.active(10.0, 0)
    assert window.open_after_reply(12.0, window.revision, 1)
    assert window.active(12.1, 1)
    window.invalidate()
    assert not window.refresh(12.2, 1)
    assert not window.active(12.2, 1)
def test_follow_up_settings_require_opt_in_and_bound_saved_duration(monkeypatch):
    settings = {}
    monkeypatch.setattr(config_manager, "load_api_keys", settings.copy)
    monkeypatch.setattr(config_manager, "_save_flag", settings.__setitem__)
    assert config_manager.get_follow_up_listening_seconds() == 0
    config_manager.save_follow_up_listening_seconds(120)
    assert settings["follow_up_listening_seconds"] == 30
    assert config_manager.get_follow_up_listening_seconds() == 0
    config_manager.save_follow_up_listening_enabled(True)
    assert config_manager.get_follow_up_listening_seconds() == 30

