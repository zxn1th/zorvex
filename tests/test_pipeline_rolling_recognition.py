import asyncio
from unittest.mock import AsyncMock

from providers.engine_pipeline import PipelineEngine
from providers.stt_whispercpp import WhisperCppSTT
from scripts import benchmark_voice


SILENCE = bytes(640)


class Recognizer:
    caps = {"partial": True}
    partial_enabled = True

    def __init__(self):
        self.previews = []
        self.batches = []
        self.fail_preview = False

    async def transcribe(self, pcm, sample_rate):
        self.batches.append(pcm)
        return "batch"

    async def transcribe_rolling(self, pcm, sample_rate):
        self.previews.append(pcm)
        if self.fail_preview:
            raise RuntimeError("preview failed")
        return "preview"


async def _feed(engine, frames):
    for frame in frames:
        await engine.send_realtime_input(audio={"data": frame})
        await asyncio.sleep(0)


async def _feed_turn(engine, *, changed_tail=False):
    voiced = b"\xa0\x0f" * 320
    await _feed(engine, [voiced] * 18 + [SILENCE] * 34)
    final_frame = b"\x01\x00" + SILENCE[2:] if changed_tail else SILENCE
    await _feed(engine, [final_frame])


def test_exact_preview_and_batch_fallback_emit_one_ordered_turn_each():
    async def exercise():
        recognizer = Recognizer()
        engine = PipelineEngine(object(), recognizer)
        engine.set_automatic_turns(True)
        engine.send_client_content = AsyncMock()
        try:
            await _feed_turn(engine)
            await _feed_turn(engine, changed_tail=True)
            recognizer.fail_preview = True
            await _feed_turn(engine)
            await asyncio.wait_for(engine._transcription_queue.join(), timeout=1)
            assert len(recognizer.previews) == 3
            assert len(recognizer.batches) == 2
            assert recognizer.batches[0] != recognizer.previews[1]
            assert recognizer.batches[1] == recognizer.previews[2]
            emitted = [call.kwargs["turns"]["parts"][0]["text"]
                       for call in engine.send_client_content.await_args_list]
            assert emitted == ["preview", "batch", "batch"]
        finally:
            await engine.close()

    asyncio.run(exercise())


def test_rolling_recognition_preserves_queue_bounds_and_joins_on_close():
    async def exercise():
        started = asyncio.Event()
        cancelled = asyncio.Event()
        recognizer = Recognizer()

        async def wait_for_close(pcm, sample_rate):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        recognizer.transcribe_rolling = wait_for_close
        logs = []
        engine = PipelineEngine(object(), recognizer, log=logs.append)
        engine.set_automatic_turns(True)
        engine.send_client_content = AsyncMock()
        try:
            await _feed_turn(engine)
            await asyncio.wait_for(started.wait(), timeout=1)
            for _ in range(6):
                await _feed_turn(engine)
            assert engine._transcription_queue.qsize() == 4
            assert sum("backed up" in message for message in logs) == 1
        finally:
            await asyncio.wait_for(engine.close(), timeout=1)
        assert cancelled.is_set()
        assert engine._transcription_queue.empty()
        engine.send_client_content.assert_not_called()

    asyncio.run(exercise())


def test_whisper_cpp_preview_uses_existing_batch_decoder_only_when_warm():
    async def exercise():
        cold = WhisperCppSTT({})
        assert not cold.partial_enabled
        cold.transcribe = AsyncMock(return_value="recognized")
        assert await cold.transcribe_rolling(b"pcm", 16000) is None
        cold.transcribe.assert_not_called()
        cold.model = object()
        assert await cold.transcribe_rolling(b"pcm", 16000) == "recognized"
        cold.transcribe.assert_awaited_once_with(b"pcm", 16000)

    asyncio.run(exercise())


def test_synthetic_rolling_timing_reduces_first_audio_without_more_cutoffs():
    baseline = benchmark_voice.benchmark(adaptive_endpointing=True)
    rolling = benchmark_voice.benchmark(adaptive_endpointing=True, rolling_recognition=True,
                                       baseline=baseline)
    assert rolling == benchmark_voice.benchmark(adaptive_endpointing=True, rolling_recognition=True,
                                                baseline=baseline)
    for turn in rolling["turns"][:2]:
        assert turn["false_cutoffs"] == 0
        assert turn["endpoint_to_first_audio_ms"] == 80
        assert turn["added_latency_ms"] < 0
