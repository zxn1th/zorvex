"""Voice lifecycle regressions without accounts, models, or audio devices."""
import asyncio
import json
import queue
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from actions.proactive import ProactiveEngine
from core.wake_word import WakeWordDetector
from providers.engine_pipeline import PipelineEngine
from providers.stt_whisper import WhisperSTT


class AutomaticRecognitionTests(unittest.IsolatedAsyncioTestCase):
    async def test_talk_release_queues_distinct_utterances_without_waiting_for_recognition(self):
        engine = PipelineEngine(object(), stt=object())
        recognized = []
        release = asyncio.Event()

        async def transcribe(pcm, sample_rate):
            await release.wait()
            recognized.append(pcm)

        try:
            with patch.object(engine, "_transcribe_microphone", side_effect=transcribe):
                engine.set_automatic_turns(True)
                await engine.send_realtime_input(audio=b"\x00\x00" * 80)
                engine.set_automatic_turns(False)
                for chunk in (b"first!", b"second"):
                    await engine.send_realtime_input(audio=chunk)
                    await asyncio.wait_for(engine.send_realtime_input(audio_stream_end=True), .2)
                release.set()
                await asyncio.wait_for(engine._transcription_queue.join(), 1)
                self.assertEqual(recognized, [b"first!", b"second"])
        finally:
            await engine.close()

    async def test_busy_covers_recognition_pending_tools_and_generation(self):
        engine = PipelineEngine(object(), stt=object())
        self.assertFalse(engine.is_busy())
        for state, value in (("_awaiting", {"one": "inspect"}),
                             ("_recognition_tasks", {asyncio.current_task()})):
            original = getattr(engine, state)
            setattr(engine, state, value)
            self.assertTrue(engine.is_busy())
            setattr(engine, state, original)
        engine._transcription_queue.put_nowait(b"audio")
        self.assertTrue(engine.is_busy())
        engine._transcription_queue.get_nowait()
        engine._transcription_queue.task_done()
        engine._gen = asyncio.create_task(asyncio.Event().wait())
        self.assertTrue(engine.is_busy())
        await engine.close()
        self.assertFalse(engine.is_busy())

    async def test_snapshot_restores_followups_without_replaying_tools_or_images(self):
        original = PipelineEngine(object())
        original._history = [
            {"role": "system", "content": "Old persona instructions"},
            {"role": "user", "content": "My project is Zorvex", "extra": {"mutable": []}},
            {"role": "assistant", "content": "Let's work on the voice."},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "private"}}]},
            {"role": "assistant", "content": "Opening the app.", "tool_calls": [{"id": "pending"}]},
            {"role": "tool", "content": "private tool result", "tool_call_id": "pending"},
            {"role": "user", "content": "Open another app after this"},
        ]
        original._awaiting = {"pending": "open_app"}
        snapshot = original.snapshot_history()
        self.assertEqual(snapshot, [
            {"role": "user", "content": "My project is Zorvex"},
            {"role": "assistant", "content": "Let's work on the voice."},
        ])
        restored = PipelineEngine(object())
        try:
            restored.restore_history(snapshot)
            self.assertEqual(restored._history, snapshot)
            self.assertFalse(restored.is_busy())
            self.assertIsNone(restored._gen)
            self.assertFalse(restored._awaiting)
            self.assertTrue(restored._queue.empty())
            snapshot[0]["content"] = "changed snapshot"
            original._history[1]["content"] = "changed source"
            self.assertEqual(restored._history[0]["content"], "My project is Zorvex")
            restored._history[1]["content"] = "changed restored"
            self.assertEqual(snapshot[1]["content"], "Let's work on the voice.")
        finally:
            await original.close()
            await restored.close()

    async def test_snapshot_and_restore_apply_the_destination_history_budget(self):
        source = PipelineEngine(object())
        source._history = [{"role": "user" if n % 2 == 0 else "assistant",
                            "content": "entry " + str(n)} for n in range(20)]
        target = PipelineEngine(object(), history_chars=110)
        try:
            snapshot = source.snapshot_history()
            target.restore_history(snapshot)
            self.assertEqual(target._history[-1], source._history[-1])
            self.assertLess(len(target._history), len(snapshot))
            self.assertLessEqual(sum(len(json.dumps(entry, ensure_ascii=False))
                                     for entry in target._history), 110)
            self.assertLessEqual(sum(len(json.dumps(entry, ensure_ascii=False))
                                     for entry in target.snapshot_history()), 110)
            target._awaiting = {"one": "inspect"}
            before = list(target._history)
            with self.assertRaises(RuntimeError):
                target.restore_history([])
            self.assertEqual(target._history, before)
        finally:
            await source.close()
            await target.close()

    async def test_restore_filters_untrusted_shapes_and_closed_engine_rejects_it(self):
        engine = PipelineEngine(object())
        engine.restore_history([None, "raw text", {"role": "system", "content": "rules"},
                                {"role": "user", "content": 10},
                                {"role": "user", "content": ""},
                                {"role": "assistant", "content": "Safe text"}])
        self.assertEqual(engine._history, [{"role": "assistant", "content": "Safe text"}])
        with self.assertRaises(ValueError):
            engine.restore_history({"role": "user", "content": "bad container"})
        await engine.close()
        self.assertEqual(engine.snapshot_history(), engine._history)
        with self.assertRaises(RuntimeError):
            engine.restore_history([])

    async def test_unanswered_first_turn_is_not_preserved(self):
        engine = PipelineEngine(object())
        try:
            engine._history = [{"role": "user", "content": "Run an unfinished action"},
                               {"role": "assistant", "content": None,
                                "tool_calls": [{"id": "one"}]}]
            self.assertEqual(engine.snapshot_history(), [])
            engine.restore_history([{"role": "user", "content": "Pending instruction"}])
            self.assertEqual(engine._history, [])
        finally:
            await engine.close()

    async def test_provider_failure_keeps_words_the_person_already_heard(self):
        class Model:
            caps = {}
            async def chat(self, *_):
                yield {"text": "I found the first issue. More detail"}
                raise ConnectionError("connection ended")

        engine = PipelineEngine(Model())
        try:
            with patch.object(engine, "_report"):
                await engine.send_client_content(turns={"parts": [{"text": "Inspect"}]})
                await engine._gen
            self.assertEqual(engine._history[1], {
                "role": "assistant", "content": "I found the first issue."})
            self.assertIn("could not reach", engine._history[2]["content"])
        finally:
            await engine.close()

    async def test_sustained_speech_is_not_learned_as_the_noise_floor(self):
        engine = PipelineEngine(object(), stt=object())
        engine.auto_turn = True
        speech = np.full(320, 4000, dtype="<i2").tobytes()
        try:
            with patch.object(engine, "_flush_microphone_background") as flush:
                for _ in range(300):  # six seconds without a pause
                    await engine.send_realtime_input(audio=speech)
                flush.assert_not_called()
                self.assertTrue(engine._vad_started)
                self.assertEqual(engine._mic_bytes, 300 * len(speech))
                for _ in range(36):
                    await engine.send_realtime_input(audio=bytes(640))
                flush.assert_called_once()
        finally:
            await engine.close()

    async def test_slow_recognition_does_not_block_microphone_and_preserves_turn_order(self):
        entered, release = asyncio.Event(), asyncio.Event()
        recognized = []

        class STT:
            async def transcribe(self, pcm, rate):
                recognized.append(pcm)
                if len(recognized) == 1:
                    entered.set()
                    await release.wait()
                return "first" if len(recognized) == 1 else "second"

        engine = PipelineEngine(object(), stt=STT())
        engine.auto_turn = True
        speech = np.full(1600, 4000, dtype="<i2").tobytes()
        try:
            with patch("providers.engine_pipeline._VAD_MAX_TURN_S", 0.5), \
                    patch.object(engine, "send_client_content") as send:
                for _ in range(5):
                    await asyncio.wait_for(engine.send_realtime_input(audio=speech), 0.1)
                await asyncio.wait_for(entered.wait(), 1)
                # The recognizer remains blocked while another full utterance
                # arrives. The host's three-second send timeout cannot cancel it.
                for _ in range(5):
                    await asyncio.wait_for(engine.send_realtime_input(audio=speech), 0.1)
                self.assertEqual(len(recognized), 1)
                release.set()
                await asyncio.wait_for(engine._transcription_queue.join(), 1)
                self.assertEqual(recognized, [speech * 5, speech * 5])
                self.assertEqual([c.kwargs["turns"]["parts"][0]["text"]
                                  for c in send.await_args_list], ["first", "second"])
        finally:
            await engine.close()

    async def test_close_cancels_recognition_and_discards_queued_private_audio(self):
        entered, cancelled = asyncio.Event(), asyncio.Event()

        class STT:
            async def transcribe(self, *_):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

        engine = PipelineEngine(object(), stt=STT())
        engine._mic = [b"private microphone data"]
        engine._flush_microphone_background()
        await asyncio.wait_for(entered.wait(), 1)
        engine._mic = [b"second private utterance"]
        engine._flush_microphone_background()
        await engine.close()
        self.assertTrue(cancelled.is_set())
        self.assertTrue(engine._transcription_worker.done())
        self.assertTrue(engine._transcription_queue.empty())
        self.assertEqual(engine._mic, [])

    async def test_close_cancels_explicit_push_to_talk_recognition(self):
        entered, cancelled = asyncio.Event(), asyncio.Event()

        class STT:
            async def transcribe(self, *_):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

        engine = PipelineEngine(object(), stt=STT())
        engine._mic = [b"private push to talk audio"]
        flush = asyncio.create_task(engine.flush_microphone())
        await asyncio.wait_for(entered.wait(), 1)
        await engine.close()
        self.assertTrue(cancelled.is_set())
        self.assertTrue(flush.cancelled())
        self.assertFalse(engine._recognition_tasks)

    async def test_recognition_backlog_is_bounded_and_reported(self):
        logs = []
        engine = PipelineEngine(object(), stt=object(), log=logs.append)
        try:
            for _ in range(10):
                engine._mic = [bytes(100)]
                engine._flush_microphone_background()
            self.assertEqual(engine._transcription_queue.qsize(), 4)
            self.assertEqual(len(logs), 1)
            self.assertIn("skipped", logs[0])
        finally:
            await engine.close()


