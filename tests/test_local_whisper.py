"""Exercise local Whisper scheduling and language without loading real weights."""
import asyncio
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.rolling_recognition import RollingRecognition
from providers import stt_whisper
from providers.stt_whispercpp import WhisperCppSTT


VOICE_PCM = b"\x00\x10" * 8_000


def test_cpp_reports_the_language_of_a_completed_decode(monkeypatch):
    recognizer = WhisperCppSTT({})
    context = object()
    language_id = Mock(side_effect=[12, 0, 0])
    native = SimpleNamespace(whisper_full_lang_id=language_id,
                             whisper_lang_str={12: "hi", 0: "en"}.__getitem__)
    monkeypatch.setitem(sys.modules, "pywhispercpp.model", SimpleNamespace(pw=native))
    recognizer.model = SimpleNamespace(_ctx=context, transcribe=Mock(side_effect=[
        [SimpleNamespace(text=" यह कितने रुपये का है? ")],
        [SimpleNamespace(text="OK")],
        [SimpleNamespace(text="How much does this cost?")],
    ]))

    async def exercise():
        assert await recognizer.transcribe(VOICE_PCM) == "यह कितने रुपये का है?"
        assert recognizer.detected_language == "hi"
        assert await recognizer.transcribe(VOICE_PCM) == "OK"
        assert recognizer.detected_language == "hi"
        assert await recognizer.transcribe(VOICE_PCM) == "How much does this cost?"
        assert recognizer.detected_language == "en"

    asyncio.run(exercise())
    assert [call.args for call in language_id.call_args_list] == [(context,)] * 3
    assert recognizer.model.transcribe.call_count == 3


def test_cpp_primes_native_inference_once_without_publishing_silence():
    recognizer = WhisperCppSTT({"language": "hi"})
    decode = Mock(return_value=[SimpleNamespace(text="यह एक टेस्ट है।")])
    recognizer.model = SimpleNamespace(transcribe=decode)

    async def exercise():
        await asyncio.gather(recognizer.warmup(), recognizer.warmup())
        assert recognizer.detected_language == ""
        assert await recognizer.transcribe(bytes(32000)) == ""
        assert decode.call_count == 1
        assert not decode.call_args.args[0].any()
        assert await recognizer.transcribe(VOICE_PCM) == "यह एक टेस्ट है।"
        assert recognizer.detected_language == "hi"

    asyncio.run(exercise())
    assert [call.kwargs["language"] for call in decode.call_args_list] == ["hi", "hi"]


def test_cpp_preview_keeps_language_with_exact_audio_only():
    recognizer = WhisperCppSTT({"language": "hi"})
    recognizer.model = SimpleNamespace(transcribe=lambda *_args, **_kwargs: [
        SimpleNamespace(text="हिंदी में बताओ।")])

    async def exercise():
        rolling = RollingRecognition(recognizer)
        try:
            rolling.consider([VOICE_PCM], len(VOICE_PCM), 20)
            job = rolling.take(VOICE_PCM + bytes(640))
            preview = await rolling.result(job)
            assert preview == "हिंदी में बताओ।" and preview.language == "hi"
            assert recognizer.detected_language == ""
            rolling.consider([VOICE_PCM], len(VOICE_PCM), 20)
            assert rolling.take(VOICE_PCM + b"\x01\x00" * 320) is None
            assert recognizer.detected_language == ""
        finally:
            await rolling.close()

    asyncio.run(exercise())


def test_faster_whisper_skips_silent_input_and_keeps_override_turn_local():
    recognizer = stt_whisper.WhisperSTT({})
    decode = Mock(return_value=([], SimpleNamespace(language="en", language_probability=0.99)))
    recognizer._model = SimpleNamespace(transcribe=decode)

    async def exercise():
        assert await recognizer.transcribe(bytes(32000)) == ""
        decode.assert_not_called()
        await recognizer.transcribe(VOICE_PCM, language="hi")
        await recognizer.transcribe(VOICE_PCM)

    asyncio.run(exercise())
    assert [call.kwargs["language"] for call in decode.call_args_list] == ["hi", None]
    assert recognizer.language == ""


def test_faster_whisper_cancellation_does_not_load_the_model_twice(monkeypatch):
    recognizer = stt_whisper.WhisperSTT({})
    model = object()
    entered, release = threading.Event(), threading.Event()

    def load():
        entered.set()
        assert release.wait(3)
        return model, 0.0

    build = Mock(side_effect=load)
    monkeypatch.setattr(recognizer, "_load_blocking", build)
    monkeypatch.setattr(stt_whisper, "find_spec", lambda _: object())

    async def exercise():
        first = asyncio.create_task(recognizer._ensure_model())
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(recognizer._ensure_model())
        finally:
            release.set()
        assert await asyncio.wait_for(second, timeout=3) is model

    asyncio.run(exercise())
    build.assert_called_once_with()
