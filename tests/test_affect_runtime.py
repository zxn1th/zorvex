"""Check that affect influences only local speech delivery for the owner."""
import ast
import asyncio
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import affect
from core.persona import PersonaContext, spoken_phrase_floor
from providers.engine_pipeline import PipelineEngine


_USER_TEXT = "Please check the report."
_FIRST_CLAUSE = "Start with the outline,"
_LAST_CLAUSE = "then check all of its dates."
_REPLY = f"{_FIRST_CLAUSE} {_LAST_CLAUSE}"
_PCM = b"\x00\x10" * 8_000


@pytest.mark.parametrize(("kind", "confidence", "owner", "authenticated", "expected"), [
    ("hurried", .80, True, True, 18),
    ("hurried", .35, True, True, 18),
    ("low-energy", .80, True, True, 44),
    ("raised", .80, True, True, 44),
    ("calm", .80, True, True, 28),
    ("hurried", .34, True, True, 28),
    ("hurried", .80, False, True, 28),
    ("raised", .80, True, False, 28),
])
def test_phrase_floor_requires_a_confident_verified_owner_hint(
        kind, confidence, owner, authenticated, expected):
    context = PersonaContext(is_owner_zenith=owner, authenticated=authenticated,
                             acoustic_hint=affect.AffectHint(kind, confidence))
    assert spoken_phrase_floor(context) == expected


def test_desktop_context_checks_the_current_bound_owner_session():
    path = Path(__file__).resolve().parents[1] / "main.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    desktop = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == "ZorvexLive")
    method = next(node for node in desktop.body
                  if isinstance(node, ast.FunctionDef) and node.name == "_local_acoustic_persona_context")
    scope = {"PersonaContext": PersonaContext}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), scope)
    get_context = scope[method.name]
    owner = PersonaContext(is_owner_zenith=True)
    check = Mock(return_value=SimpleNamespace(administrator=True, profile="zenith"))
    app = SimpleNamespace(
        _persona_context=owner, _awake=True, _phone_active=False,
        _authority=SimpleNamespace(check=check), ui=SimpleNamespace(muted=False),
    )
    assert get_context(app) is owner
    assert owner.acoustic_hint is None
    check.assert_called_once_with(admin=True)
    check.return_value = SimpleNamespace(administrator=False, profile="guest")
    assert get_context(app) is None
    check.side_effect = PermissionError("expired")
    assert get_context(app) is None
    check.reset_mock(side_effect=True)
    app.ui.muted = True
    assert get_context(app) is None
    app.ui.muted = False
    app._phone_active = True
    assert get_context(app) is None
    check.assert_not_called()


@pytest.mark.parametrize("scope", ["off", "unavailable", "guest", "locked", "owner"])
def test_only_owner_microphone_turns_use_affect_without_exposing_it(scope, monkeypatch):
    hint = affect.AffectHint("hurried", .80)
    estimator = Mock(return_value=hint)
    monkeypatch.setattr(affect, "estimate_affect", estimator)
    contexts = {
        "off": None, "unavailable": None,
        "guest": PersonaContext(is_owner_zenith=False),
        "locked": PersonaContext(is_owner_zenith=True, authenticated=False),
        "owner": PersonaContext(is_owner_zenith=True),
    }
    context = contexts[scope]

    async def scenario():
        submitted = []
        prompts = []
        spoken = []
        heard = []
        logs = []

        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                prompts.append(deepcopy(messages))
                yield {"text": _FIRST_CLAUSE + " "}
                yield {"text": _LAST_CLAUSE}

        class Recognizer:
            async def transcribe(self, pcm, sample_rate):
                assert (pcm, sample_rate) == (_PCM, 16_000)
                return _USER_TEXT

        class Voice:
            async def speak(self, text):
                spoken.append(text)
                yield b"\x01\x00" * 480

        class ObservedPipeline(PipelineEngine):
            async def send_client_content(self, **kwargs):
                submitted.append(deepcopy(kwargs))
                await super().send_client_content(**kwargs)

        engine = ObservedPipeline(Model(), stt=Recognizer(), tts=Voice(), log=logs.append)
        if scope != "off":
            engine.acoustic_persona_context = lambda: context

        async def receive_turn():
            async for message in engine.receive():
                content = message.server_content
                if content and content.input_transcription:
                    heard.append(content.input_transcription.text)
                if content and content.turn_complete:
                    return

        try:
            await engine.send_realtime_input(audio={"data": _PCM})
            assert await asyncio.wait_for(engine.flush_microphone(), 1) == _USER_TEXT
            await asyncio.wait_for(receive_turn(), 1)

            expected = {"turns": {"role": "user", "parts": [{"text": _USER_TEXT}]}}
            if scope == "owner":
                estimator.assert_called_once_with(_PCM, 16_000)
                expected["_spoken_phrase_floor"] = 18
                assert spoken == [_FIRST_CLAUSE, _LAST_CLAUSE]
                assert context.acoustic_hint is None
            else:
                estimator.assert_not_called()
                assert spoken == [_REPLY]
            assert submitted == [expected]
            assert heard == [_USER_TEXT]
            assert prompts == [[{"role": "user", "content": _USER_TEXT}]]
            assert engine.snapshot_history() == [
                {"role": "user", "content": _USER_TEXT},
                {"role": "assistant", "content": _REPLY},
            ]
            assert all("hurried" not in line and "acoustic_hint" not in line for line in logs)
        finally:
            await engine.close()

    asyncio.run(scenario())
