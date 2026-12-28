"""Offline bounds for long conversations, PCM backlog and loaded-model caches."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import json
import sys
from types import SimpleNamespace
import time

from providers.base import Msg
from providers.engine_pipeline import PipelineEngine, _AUDIO_EVENT_BYTES, _EVENT_QUEUE_SIZE


def test_long_conversations_release_the_expired_history_window():
    class Reply:
        caps = {}
        async def chat(self, messages, tools=None):
            yield {"text": "Observed. " + "r" * 1000}
    async def exercise():
        engine = PipelineEngine(Reply(), history_chars=4500)
        engine._print_timing = lambda: None
        try:
            for index in range(250):
                await engine.send_client_content(turns={"parts": [{"text": f"request {index} " + "u" * 1000}]})
                await engine._gen
                await asyncio.sleep(0)
                while not engine._queue.empty():
                    engine._queue.get_nowait()
            assert len(engine._history) < 8
            assert sum(engine._history_cost(entry) for entry in engine._history) <= 4500
            assert "request 249" in str(engine._history)
            assert "request 0 " not in str(engine._history)
        finally:
            await engine.close()
    asyncio.run(exercise())


def test_audio_backpressure_bounds_packets_and_preserves_every_sample():
    async def exercise():
        engine = PipelineEngine(object())
        pcm = bytes(range(256)) * 1000
        producer = asyncio.create_task(engine._emit(Msg.audio(pcm)))
        try:
            await asyncio.sleep(0)
            assert not producer.done()
            assert engine._queue.qsize() == _EVENT_QUEUE_SIZE
            assert sum(len(message.data or b"") for message in engine._queue._queue) <= _EVENT_QUEUE_SIZE * _AUDIO_EVENT_BYTES
            delivered = bytearray()
            while not producer.done() or not engine._queue.empty():
                event = await asyncio.wait_for(engine._queue.get(), 1)
                assert len(event.data) <= _AUDIO_EVENT_BYTES
                delivered.extend(event.data)
            await producer
            assert bytes(delivered) == pcm
        finally:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)
            await engine.close()
    asyncio.run(exercise())


def test_close_does_not_wait_for_abandoned_full_audio_queue():
    class Reply:
        caps = {}
        async def chat(self, messages, tools=None):
            yield {"text": "A long answer."}
    class Voice:
        async def speak(self, text, **kwargs):
            yield bytes(500_000)
    async def exercise():
        engine = PipelineEngine(Reply(), tts=Voice())
        engine._print_timing = lambda: None
        await engine.send_client_content(turns={"parts": [{"text": "Speak"}]})
        for _ in range(100):
            if engine._queue.full():
                break
            await asyncio.sleep(0)
        assert engine._queue.full()
        await asyncio.wait_for(engine.close(), 0.5)
        assert engine._gen.done()
        assert engine._queue.qsize() == 1
        assert engine._queue.get_nowait() is None
    asyncio.run(exercise())


def test_large_latest_image_reaches_model_then_retires_without_losing_question():
    image = "data:image/png;base64," + "A" * 1_000_000
    seen = []
    class Vision:
        caps = {"vision": True}
        async def chat(self, messages, tools=None):
            seen.append(any(isinstance(entry.get("content"), list)
                            and any(part.get("image_url", {}).get("url") == image
                                    for part in entry["content"] if isinstance(part, dict))
                            for entry in messages))
            yield {"text": "The image is received."}
    async def exercise():
        engine = PipelineEngine(Vision())
        engine._print_timing = lambda: None
        try:
            await engine.send_client_content(turns={"parts": [
                {"text": "What is in this screenshot?"},
                {"inline_data": {"mime_type": "image/png", "data": "A" * 1_000_000}},
            ]})
            await engine._gen
            await asyncio.sleep(0)
            assert seen == [True]
            assert "What is in this screenshot?" in str(engine._history)
            assert "The image is received." in str(engine._history)
            assert image not in str(engine._history)
            assert len(json.dumps(engine._history)) < 1000
        finally:
            await engine.close()
    asyncio.run(exercise())


def test_image_waiting_behind_active_reply_is_not_retired_early():
    engine = PipelineEngine(SimpleNamespace(caps={"vision": True}))
    image = [{"type": "text", "text": "Inspect this"},
             {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}}]
    engine._history = [{"role": "user", "content": image.copy()},
                       {"role": "assistant", "content": "First image answered."},
                       {"role": "user", "content": image.copy()}]
    engine._compact_history()
    assert isinstance(engine._history[0]["content"], str)
    assert isinstance(engine._history[-1]["content"], list)
    engine._awaiting = {"one": "inspect"}
    before = list(engine._history)
    engine._compact_history()
    assert engine._history == before


def test_provider_cache_bounds_models_reuses_hot_settings_and_is_collision_safe(monkeypatch):
    from providers import registry
    monkeypatch.setattr(registry, "_instances", OrderedDict())
    created = []
    def factory(config):
        obj = SimpleNamespace(caps={}, model=config["model"])
        created.append(obj)
        return obj
    monkeypatch.setattr(registry, "get_declaration", lambda _: {"factory": factory})
    first = registry.build("test", {"model": "0"})
    assert registry.build("test", {"model": "0", "log": lambda _: None}) is first
    for index in range(20):
        registry.build("test", {"model": str(index)})
    assert len(registry._instances) == registry._MAX_CONFIGS_PER_PROVIDER
    assert {item.model for item in registry._instances.values()} == {"18", "19"}
    assert first.model == "0", "eviction must not destroy an active engine's provider"
    assert registry._fingerprint("test", {"a": "b|c=d"}) != registry._fingerprint("test", {"a": "b", "c": "d"})
    assert registry._fingerprint("test", {"a": "private-key"}).find("private-key") == -1


def test_concurrent_provider_construction_loads_one_instance(monkeypatch):
    from providers import registry
    monkeypatch.setattr(registry, "_instances", OrderedDict())
    created = []
    def factory(config):
        time.sleep(0.02)
        obj = SimpleNamespace(caps={})
        created.append(obj)
        return obj
    monkeypatch.setattr(registry, "get_declaration", lambda _: {"factory": factory})
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: registry.build("test", {"model": "shared"}), range(8)))
    assert len(created) == 1
    assert all(value is results[0] for value in results)


def test_piper_model_cache_is_bounded_and_serializes_cold_loading(tmp_path, monkeypatch):
    from providers import tts_piper as piper
    monkeypatch.setattr(piper, "_voices", OrderedDict())
    monkeypatch.setattr(piper, "_VOICE_DIR", tmp_path)
    loaded = []
    def load(path):
        time.sleep(0.01)
        loaded.append(path.stem)
        return SimpleNamespace(name=path.stem)
    monkeypatch.setitem(sys.modules, "piper", SimpleNamespace(PiperVoice=SimpleNamespace(load=load)))
    for name in ("a", "b", "c"):
        (tmp_path / f"{name}.onnx").write_bytes(b"dummy model")
        (tmp_path / f"{name}.onnx.json").write_text("{}", encoding="utf-8")
    voice = piper.PiperTTS({"voice": "a"})
    with ThreadPoolExecutor(max_workers=6) as pool:
        values = list(pool.map(lambda _: voice._load("a"), range(6)))
    assert loaded == ["a"]
    assert all(item is values[0] for item in values)
    voice._load("b")
    voice._load("a")
    voice._load("c")
    assert list(piper._voices) == ["a", "c"]
    assert len(piper._voices) == piper._MAX_LOADED_VOICES


def test_hidden_motion_panels_stop_timers_and_resume_when_shown():
    import os
    import subprocess
    script = r'''
import json
from PyQt6.QtWidgets import QApplication, QWidget
from PyQt6.QtTest import QSignalSpy, QTest
from core.interface_motion import MotionPanel
class Panel(MotionPanel):
    def __init__(self, parent):
        self.calls = 0
        super().__init__(parent)
    def _advance(self):
        self.calls += 1
        super()._advance()
app = QApplication([])
window = QWidget()
panel = Panel(window)
window.resize(160,100)
panel.resize(100,70)
assert not panel._light_timer.isActive()
QTest.qWait(140)
assert panel.calls == 0
first_tick = QSignalSpy(panel._light_timer.timeout)
window.show()
assert first_tick or first_tick.wait(2000)
assert panel._light_timer.isActive() and panel.calls > 0
panel.hide()
app.processEvents()
before = panel.calls
QTest.qWait(140)
assert not panel._light_timer.isActive() and panel.calls == before
panel.show()
QTest.qWait(140)
assert panel._light_timer.isActive() and panel.calls > before
window.showMinimized()
app.processEvents()
before = panel.calls
QTest.qWait(140)
assert not panel._light_timer.isActive() and panel.calls == before
window.showNormal()
QTest.qWait(140)
assert panel._light_timer.isActive() and panel.calls > before
window.close()
print(json.dumps({'hidden_callbacks': 0, 'resumed': True}))
'''
    result = subprocess.run([sys.executable, "-c", script], capture_output=True,
                            text=True, timeout=10,
                            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1])["resumed"] is True


def test_oversized_tool_result_keeps_current_request_and_tool_pairs():
    engine = PipelineEngine(object(), history_chars=4000)
    engine._history = [
        {"role": "user", "content": "Read the log and explain the failure"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call-1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "name": "read", "tool_call_id": "call-1", "content": "START " + "line " * 6000 + " FINAL FAILURE"},
    ]
    messages = engine._messages()
    assert [entry["role"] for entry in messages] == ["user", "assistant", "tool"]
    assert messages[0]["content"] == "Read the log and explain the failure"
    assert messages[1]["tool_calls"][0]["id"] == messages[2]["tool_call_id"]
    assert "truncated" in messages[2]["content"]
    assert messages[2]["content"].startswith("START")
    assert messages[2]["content"].endswith("FINAL FAILURE")
    assert sum(engine._history_cost(entry) for entry in messages) <= 4000
    engine._compact_history()
    assert sum(engine._history_cost(entry) for entry in engine._history) <= 4000


def test_oversized_user_text_is_excerpted_instead_of_losing_turn():
    engine = PipelineEngine(object(), history_chars=1500)
    engine._history = [{"role": "user", "content": "QUESTION " + "large text " * 5000 + " END"}]
    messages = engine._messages()
    assert len(messages) == 1 and messages[0]["role"] == "user"
    assert messages[0]["content"].startswith("QUESTION")
    assert messages[0]["content"].endswith("END")
    assert "truncated" in messages[0]["content"]
    assert sum(engine._history_cost(entry) for entry in messages) <= 1500
