"""Speech continuity, interrupted turns, and quiet voice fallback regressions."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from providers.base import FunctionCall
from providers.engine_pipeline import PipelineEngine


class _Voice:
    def __init__(self, *, fail=False, empty=False, partial=False):
        self.said = []
        self.fail, self.empty, self.partial = fail, empty, partial

    async def speak(self, text):
        self.said.append(text)
        if self.partial:
            yield b"first audio\0"
        if self.fail:
            raise ConnectionError("test voice is unavailable")
        if not self.empty and not self.partial:
            yield b"system audio"


class VoicePipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_system_voice_recovers_before_audio_and_avoids_replaying_partial_audio(self):
        from providers.tts_system import SystemTTS
        for emitted in (False, True):
            with self.subTest(emitted=emitted):
                voice = SystemTTS({})
                voice._native = True
                async def failed_stream(text, selected):
                    if emitted:
                        yield b"native"
                    raise asyncio.IncompleteReadError(b"", 8)

                with patch.object(voice, "_mac_stream", failed_stream), \
                     patch.object(voice, "_synth_blocking", return_value=b"wav") as fallback, \
                     patch("providers.tts_system.audio.wav_to_pcm", return_value=b"file"):
                    generator = voice.speak("One sentence.")
                    if emitted:
                        self.assertEqual(await anext(generator), b"native")
                        with self.assertRaises(asyncio.IncompleteReadError):
                            await anext(generator)
                        fallback.assert_not_called()
                    else:
                        self.assertEqual(b"".join([p async for p in generator]), b"file")
                        fallback.assert_called_once_with("One sentence.")
                    self.assertFalse(voice._native)
                    await voice.aclose()

    async def test_failed_and_empty_voices_use_installed_voice(self):
        for primary in (_Voice(fail=True), _Voice(empty=True)):
            with self.subTest(primary=primary):
                engine = PipelineEngine(object(), tts=primary)
                fallback = engine._fallback_tts = _Voice()
                await engine._speak("Hello there.")
                self.assertEqual(fallback.said, ["Hello there."])
                self.assertEqual(engine._queue.get_nowait().data, b"system audio")
                await engine.close()

    async def test_partial_voice_failure_does_not_repeat_spoken_words(self):
        engine = PipelineEngine(object(), tts=_Voice(fail=True, partial=True))
        fallback = engine._fallback_tts = _Voice()
        await engine._speak("Hello there.")
        self.assertEqual(engine._queue.get_nowait().data, b"first audio\0")
        self.assertEqual(fallback.said, [])
        await engine.close()

    async def test_fallback_avoids_retrying_failed_provider_for_every_sentence(self):
        primary = _Voice(fail=True)
        engine = PipelineEngine(object(), tts=primary)
        fallback = engine._fallback_tts = _Voice()
        await engine._speak("First sentence.")
        await engine._speak("Second sentence.")
        self.assertEqual(primary.said, ["First sentence."])
        self.assertEqual(fallback.said, ["First sentence.", "Second sentence."])
        await engine.close()

    async def test_fallback_waits_for_next_reply_once_the_selected_voice_is_heard(self):
        primary = _Voice()
        engine = PipelineEngine(object(), tts=primary)
        fallback = engine._fallback_tts = _Voice()
        try:
            await engine._speak("Beginning of the reply.")
            primary.fail = True
            await engine._speak("Later part of the same reply.")
            self.assertEqual(fallback.said, [])
            engine._pending_content.append("A different request.")
            engine._admit_pending_content()
            await engine._speak("Answer to the new request.")
            self.assertEqual(fallback.said, ["Answer to the new request."])
            engine._voice_retry_at = 0
            await engine._speak("Same reply after the retry delay.")
            self.assertEqual(fallback.said[-1], "Same reply after the retry delay.")
        finally:
            await engine.close()

    async def test_missing_configured_system_voice_uses_system_default(self):
        from providers.tts_system import SystemTTS

        class MissingSystemVoice(SystemTTS):
            async def speak(self, text, voice=""):
                raise RuntimeError("selected voice is no longer installed")
                yield b""

        engine = PipelineEngine(object(), tts=MissingSystemVoice({"voice": "Missing"}))
        fallback = engine._fallback_tts = _Voice()
        await engine._speak("Hello there.")
        self.assertEqual(fallback.said, ["Hello there."])
        self.assertEqual(engine._queue.get_nowait().data, b"system audio")
        await engine.close()

    async def test_prompt_tool_json_is_not_spoken(self):
        class Model:
            caps = {"tools": True, "tool_format": "prompt"}

            async def chat(self, messages, tools=None):
                for piece in ('```json\n{"tool": ', '"inspect", "args": {"path": "report. txt"}}\n```'):
                    yield {"text": piece}

        config = SimpleNamespace(system_instruction="Use tools.", tools=[{
            "function_declarations": [{"name": "inspect", "parameters": {
                "type": "OBJECT", "properties": {"path": {"type": "STRING"}}}}]}])
        voice = _Voice()
        engine = PipelineEngine(Model(), tts=voice, config=config)
        await engine.send_client_content(turns={"parts": [{"text": "Inspect"}]})
        message = await asyncio.wait_for(engine._queue.get(), timeout=1)
        self.assertEqual(message.tool_call.function_calls[0].name, "inspect")
        self.assertEqual(voice.said, [])
        await engine.close()

    async def test_model_failure_explains_the_problem_out_loud(self):
        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                raise ConnectionError("the model is offline")
                yield {}

        voice = _Voice()
        engine = PipelineEngine(Model(), tts=voice)
        await engine.send_client_content(turns={"parts": [{"text": "Hello"}]})
        await engine._gen
        self.assertEqual(len(voice.said), 1)
        self.assertIn("could not reach the language model", voice.said[0])
        await engine.close()

    async def test_prompt_model_ordinary_reply_keeps_streaming(self):
        class Model:
            caps = {"tool_format": "prompt"}

            async def chat(self, messages, tools=None):
                yield {"text": "Hello. I am speaking before generation has finished."}
                await asyncio.Event().wait()

        voice = _Voice()
        engine = PipelineEngine(Model(), tts=voice)
        await engine.send_client_content(turns={"parts": [{"text": "Hello"}]})
        message = await asyncio.wait_for(engine._queue.get(), timeout=1)
        self.assertEqual(message.server_content.output_transcription.text, "Hello.")
        self.assertEqual(voice.said, ["Hello."])
        self.assertFalse(engine._gen.done())
        await engine.close()

    async def test_interrupt_during_queued_tools_does_not_block_next_answer(self):
        class Model:
            caps = {"tools": True, "tool_format": "openai"}

            async def chat(self, messages, tools=None):
                if messages[-1]["content"] == "Inspect":
                    yield {"tool_calls": [FunctionCall("call", "inspect", {})]}
                else:
                    yield {"text": "I am listening."}

        engine = PipelineEngine(Model())
        await engine.send_client_content(turns={"parts": [{"text": "Inspect"}]})
        await engine._gen
        self.assertTrue(engine._awaiting)
        engine.interrupt()
        await engine.send_client_content(turns={"parts": [{"text": "Hello"}]})
        async def next_answer():
            while True:
                msg = await engine._queue.get()
                if msg.server_content and msg.server_content.output_transcription:
                    return msg.server_content.output_transcription.text
        self.assertEqual(await asyncio.wait_for(next_answer(), 1), "I am listening.")
        self.assertFalse(engine._awaiting)
        self.assertEqual([entry["role"] for entry in engine._history[:4]],
                         ["user", "assistant", "tool", "user"])
        await engine.close()

    async def test_new_turn_during_cancellation_gets_answer_and_keeps_spoken_history(self):
        started = asyncio.Event()
        class Model:
            caps = {}

            async def chat(self, messages, tools=None):
                if messages[-1]["content"] == "First":
                    yield {"text": "One complete spoken sentence. More pending text"}
                    started.set()
                    await asyncio.Event().wait()
                else:
                    yield {"text": "Next answer."}

        engine = PipelineEngine(Model())
        await engine.send_client_content(turns={"parts": [{"text": "First"}]})
        await started.wait()
        engine.interrupt()
        await engine.send_client_content(turns={"parts": [{"text": "Second"}]})
        async def next_answer():
            while True:
                msg = await engine._queue.get()
                if msg.server_content and msg.server_content.output_transcription:
                    return msg.server_content.output_transcription.text
        self.assertEqual(await asyncio.wait_for(next_answer(), 1), "Next answer.")
        self.assertEqual(engine._history[1], {
            "role": "assistant", "content": "One complete spoken sentence."})
        self.assertEqual(engine._history[2]["content"], "Second")
        await engine.close()

    async def test_continuous_speech_obeys_maximum_utterance_duration(self):
        engine = PipelineEngine(object(), stt=object())
        engine.auto_turn = True
        speech = (np.ones(1600) * 4000).astype("<i2").tobytes()
        def flush():
            engine._mic.clear()
            engine._mic_bytes = 0
        with patch("providers.engine_pipeline._VAD_MAX_TURN_S", 0.5), \
             patch.object(engine, "_flush_microphone_background", side_effect=flush) as flush_call:
            for _ in range(6):
                await engine.send_realtime_input(audio=speech)
            self.assertEqual(flush_call.call_count, 1)
            self.assertLess(engine._mic_bytes, len(speech) * 5)
        await engine.close()


if __name__ == "__main__":
    unittest.main()
