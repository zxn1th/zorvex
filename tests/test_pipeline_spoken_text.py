"""Verify that voice language and spoken formatting stay at the TTS boundary."""
import asyncio
import re
from types import SimpleNamespace

import pytest

from providers.engine_pipeline import PipelineEngine


class _LanguageVoice:
    def __init__(self):
        self.calls = []

    async def speak(self, text, *, language=None):
        self.calls.append((text, language))
        yield text.encode("utf-16le")


class _LegacyVoice:
    def __init__(self):
        self.calls = []

    async def speak(self, text, voice=""):
        self.calls.append((text, voice))
        yield text.encode("utf-16le")


def _enable_if_requested(engine, enabled):
    assert engine.spoken_text_normalization_enabled is False
    if enabled:
        engine.spoken_text_normalization_enabled = True
    # Failed fakes must never start a real system voice.
    engine._fallback_tts = _LegacyVoice()


@pytest.mark.parametrize("enabled", [False, True])
def test_detected_hindi_language_reaches_voice_and_history_keeps_original_text(enabled):
    async def scenario():
        hindi = "कुल ₹250 है।"
        code = "input → output."

        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                yield {"text": f"{hindi} {code}"}

        voice = _LanguageVoice()
        detector = SimpleNamespace(detected_language="hi-IN")
        engine = PipelineEngine(Model(), stt=detector, tts=voice)
        try:
            _enable_if_requested(engine, enabled)
            await engine.send_client_content(turns={"parts": [{"text": "कुल कितना है?"}]})
            await asyncio.wait_for(engine._gen, 1)
            events = [engine._queue.get_nowait() for _ in range(engine._queue.qsize())]
            displayed = [message.server_content.output_transcription.text for message in events
                         if message.server_content and message.server_content.output_transcription]
            assert displayed == [hindi, code]
            assert engine._history[-1] == {"role": "assistant", "content": f"{hindi} {code}"}
            assert [language for _, language in voice.calls] == ["hi-IN", "hi-IN"]
            words, relation = [text for text, _ in voice.calls]
            if enabled:
                assert "₹" not in words
                assert not any(character.isdecimal() for character in words)
                assert re.search(r"कुल\s+[\u0900-\u097f].+\s+है", words)
                assert "→" not in relation and "->" not in relation
                assert relation.startswith("input ") and relation.endswith(" output.")
                assert relation.removeprefix("input ").removesuffix(" output.").strip()
            else:
                assert (words, relation) == (hindi, "input output.")
            assert [message.data for message in events if message.data] == [
                words.encode("utf-16le"), relation.encode("utf-16le")]
        finally:
            await engine.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("voice_class", [_LanguageVoice, _LegacyVoice])
def test_explicit_reply_language_is_sent_only_to_a_provider_that_accepts_it(enabled, voice_class):
    async def scenario():
        text = "Está listo."
        voice = voice_class()
        detector = SimpleNamespace(detected_language="hi-IN")
        engine = PipelineEngine(object(), stt=detector, tts=voice)
        try:
            _enable_if_requested(engine, enabled)
            await engine._speak(text, language="es-MX")
            expected_language = "es-MX" if voice_class is _LanguageVoice else ""
            assert voice.calls == [(text, expected_language)]
            assert engine._queue.get_nowait().data == text.encode("utf-16le")
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_currency_abbreviation_survives_sentence_streaming():
    class Model:
        caps = {}

        async def chat(self, messages, tools=None):
            yield {"text": "It costs Rs. "}
            yield {"text": "1.05. Ready."}

    async def scenario():
        voice = _LanguageVoice()
        engine = PipelineEngine(Model(), tts=voice)
        try:
            _enable_if_requested(engine, True)
            await engine.send_client_content(turns={"parts": [{"text": "How much?"}]})
            await asyncio.wait_for(engine._gen, 1)
            assert [text for text, _ in voice.calls] == [
                "It costs one rupee and five paise.", "Ready.",
            ]
        finally:
            await engine.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("language,expected", [("en", "hi-IN"), ("mr-IN", "mr-IN")])
def test_hindi_script_routes_the_fallback_without_overriding_other_devanagari_languages(language, expected):
    class BrokenVoice:
        async def speak(self, text, *, language=None):
            raise OSError("fixture voice unavailable")
            yield b""

    async def scenario():
        voice = _LanguageVoice()
        engine = PipelineEngine(object(), tts=BrokenVoice())
        engine._fallback_tts = voice
        try:
            await engine._speak("नमस्ते, आप कैसे हैं?", language=language)
            assert voice.calls == [("नमस्ते, आप कैसे हैं?", expected)]
            assert engine._queue.get_nowait().data
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_accepted_microphone_language_is_bound_before_the_previous_reply_finishes():
    async def scenario():
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        class Model:
            caps = {}

            async def chat(self, messages, tools):
                yield {"text": f"Reply {messages[-1]['content']}."}

        class Recognizer:
            detected_language = "en"

            async def transcribe(self, pcm, sample_rate):
                self.detected_language = "hi"
                return "Hinglish"

        class Voice(_LanguageVoice):
            async def speak(self, text, *, language=None):
                if text == "Reply English.":
                    first_started.set()
                    await release_first.wait()
                async for pcm in super().speak(text, language=language):
                    yield pcm

        recognizer = Recognizer()
        voice = Voice()
        engine = PipelineEngine(Model(), recognizer, voice)
        try:
            await engine.send_client_content(turns={"parts": [{"text": "English"}]})
            await asyncio.wait_for(first_started.wait(), 1)
            await engine._recognize_microphone(b"\0\0" * 160, 16000)
            recognizer.detected_language = "es"  # A later probe must not retag a queued turn.
            release_first.set()
            async with asyncio.timeout(1):
                completed = 0
                async for event in engine.receive():
                    if event.server_content and event.server_content.turn_complete:
                        completed += 1
                        if completed == 2:
                            break
            assert voice.calls == [("Reply English.", "en"), ("Reply Hinglish.", "hi")]
        finally:
            release_first.set()
            await engine.close()

    asyncio.run(scenario())


def test_exact_recognition_preview_routes_its_own_language():
    from core.rolling_recognition import RollingRecognition

    class RecognizedText(str):
        language = "hi"

    class Model:
        caps = {}

        async def chat(self, messages, tools):
            yield {"text": "Namaste."}

    class Recognizer:
        detected_language = "en"

        async def transcribe(self, pcm, sample_rate):
            raise AssertionError("An exact preview must use the previous decode")

    async def scenario():
        voice = _LanguageVoice()
        recognizer = Recognizer()
        engine = PipelineEngine(Model(), recognizer, voice)
        engine._rolling = RollingRecognition(recognizer)
        preview = asyncio.get_running_loop().create_future()
        preview.set_result(RecognizedText("Namaste"))
        try:
            await engine._recognize_microphone(b"\0\0" * 160, 16000, preview)
            await asyncio.wait_for(engine._gen, 1)
            assert voice.calls == [("Namaste.", "hi")]
        finally:
            await engine.close()

    asyncio.run(scenario())
