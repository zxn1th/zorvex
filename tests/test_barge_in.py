import asyncio
import unittest
import numpy as np
from core.barge_in import BargeInGate
from core.echo import EchoGuard
from providers.engine_pipeline import PipelineEngine
from providers.base import Msg


class BargeInTests(unittest.TestCase):
    def test_sustained_speech_preserves_first_words(self):
        for frames in (320, 1024):
            with self.subTest(frames=frames):
                gate = BargeInGate()
                chunks = []
                required = 5120  # 320 ms at 16 kHz
                for index in range(required // frames):
                    chunk = bytes([index]) * (frames * 2)
                    chunks.append(chunk)
                    result = gate.feed(chunk, True, 0.320)
                    if (index + 1) * frames < required:
                        self.assertIsNone(result)
                    else:
                        self.assertEqual(result, chunks)
                self.assertIsNone(gate.feed(bytes(frames * 2), True, 0.320))

    def test_brief_noise_does_not_interrupt(self):
        for threshold in (0.320, 0.768):
            with self.subTest(threshold=threshold):
                gate = BargeInGate()
                for _ in range(30):
                    for _ in range(12):  # 240 ms noise burst
                        self.assertIsNone(gate.feed(bytes(640), True, threshold))
                    self.assertIsNone(gate.feed(bytes(640), False, threshold))

    def test_noisy_room_requires_full_duration(self):
        gate = BargeInGate()
        chunk = bytes(640)
        for _ in range(38):  # 760 ms remains below the noisy-room threshold
            self.assertIsNone(gate.feed(chunk, True, 0.768))
        self.assertEqual(gate.feed(chunk, True, 0.768), [chunk] * 39)

    def test_reset_discards_pending_speech_evidence(self):
        gate = BargeInGate()
        chunk = bytes(640)
        for _ in range(10):
            self.assertIsNone(gate.feed(chunk, True, 0.320))
        gate.reset()
        for _ in range(15):
            self.assertIsNone(gate.feed(chunk, True, 0.320))
        self.assertEqual(gate.feed(chunk, True, 0.320), [chunk] * 16)

    def test_variable_block_sizes_and_sample_rates_measure_audio_time(self):
        for rate in (16000, 48000):
            with self.subTest(rate=rate):
                gate = BargeInGate()
                chunks = [bytes(round(seconds * rate) * 2)
                          for seconds in (0.04, 0.12, 0.08, 0.08)]
                for chunk in chunks[:-1]:
                    self.assertIsNone(gate.feed(chunk, True, 0.320, rate))
                self.assertEqual(gate.feed(chunks[-1], True, 0.320, rate), chunks)

    def test_echo_rejected_distinct_voice_accepted(self):
        echo = EchoGuard()
        x = np.arange(1024) / 16000
        speaker = (5000 * np.sin(2*np.pi*500*x)).astype(np.int16)
        voice = (5000 * np.sin(2*np.pi*2200*x)).astype(np.int16)
        echo.note_output(speaker,16000,.5)
        for _ in range(20):
            self.assertFalse(echo.is_user_speech(speaker,16000,.5))
        self.assertTrue(echo.is_user_speech(voice,16000,.5))


class LocalInterruptTests(unittest.IsolatedAsyncioTestCase):
    async def test_tolerance_requires_opt_in_and_an_idle_warm_local_decoder(self):
        class Recognizer:
            caps = {"partial": True}
            model = None

            async def transcribe_rolling(self, pcm, sample_rate):
                return "okay"

        recognizer = Recognizer()
        engine = PipelineEngine(object(), recognizer)
        try:
            self.assertIsNone(engine.interruption_transcriber())
            engine.interruption_tolerance_enabled = True
            self.assertIsNone(engine.interruption_transcriber())
            recognizer.model = object()
            self.assertEqual(engine.interruption_transcriber(), recognizer.transcribe_rolling)
            engine._recognition_tasks.add(asyncio.current_task())
            self.assertIsNone(engine.interruption_transcriber())
        finally:
            await engine.close()

    async def test_cancelled_turn_ends_and_next_audio_is_preserved(self):
        engine = PipelineEngine(object())
        engine._queue.put_nowait(Msg.audio(b'old'))
        engine._gen = asyncio.create_task(asyncio.sleep(60))
        engine._followup = True
        engine.interrupt()
        with self.assertRaises(asyncio.CancelledError):
            await engine._gen
        end = engine._queue.get_nowait()
        self.assertTrue(end.server_content.turn_complete)
        self.assertTrue(engine._queue.empty())
        self.assertFalse(engine._followup)
        engine._queue.put_nowait(Msg.audio(b'new'))
        self.assertEqual(engine._queue.get_nowait().data, b'new')
