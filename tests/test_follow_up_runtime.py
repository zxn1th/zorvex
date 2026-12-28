"""Exercise the desktop follow-up window without starting the assistant."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from core.follow_up import FollowUpWindow
from providers.base import Msg, ServerContent, Transcription


def _desktop_method(name, **bindings):
    path = Path(__file__).resolve().parents[1] / "main.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    desktop = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == "ZorvexLive")
    method = next(node for node in desktop.body
                  if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and node.name == name)
    namespace = {"asyncio": asyncio, **bindings}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


@pytest.mark.parametrize(("now", "muted", "ptt", "mute_revision", "should_sleep"), [
    (125, False, False, 0, False),
    (131, False, False, 0, True),
    (125, True, False, 0, True),
    (125, False, True, 0, True),
    (125, False, False, 2, True),
])
def test_sleep_watch_only_defers_timeout_for_a_valid_follow_up(
        now, muted, ptt, mute_revision, should_sleep):
    class EndWatch(Exception):
        pass

    tick = AsyncMock(side_effect=[None, EndWatch()])
    watch = _desktop_method("_run_sleep_watch", asyncio=SimpleNamespace(sleep=tick),
                            time=SimpleNamespace(monotonic=lambda: now))
    window = FollowUpWindow(12)
    assert window.open_after_reply(119, window.revision, mute_revision=0)
    app = SimpleNamespace(
        _wake_enabled=True, _awake=True, _live_screen=None,
        _speaking_lock=threading.Lock(), _is_speaking=False, _ptt_enabled=ptt,
        _last_user_speech=0, _wake_sleep_timeout=120, _follow_up=window,
        ui=SimpleNamespace(muted=muted, capture_mute_revision=mute_revision), sleep=Mock(),
    )
    with pytest.raises(EndWatch):
        asyncio.run(watch(app))
    if should_sleep:
        app.sleep.assert_called_once_with(reason="no speech for 2 minutes")
    else:
        app.sleep.assert_not_called()


def test_exact_voice_sleep_waits_for_completed_transcript_then_invalidates_the_window():
    receive = _desktop_method("_receive_audio", _clean_transcript=lambda text: text,
                              time=SimpleNamespace(monotonic=lambda: 100))
    local_command = _desktop_method("_apply_local_voice_command")
    sleep = _desktop_method("sleep", wake_active_phrase=lambda: "Hey Jarvis")

    async def scenario():
        delivered = asyncio.Event()
        window = FollowUpWindow(12)
        assert window.open_after_reply(100, window.revision, mute_revision=0)
        sequence = Mock()

        class Session:
            async def receive(self):
                yield Msg(server_content=ServerContent(
                    input_transcription=Transcription("Please, go to sleep!")))
                sequence.interrupt.assert_not_called()
                assert window.active(100, 0)
                yield Msg(server_content=ServerContent(
                    input_transcription=Transcription("", finished=True)))
                delivered.set()
                await asyncio.Event().wait()

        app = SimpleNamespace(
            _awake=True, _wake_enabled=True, _follow_up=window,
            ui=SimpleNamespace(set_state=sequence.set_state, write_log=Mock()),
            session=Session(), _interrupted=False, _clear_stall=Mock(),
            _record_persona_turn=Mock(), _update_live_persona_context=AsyncMock(),
            _authority=SimpleNamespace(check=Mock()), set_speaking=sequence.set_speaking,
            interrupt=sequence.interrupt,
        )
        app.sleep = lambda **kwargs: sleep(app, **kwargs)
        app._apply_local_voice_command = lambda text: local_command(app, text)
        task = asyncio.create_task(receive(app))
        try:
            await asyncio.wait_for(delivered.wait(), 1)
            app._authority.check.assert_called_once_with(write=True, admin=True)
            assert [call[0] for call in sequence.mock_calls] == [
                "interrupt", "set_speaking", "set_state",
            ]
            app.ui.set_state.assert_called_once_with("SLEEPING")
            assert not app._awake
            assert not window.active(100, 0)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize(("text", "enabled", "wake_enabled"), [
    ("I should go to sleep.", True, True),
    ("Go to sleep after this.", True, True),
    ("Go to sleep.", False, True),
    ("Go to sleep.", True, False),
])
def test_other_text_or_disabled_scope_does_not_intercept_voice_sleep(text, enabled, wake_enabled):
    method = _desktop_method("_apply_local_voice_command")
    check = Mock()
    app = SimpleNamespace(_follow_up=FollowUpWindow(12) if enabled else None,
                          _wake_enabled=wake_enabled, _authority=SimpleNamespace(check=check),
                          interrupt=Mock(), sleep=Mock())
    assert asyncio.run(method(app, text)) is False
    check.assert_not_called()
    app.interrupt.assert_not_called()
    app.sleep.assert_not_called()


def test_voice_sleep_requires_existing_owner_authority():
    method = _desktop_method("_apply_local_voice_command")
    check = Mock(side_effect=PermissionError("revoked"))
    app = SimpleNamespace(_follow_up=FollowUpWindow(12), _wake_enabled=True,
                          _authority=SimpleNamespace(check=check),
                          ui=SimpleNamespace(write_log=Mock()), interrupt=Mock(), sleep=Mock())
    assert asyncio.run(method(app, "go to sleep")) is True
    check.assert_called_once_with(write=True, admin=True)
    app.interrupt.assert_not_called()
    app.sleep.assert_not_called()


@pytest.mark.parametrize(("finished", "audible", "muted_between", "opens"), [
    (True, True, False, True),
    (False, True, False, False),
    (True, False, False, False),
    (True, True, True, False),
    ("tool pause", True, False, False),
])
def test_playback_requires_an_audible_completed_reply_after_the_last_mute(
        finished, audible, muted_between, opens):
    async def scenario():
        window = FollowUpWindow(12)
        clock = SimpleNamespace(now=100.0)
        ui = SimpleNamespace(muted=False, capture_mute_revision=0)
        pcm = (b"\x10\x00" if audible else b"\x00\x00") * 480
        observed = []
        drain = _desktop_method(
            "_drain_audio_stream",
            time=SimpleNamespace(monotonic=lambda: clock.now, time=lambda: 1000 + clock.now),
            np=np, RECEIVE_SAMPLE_RATE=24000, _pcm_level=lambda samples: float(samples.any()),
        )

        class Queue(asyncio.Queue):
            async def get(self):
                raise TimeoutError

        class Speaker:
            rate = 24000
            boundary_drained = True
            hardware_underruns = rebuffering = rebuffers = 0

            def append(self, *_):
                return True

            def finish(self, generation):
                observed.append(generation)

            def poll(self):
                assert not window.active(clock.now, ui.capture_mute_revision)
                if clock.now == 100.0:
                    clock.now = 100.05
                    return [(0, pcm, 100.04)], 0, 100.10
                if muted_between:
                    # Mute was toggled off again before the current DAC tail ended.
                    ui.capture_mute_revision += 2
                clock.now = 100.20
                return [], 0, 100.10

        queue = Queue()
        if finished:
            queue.put_nowait((0, b"" if finished == "tool pause" else None))
        app = SimpleNamespace(
            _wake_enabled=True, _awake=True, _ptt_enabled=False, _interrupted=False,
            _follow_up=window, ui=ui, audio_in_queue=queue,
            _playback_generation=SimpleNamespace(value=0),
            _echo=SimpleNamespace(note_output=Mock()), set_speaking=Mock(),
        )
        await asyncio.wait_for(drain(app, SimpleNamespace(active=True), Speaker(), (0, pcm)), 1)
        assert observed == ([0] if finished else [])
        assert window.active(clock.now, ui.capture_mute_revision) is opens

    asyncio.run(scenario())
