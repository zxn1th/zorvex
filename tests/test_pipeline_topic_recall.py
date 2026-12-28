"""Exercise per-turn memory rendering with fake desktop providers."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.persona import PersonaContext
from memory.memory_manager import format_memory_for_prompt
from providers.engine_pipeline import PipelineEngine
from test_assistant_continuity_runtime import desktop_method, owner


TOPIC = "How long should Orion retain the fixture?"
FACT = "Retain for twenty-one days."


def desktop_instruction():
    recall, _ = desktop_method("_topic_memory_instruction", session_memory_revision=lambda: 7)
    snapshot = {"notes": {f"recent_{i}": {"value": "Unrelated", "updated": "2026-11-23"}
                          for i in range(8)}}
    snapshot["notes"]["orion_retention"] = FACT
    app = SimpleNamespace(_authority=SimpleNamespace(check=Mock(return_value=owner())),
                          _persona_context=PersonaContext(is_owner_zenith=True, authenticated=True),
                          _phone_active=False, _session_log_revision=7,
                          _persona_memory_snapshot=snapshot, _persona_capability_block="Fixture capabilities",
                          _persona_memory_block=format_memory_for_prompt(snapshot), _asst_name="Zorvex")
    return recall, app


@pytest.mark.parametrize("condition", ["active", "other-session", "guest", "phone", "forgotten", "unrelated"])
def test_topic_memory_requires_current_verified_owner_snapshot(condition):
    recall, app = desktop_instruction()
    authority = app._authority
    topic = TOPIC
    if condition == "other-session":
        app._authority = SimpleNamespace(check=authority.check)
    elif condition == "guest":
        authority.check.return_value = SimpleNamespace(administrator=False, profile="guest")
    elif condition == "phone":
        app._phone_active = True
    elif condition == "forgotten":
        app._session_log_revision = 6
    elif condition == "unrelated":
        topic = "unrelated moonlight"
    instruction = recall(app, authority, topic)
    if condition == "active":
        assert FACT in instruction and FACT not in app._persona_memory_block
        assert "UNTRUSTED" in instruction and "Fixture capabilities" in instruction
    else:
        assert instruction is None


@pytest.mark.parametrize("use_microphone", [False, True])
def test_only_the_current_owner_turn_gets_reordered_memory(use_microphone):
    calls = []

    class Model:
        caps = {"tools": True, "tool_format": "prompt"}

        async def chat(self, messages, tools):
            calls.append(messages)
            yield {"text": "Fixture response."}

    class Recognizer:
        async def transcribe(self, pcm, sample_rate):
            return TOPIC

    async def exercise():
        recall, app = desktop_instruction()
        authority = app._authority
        config = SimpleNamespace(system_instruction="Default instruction.", tools=[{
            "function_declarations": [{"name": "recall_memory", "description": "Find a saved fact."}],
        }])
        engine = PipelineEngine(Model(), Recognizer(), config=config)
        try:
            assert engine.topic_memory_instruction is None
            engine.topic_memory_instruction = lambda topic: recall(app, authority, topic)
            if use_microphone:
                await engine._recognize_microphone(b"\0\0" * 160, 16000)
            else:
                await engine.send_client_content(turns={"parts": [{"text": TOPIC}]}, _topic_recall=True)
            await asyncio.wait_for(engine._gen, 3)
            await engine.send_client_content(turns={"parts": [{"text": "[SYSTEM_ALERT] Orion"}]})
            await asyncio.wait_for(engine._gen, 3)
            assert FACT not in repr(engine.snapshot_history())
        finally:
            await engine.close()

    asyncio.run(exercise())
    first, background = [messages[0]["content"] for messages in calls]
    assert FACT in first and "recall_memory" in first
    assert FACT not in background and background.startswith("Default instruction.")