class WakeLifecycleTests(unittest.TestCase):
    def test_stopped_inference_cannot_fire_after_restart(self):
        entered, release = threading.Event(), threading.Event()
        detected = []

        class Model:
            def predict(self, _):
                entered.set()
                release.wait(1)
                return {"hey_jarvis": 0.9}

        detector = WakeWordDetector(lambda: detected.append(True))
        old_queue = detector._queue
        old_stop = detector._stop_event
        old_model = Model()
        detector._model = old_model
        detector._running = True
        old_queue.put_nowait(np.zeros(320, dtype=np.int16))
        worker = threading.Thread(target=detector._loop,
                                  args=(old_stop, old_queue, old_model), daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            detector.stop()
            detector._queue = queue.Queue()
            detector._stop_event = threading.Event()
            detector._running = True
            detector._queue.put_nowait("new session frame")
            release.set()
            worker.join(1)
            self.assertFalse(worker.is_alive())
            self.assertEqual(detected, [])
            self.assertEqual(detector._queue.get_nowait(), "new session frame")
        finally:
            release.set()
            detector.stop()
            worker.join(1)

    def test_same_wake_utterance_does_not_fire_on_consecutive_frames(self):
        detected, second = [], threading.Event()

        class Model:
            calls = 0
            def predict(self, _):
                self.calls += 1
                if self.calls == 2:
                    second.set()
                return {"hey_jarvis": 0.9}

        model = Model()
        detector = WakeWordDetector(lambda: detected.append(True))
        detector._model = model
        detector._running = True
        worker = threading.Thread(target=detector._loop, daemon=True)
        with patch("core.wake_word.time.monotonic", return_value=100.0):
            worker.start()
            try:
                detector.feed(bytes(640))
                # The first callback has drained its backlog before this frame.
                for _ in range(100):
                    if detected:
                        break
                    threading.Event().wait(0.005)
                self.assertEqual(detected, [True])
                detector.feed(bytes(640))
                self.assertTrue(second.wait(1))
            finally:
                detector.stop()
                worker.join(1)
        self.assertEqual(detected, [True])


class ProactiveAndLanguageTests(unittest.TestCase):
    def test_proactive_respects_busy_speaking_and_mute(self):
        proactive = ProactiveEngine(min_silence_secs=10, check_cooldown=10)
        with patch("actions.proactive.time.monotonic", return_value=100):
            self.assertTrue(proactive.should_trigger(50))
            for gate in ("busy", "speaking", "muted"):
                self.assertFalse(proactive.should_trigger(50, **{gate: True}))
            for invalid in (None, float("nan"), float("inf"), -1, 101):
                self.assertFalse(proactive.should_trigger(invalid))
            proactive.mark_triggered()
            self.assertFalse(proactive.should_trigger(50))

    def test_silent_warmup_does_not_choose_reply_language(self):
        stt = WhisperSTT({})
        stt._model = SimpleNamespace(transcribe=lambda *_args, **_kwargs: (
            iter([]), SimpleNamespace(language="en", language_probability=0.99)))
        self.assertEqual(stt._transcribe_blocking(np.zeros(1600)), "")
        self.assertEqual(stt.detected_language, "")
        stt._accept_language("hi", 0.9, "namaste")
        self.assertEqual(stt.detected_language, "hi")


if __name__ == "__main__":
    unittest.main()
