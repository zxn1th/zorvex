"""Exercise desktop playback orchestration without opening audio devices."""
from __future__ import annotations

import ast
import asyncio
import json
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from core.audio import AudioRingBuffer, PlaybackGeneration, SpeakerBuffer, retry_audio_open
from core.barge_in import BargeInGate


def _desktop_method(name):
    """Load the actual method while keeping app startup and accounts inert."""
    path = Path(__file__).resolve().parents[1] / "main.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "ZorvexLive")
    method = next(node for node in cls.body
                  if isinstance(node, ast.AsyncFunctionDef)
                  and node.name == name)
    namespace = {
        "asyncio": asyncio,
        "json": json,
        "_os": os,
        "time": time,
        "np": np,
        "retry_audio_open": retry_audio_open,
        "get_output_device": lambda: "",
        "audio_devices": SimpleNamespace(
            resolve=lambda *_: None, shared_buffer_size=lambda *_: 512,
            candidate_rates=lambda _device, _kind, model_rate: (model_rate,)),
        "RECEIVE_SAMPLE_RATE": 24000,
        "CHANNELS": 1,
        "_pcm_level": lambda pcm: float(np.max(np.abs(pcm.astype(np.int32)))) / 32768,
    }
    methods = [method]
    if name == "_play_audio":
        methods.extend(node for node in cls.body if isinstance(node, ast.AsyncFunctionDef)
                       and node.name == "_drain_audio_stream")
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name], namespace


class TalkKeyDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_batches_pcm_without_crossing_release_format_or_size_boundaries(self):
        send, namespace = _desktop_method("_send_realtime")
        namespace["types"] = SimpleNamespace(Blob=lambda **values: values["data"])
        queue = asyncio.Queue()
        frames = [bytes([i]) * 640 for i in range(10)]
        for i in range(5):
            queue.put_nowait({"ptt_turn": 1, "data": frames[i]})
        queue.put_nowait({"end_ptt_turn": 1})
        queue.put_nowait({"ptt_turn": 2, "data": frames[5]})
        queue.put_nowait({"ptt_turn": 3, "data": frames[6]})
        queue.put_nowait({"ptt_turn": 3, "data": frames[7], "mime_type": "audio/pcm;rate=16000"})
        queue.put_nowait({"ptt_turn": 3, "data": frames[8] * 5})
        queue.put_nowait({"ptt_turn": 3, "data": frames[9]})
        delivered = []
        done = asyncio.Event()

        async def send_input(**message):
            delivered.append(message.get("audio"))
            if delivered[-1] == frames[9]:
                done.set()

        app = SimpleNamespace(out_queue=queue, _engine=None,
                              session=SimpleNamespace(send_realtime_input=send_input))
        task = asyncio.create_task(send(app))
        try:
            await asyncio.wait_for(done.wait(), 1)
            self.assertEqual(delivered, [b"".join(frames[:4]), frames[4], None,
                                         frames[5], None, frames[6], frames[7],
                                         frames[8] * 5, frames[9]])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_stream_end_follows_pcm_even_when_an_older_release_was_evicted(self):
        send, namespace = _desktop_method("_send_realtime")
        namespace["types"] = SimpleNamespace(Blob=lambda **values: values["data"])
        queue = asyncio.Queue()
        first, second = bytes(640), b"\x01\x00" * 320
        for message in ({"ptt_turn": 8, "data": b"one"}, {"ptt_turn": 9, "data": b"two"},
                        {"end_ptt_turn": 8}, {"ptt_turn": 9, "data": first},
                        {"ptt_turn": 9, "data": second},
                        {"end_ptt_turn": 9}, {"end_ptt_turn": 9}, {"data": b"auto"}):
            queue.put_nowait(message)
        delivered = []
        done = asyncio.Event()

        async def receive(**message):
            delivered.append(message)
            if message.get("audio") == b"auto":
                done.set()

        modes = []
        session = SimpleNamespace(send_realtime_input=receive, set_automatic_turns=modes.append)
        app = SimpleNamespace(out_queue=queue, session=session, _engine=session)
        task = asyncio.create_task(send(app))
        try:
            await asyncio.wait_for(done.wait(), 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(delivered, [{"audio": b"one"}, {"audio_stream_end": True},
                                     {"audio": b"two"}, {"audio": first}, {"audio": second},
                                     {"audio_stream_end": True}, {"audio": b"auto"}])
        self.assertEqual(modes, [False, False, False, False, True])


class PlaybackDrainTests(unittest.IsolatedAsyncioTestCase):
    async def _assert_playback_drains(self, turn_complete, supported_rate=24000, *, resume_stalled=False):
        method, namespace = _desktop_method("_play_audio")
        played = asyncio.Event()
        drained = asyncio.Event()
        idle = asyncio.Event()
        started = asyncio.Event()
        loop = asyncio.get_running_loop()
        changes = []
        rendered = []
        opened_rates = []
        opened_settings = []
        levels = []
        echo_times = []
        starts = []

        class Stream:
            latency = 0.01
            active = False

            def __init__(self, settings):
                self.callback = settings["callback"]
                self.frames = settings["blocksize"]
                self.interval = self.frames / settings["samplerate"]

            def start(self):
                self.active = True
                starts.append(self)
                loop.call_soon_threadsafe(started.set)

            def close(self, **_):
                pass

            def abort(self, **_):
                self.active = False

            async def run_callbacks(self):
                while self.active:
                    output = bytearray(b"\xa5\xa5" * self.frames)
                    now = time.monotonic()
                    clocks = SimpleNamespace(currentTime=now, outputBufferDacTime=now + self.latency)
                    self.callback(output, self.frames, clocks, None)
                    rendered.append(bytes(output))
                    if any(output):
                        played.set()
                    else:
                        idle.set()
                    await asyncio.sleep(self.interval)

        def open_stream(**settings):
            opened_rates.append(settings["samplerate"])
            opened_settings.append(settings)
            if settings["samplerate"] != supported_rate:
                raise RuntimeError("Invalid sample rate")
            return Stream(settings)

        namespace["sd"] = SimpleNamespace(RawOutputStream=open_stream)
        namespace["audio_devices"].candidate_rates = lambda *_: (supported_rate,)
        app = SimpleNamespace(
            ui=SimpleNamespace(write_log=lambda *_: None,
                               set_playback_level=lambda *args: levels.append(args)),
            _out_latency=0.01,
            _playback_generation=PlaybackGeneration(),
            audio_in_queue=asyncio.Queue(),
            _is_speaking=False,
            _interrupted=False,
            _echo=SimpleNamespace(note_output=lambda _pcm, _rate, _level, at: echo_times.append(at)),
        )

        def set_speaking(value, **_):
            app._is_speaking = value
            changes.append(value)
            if not value and played.is_set():
                drained.set()

        app.set_speaking = set_speaking
        app._drain_audio_stream = lambda *args: namespace["_drain_audio_stream"](app, *args)
        task = asyncio.create_task(method(app))
        callbacks = None
        try:
            await asyncio.sleep(0.05)
            self.assertEqual(starts, [], "an idle session must not open the speakers")
            app.audio_in_queue.put_nowait((0, np.full(480, 6000, dtype=np.int16).tobytes()))
            await asyncio.wait_for(started.wait(), timeout=1.0)
            callbacks = asyncio.create_task(starts[0].run_callbacks())
            await asyncio.wait_for(idle.wait(), timeout=1.0)
            self.assertEqual(rendered[0], bytes(starts[0].frames * 2))
            if turn_complete:
                app.audio_in_queue.put_nowait((0, None))
            await asyncio.wait_for(played.wait(), timeout=1.0)
            # Check the state before cancellation, whose finally block clears it.
            await asyncio.wait_for(drained.wait(), timeout=0.65)
            self.assertFalse(app._is_speaking)
            self.assertIn(True, changes)
            samples = np.frombuffer(b"".join(rendered), dtype="<i2")
            active_frames = int(np.count_nonzero(samples))
            expected_frames = int(480 * supported_rate / 24000)
            if turn_complete:
                self.assertEqual(active_frames, expected_frames - 2)
                audible = np.flatnonzero(samples)
                self.assertLess(int(samples[audible[0]]), 6000)
                self.assertLess(int(samples[audible[-1]]), 6000)
            else:
                # An incomplete stream plays a short fade after its last sample.
                self.assertGreaterEqual(active_frames, expected_frames - 1)
                self.assertLessEqual(active_frames - expected_frames, round(supported_rate * .003))
            self.assertEqual(opened_rates, [supported_rate])
            self.assertEqual(opened_settings[0]["blocksize"], 512)
            self.assertEqual(opened_settings[0]["latency"], 0)
            self.assertEqual(len(starts), 1)
            self.assertEqual(len(levels), 1)
            level, at, duration, generation = levels[0]
            self.assertAlmostEqual(level, 6000 / 32768)
            self.assertAlmostEqual(at - time.time(), echo_times[0] - time.monotonic(), places=2)
            self.assertAlmostEqual(duration, .02)
            self.assertEqual(generation, 0)
            if resume_stalled:
                await asyncio.sleep(.88)
                self.assertTrue(starts[0].active)
                self.assertFalse(app._is_speaking)
                played.clear()
                app.audio_in_queue.put_nowait((0, np.full(480, -6000, dtype="<i2").tobytes()))
                app.audio_in_queue.put_nowait((0, None))
                await asyncio.wait_for(played.wait(), timeout=1.0)
                self.assertEqual(len(starts), 1, "the stalled segment reopened the device")
            await asyncio.wait_for(callbacks, timeout=1.5)
            self.assertFalse(starts[0].active, "the speaker remained active after the reply")
            started.clear()
            app.audio_in_queue.put_nowait((0, np.full(480, 6000, dtype=np.int16).tobytes()))
            await asyncio.wait_for(started.wait(), timeout=1.0)
            self.assertEqual(len(starts), 2, "the next reply did not reopen the speaker")
        finally:
            task.cancel()
            result, = await asyncio.gather(task, return_exceptions=True)
            if callbacks is not None:
                callbacks.cancel()
                await asyncio.gather(callbacks, return_exceptions=True)
        self.assertIsInstance(result, asyncio.CancelledError)
        self.assertTrue(all(not stream.active for stream in starts))
        # A cancelled idle reader must not consume the next session's audio.
        next_audio = (0, b"next session")
        app.audio_in_queue.put_nowait(next_audio)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(app.audio_in_queue.get_nowait(), next_audio)

    async def test_completed_turn_returns_to_listening(self):
        await self._assert_playback_drains(turn_complete=True)

    async def test_stalled_turn_returns_to_listening_after_audio_stops(self):
        await self._assert_playback_drains(turn_complete=False)

    async def test_stalled_turn_can_resume_without_reopening_the_device(self):
        await self._assert_playback_drains(turn_complete=False, resume_stalled=True)

    async def test_native_48khz_speaker_plays_at_the_original_duration(self):
        await self._assert_playback_drains(turn_complete=True, supported_rate=48000)

    async def test_active_speaker_waits_for_incoming_pcm_while_room_remains(self):
        drain, _ = _desktop_method("_drain_audio_stream")
        waiting_for_pcm = asyncio.Event()
        next_pcm_forwarded = asyncio.Event()
        payload = np.full(480, 6000, dtype="<i2").tobytes()

        class IncomingQueue(asyncio.Queue):
            async def get(self):
                waiting_for_pcm.set()
                return await super().get()

        class BufferedSpeaker:
            rate = 24000
            hardware_underruns = rebuffers = 0

            def append(self, _tag, _pcm, source):
                if source == payload:
                    next_pcm_forwarded.set()
                return True

            def poll(self):
                return [], 4800, 0

        stream = SimpleNamespace(active=True, latency=.030, blocksize=128)
        app = SimpleNamespace(ui=SimpleNamespace(), _playback_generation=PlaybackGeneration(),
                              _interrupted=False, audio_in_queue=IncomingQueue())
        task = asyncio.create_task(drain(app, stream, BufferedSpeaker(), (0, bytes(960))))
        try:
            await asyncio.wait_for(waiting_for_pcm.wait(), timeout=1)
            app.audio_in_queue.put_nowait((0, payload))
            await asyncio.wait_for(next_pcm_forwarded.wait(), timeout=1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_missing_callback_boundary_releases_session_for_recovery(self):
        drain, namespace = _desktop_method("_drain_audio_stream")
        clock = SimpleNamespace(now=100.0)
        namespace["time"] = SimpleNamespace(monotonic=lambda: clock.now, time=lambda: clock.now)

        class StuckOutput(SpeakerBuffer):
            def poll(self):
                clock.now += 2.1
                return super().poll()

        generation = PlaybackGeneration()
        buffer = StuckOutput(24_000, generation)
        queue = asyncio.Queue()
        queue.put_nowait((0, None))
        app = SimpleNamespace(ui=SimpleNamespace(), _playback_generation=generation,
                              _interrupted=False, audio_in_queue=queue)
        with self.assertRaisesRegex(RuntimeError, "did not acknowledge"):
            await drain(app, SimpleNamespace(active=True), buffer, (0, bytes(960)))

    async def test_reconnect_keeps_learned_reserve_for_the_same_output(self):
        play, namespace = _desktop_method("_play_audio")
        recovered = []

        class SessionEnded(Exception):
            pass

        class Speaker:
            hardware_underruns = rebuffers = 0

            def __init__(self, _rate, _generation, _blocksize, *, prebuffer, recovered_prebuffer,
                         network_stream):
                assert network_stream
                recovered.append((prebuffer, recovered_prebuffer))
                self.prebuffer_seconds = max(prebuffer, recovered_prebuffer or 0)
                self.callback = None

        async def drained(_stream, buffer, _incoming):
            buffer.prebuffer_seconds = .41
            raise SessionEnded

        namespace["sd"] = SimpleNamespace(RawOutputStream=lambda **_: SimpleNamespace(
            start=lambda: None, abort=lambda **_: None, close=lambda **_: None))
        app = SimpleNamespace(_playback_generation=PlaybackGeneration(), audio_in_queue=asyncio.Queue(),
                              _interrupted=False, _drain_audio_stream=drained, set_speaking=lambda *_: None)
        with patch("core.audio.SpeakerBuffer", Speaker):
            for _ in range(2):
                app.audio_in_queue.put_nowait((0, bytes(960)))
                with self.assertRaises(SessionEnded):
                    await play(app)
        self.assertEqual(recovered, [(.24, None), (.24, .41)])

    async def test_selected_output_failure_retries_then_uses_default_and_closes_streams(self):
        play, namespace = _desktop_method("_play_audio")
        operations = []
        logs = []
        selected_device = 7

        class Stream:
            active = False

            def __init__(self, device):
                self.device = device

            def start(self):
                operations.append(("start", self.device))
                if self.device is not None:
                    raise OSError("selected output unavailable")
                self.active = True

            def abort(self, *, ignore_errors):
                self.active = False
                operations.append(("abort", self.device, ignore_errors))

            def close(self, *, ignore_errors):
                operations.append(("close", self.device, ignore_errors))

        async def drained(stream, _buffer, _incoming):
            self.assertIsNone(stream.device)
            self.assertTrue(stream.active)
            raise asyncio.CancelledError

        namespace["audio_devices"].resolve = lambda *_: selected_device
        namespace["get_output_device"] = lambda: "Selected device"
        namespace["sd"] = SimpleNamespace(RawOutputStream=lambda **opts: Stream(opts["device"]))
        app = SimpleNamespace(ui=SimpleNamespace(write_log=logs.append),
                              _playback_generation=PlaybackGeneration(), _interrupted=False,
                              audio_in_queue=asyncio.Queue(), _drain_audio_stream=drained,
                              set_speaking=lambda *_: None)
        app.audio_in_queue.put_nowait((0, bytes(960)))
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(play(app), timeout=2)
        self.assertEqual(operations, [
            ("start", selected_device), ("close", selected_device, False),
            ("start", selected_device), ("close", selected_device, False),
            ("start", None), ("abort", None, False), ("close", None, False),
        ])
        self.assertFalse(app._speaker_pending)
        self.assertEqual(logs, ["SYS: Speaker 'Selected device' unavailable. Using system default."])

    async def test_delayed_boundary_releases_next_segment_after_callback_acknowledges_it(self):
        for marker in (None, b""):
            with self.subTest(tool_pause=marker == b""):
                drain, _ = _desktop_method("_drain_audio_stream")
                generation = PlaybackGeneration()
                rate, frames = 24_000, 480
                previous = np.full(frames * 9, 12000, dtype="<i2").tobytes()
                following = np.full(frames, -12000, dtype="<i2").tobytes()
                previous_queued = asyncio.Event()
                following_queued = asyncio.Event()
                boundary_submitted = asyncio.Event()

                class ObservedBuffer(SpeakerBuffer):
                    def append(self, tag, pcm, source):
                        accepted = super().append(tag, pcm, source)
                        if accepted and source == previous:
                            previous_queued.set()
                        if accepted and source == following:
                            following_queued.set()
                        return accepted

                    def finish(self, tag):
                        super().finish(tag)
                        boundary_submitted.set()

                buffer = ObservedBuffer(rate, generation, frames, prebuffer=.18)
                stream = SimpleNamespace(active=True, blocksize=frames, latency=.03)
                incoming = asyncio.Queue()
                app = SimpleNamespace(ui=SimpleNamespace(), _playback_generation=generation,
                                      _interrupted=False, audio_in_queue=incoming,
                                      _echo=SimpleNamespace(note_output=lambda *_: None),
                                      set_speaking=lambda *_, **__: None)

                def callback():
                    out = bytearray(frames * 2)
                    dac = SimpleNamespace(currentTime=0.0, outputBufferDacTime=stream.latency)
                    buffer.callback(out, frames, dac, None)
                    return np.frombuffer(out, dtype="<i2")

                task = asyncio.create_task(drain(app, stream, buffer, (0, previous)))
                try:
                    await asyncio.wait_for(previous_queued.wait(), timeout=1)
                    for _ in range(9):
                        last = callback()
                    self.assertEqual(last[-1], 12000)
                    incoming.put_nowait((0, marker))
                    incoming.put_nowait((0, following))
                    await asyncio.wait_for(boundary_submitted.wait(), timeout=1)
                    await asyncio.sleep(.04)
                    self.assertFalse(following_queued.is_set())
                    fade = callback()
                    self.assertEqual(fade[0], 12000)
                    self.assertEqual(fade[-1], 0)
                    self.assertTrue((fade >= 0).all())
                    await asyncio.wait_for(following_queued.wait(), timeout=1)
                    incoming.put_nowait((0, None))
                    while not incoming.empty():
                        await asyncio.sleep(.01)
                    next_block = callback()
                    self.assertEqual(next_block[0], 0)
                    self.assertEqual(next_block[frames // 2], -12000)
                    self.assertEqual(buffer.rebuffers, 0)
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_pipeline_bursts_play_continuously_without_retuning_shared_output(self):
        play, namespace = _desktop_method("_play_audio")
        clock = SimpleNamespace(now=0.0)
        opened = []

        class SessionEnded(Exception):
            pass

        def open_stream(**settings):
            opened.append(settings)
            return SimpleNamespace(start=lambda: None, abort=lambda **_: None, close=lambda **_: None)

        async def drain(_stream, buffer, _incoming):
            bursts = {0: 9, 15: 9, 37: 20, 51: 20}
            rendered = []
            blocksize = opened[-1]["blocksize"]
            dac = SimpleNamespace(currentTime=0, outputBufferDacTime=0)
            for step in range(100):
                clock.now = step / 100
                if step in bursts:
                    pcm = np.full(bursts[step] * 240, 12000, dtype="<i2").tobytes()
                    self.assertTrue(buffer.append(0, pcm, b""))
                if step == 51:
                    buffer.finish(0)
                out = bytearray(blocksize * 2)
                buffer.callback(out, blocksize, dac, None)
                rendered.append(out)
            self.assertEqual(buffer.rebuffers, 0)
            samples = np.frombuffer(b"".join(rendered), dtype="<i2")
            voiced = np.flatnonzero(samples)
            self.assertTrue(np.all(samples[voiced[0]:voiced[-1] + 1]))
            buffer.hardware_underruns = 3
            raise SessionEnded

        namespace["sd"] = SimpleNamespace(RawOutputStream=open_stream)
        namespace["audio_devices"].shared_buffer_size = lambda *_: 240
        app = SimpleNamespace(_engine=object(), _playback_generation=PlaybackGeneration(),
                              audio_in_queue=asyncio.Queue(), _interrupted=False,
                              _drain_audio_stream=drain, set_speaking=lambda *_: None)
        with patch("core.audio.time", SimpleNamespace(monotonic=lambda: clock.now)):
            for _ in range(2):
                app.audio_in_queue.put_nowait((0, bytes(960)))
                with self.assertRaises(SessionEnded):
                    await play(app)
        self.assertEqual([(item["blocksize"], item["latency"]) for item in opened],
                         [(240, 0), (240, 0)])


class SpeakerBufferTests(unittest.TestCase):
    def test_short_priming_starts_early_and_carries_recovery_to_the_next_stream(self):
        generation = PlaybackGeneration()
        rate = 24_000
        block = 240
        buffer = SpeakerBuffer(rate, generation, block, prebuffer=.18)
        pcm = np.full(18 * block, 12_000, dtype="<i2").tobytes()
        self.assertTrue(buffer.append(0, pcm, pcm))
        clock = SimpleNamespace(currentTime=0, outputBufferDacTime=0)
        output = bytearray(block * 2)
        for _ in range(18):
            buffer.callback(output, block, clock, None)
            self.assertTrue(any(output))
        buffer.callback(output, block, clock, None)
        self.assertEqual(buffer.rebuffers, 1)
        self.assertAlmostEqual(buffer.prebuffer_seconds, .28)
        next_stream = SpeakerBuffer(rate, generation, block, prebuffer=.18,
                                    recovered_prebuffer=buffer.prebuffer_seconds)
        self.assertTrue(next_stream.append(0, pcm, pcm))
        next_stream.callback(output, block, clock, None)
        self.assertFalse(any(output), "previous starvation did not carry to the reopened stream")

    def test_buffers_bursty_speech_until_it_can_play_continuously(self):
        generation = PlaybackGeneration()
        buffer = SpeakerBuffer(24000, generation)
        block = 240
        chunks = np.arange(72 * block, dtype="<i2").reshape(6, 12 * block)
        rendered = bytearray()
        now = time.monotonic()

        with patch("core.audio.time", SimpleNamespace(monotonic=lambda: now)):
            for step in range(95):
                if step % 13 == 0 and step // 13 < len(chunks):
                    pcm = chunks[step // 13].tobytes()
                    self.assertTrue(buffer.append(generation.value, pcm, pcm))
                if step == 66:
                    buffer.finish(generation.value)
                output = bytearray(block * 2)
                clock = SimpleNamespace(currentTime=now, outputBufferDacTime=now + .02)
                buffer.callback(output, block, clock, None)
                rendered.extend(output)
                now += .01

        fade = round(24000 * .003)
        self.assertIn(chunks.reshape(-1)[fade:-fade].tobytes(), rendered)
        self.assertEqual(buffer.rebuffers, 0)

    def test_recovers_from_starvation_and_drops_interrupted_pcm(self):
        generation = PlaybackGeneration()
        buffer = SpeakerBuffer(24000, generation)
        now = time.monotonic()
        block = 240

        def callback():
            nonlocal now
            now += .01
            output = bytearray(b"\xa5\xa5" * block)
            clock = SimpleNamespace(currentTime=now, outputBufferDacTime=now + .02)
            buffer.callback(output, block, clock, None)
            return np.frombuffer(output, dtype="<i2")

        def submit(value, chunks, tag):
            pcm = np.full(block * chunks, value, dtype="<i2").tobytes()
            self.assertTrue(buffer.append(tag, pcm, pcm))
            return pcm

        with patch("core.audio.time", SimpleNamespace(monotonic=lambda: now)):
            before_gap = submit(6000, 24, 0)
            playback = [callback() for _ in range(24)]
            self.assertEqual(int(playback[0][0]), 0)
            self.assertTrue(np.all(playback[0][block // 2:] == 6000))
            self.assertTrue(all(np.all(frame == 6000) for frame in playback[1:]))
            self.assertEqual(buffer.rebuffers, 0, "an exact fit did not starve the callback")
            next_packet = submit(5000, 1, 0)
            self.assertTrue(np.all(callback() == 5000), "audio arrived before the next callback")
            fade_out = callback()
            self.assertEqual(int(fade_out[0]), 5000)
            self.assertEqual(int(fade_out[-1]), 0)
            self.assertEqual(buffer.rebuffers, 1)
            after_gap = submit(3500, 30, 0)
            refill_packets = []
            for i in range(20):
                if i in (0, 5, 10):
                    refill_packets.append(submit(3500, 1, 0))
                self.assertFalse(np.any(callback()), "an incomplete refill played early")
            tail = submit(4500, 1, 0)
            buffer.finish(0)
            fade_in = callback()
            self.assertEqual(int(fade_in[0]), 0)
            self.assertTrue(np.all(fade_in[-block // 2:] == 3500))
            for _ in range(32):
                self.assertTrue(np.all(callback() == 3500))
            fade_tail = callback()
            self.assertTrue(np.all(fade_tail[:block // 2] == 4500))
            self.assertEqual(int(fade_tail[-1]), 0)
            self.assertFalse(np.any(callback()))
            receipts, queued, _ = buffer.poll()
            self.assertEqual([source for _, source, _ in receipts],
                             [before_gap, next_packet, after_gap, *refill_packets, tail])
            self.assertEqual(queued, 0)
            self.assertEqual(buffer.rebuffers, 1, "the completed tail counted as starvation")

            submit(7000, 34, 0)
            self.assertTrue(np.all(callback()[block // 2:] == 7000))
            tag = generation.advance()
            submit(7000, 1, 0)
            submit(5000, 1, tag)
            buffer.finish(tag)
            restarted = callback()
            self.assertEqual(int(restarted[0]), 0)
            self.assertEqual(int(restarted[-1]), 0)
            self.assertEqual(int(restarted[block // 2]), 5000)
            self.assertFalse(np.any(callback()))
            receipts, queued, _ = buffer.poll()
            self.assertEqual([tag for tag, _, _ in receipts], [generation.value])
            self.assertEqual(queued, 0)

    def test_finish_tapers_across_small_device_callbacks(self):
        rate, frames = 24_000, 32
        pcm = np.full(12 * frames, 14_000, dtype="<i2").tobytes()
        buffer = SpeakerBuffer(rate, PlaybackGeneration(), frames)
        self.assertTrue(buffer.append(0, pcm, pcm))
        buffer.finish(0)
        played = bytearray()
        clock = SimpleNamespace(currentTime=0, outputBufferDacTime=0)
        for _ in range(12):
            block = bytearray(2 * frames)
            buffer.callback(block, frames, clock, None)
            played.extend(block)
        samples = np.frombuffer(played, dtype="<i2")
        fade = round(rate * .003)
        self.assertEqual(int(samples[0]), 0)
        self.assertEqual(int(samples[-1]), 0)
        self.assertTrue(np.all(np.diff(samples[:fade]) >= 0))
        self.assertTrue(np.all(np.diff(samples[-fade:]) <= 0))
        self.assertTrue(np.all(samples[fade:-fade] == 14_000))
        self.assertEqual(buffer.rebuffers, 0)


class ReceivePacketTests(unittest.IsolatedAsyncioTestCase):
    def test_multipart_pcm_carry_crosses_packet_and_response_boundaries(self):
        from core.audio import playback_packets

        pcm = bytes(range(251)) * 31
        tail = bytearray()
        packets = list(playback_packets([pcm[:1], pcm[1:4_001]], tail, 960))
        self.assertEqual(len(tail), 4_001 % 960)
        packets.extend(playback_packets([pcm[4_001:4_004], pcm[4_004:]], tail, 960))
        self.assertTrue(all(len(packet) == 960 for packet in packets))
        self.assertLess(len(tail), 960)
        self.assertEqual(b"".join(packets) + tail, pcm)

    async def test_native_parts_play_only_pcm_and_preserve_part_order(self):
        method, _ = _desktop_method("_receive_audio")
        delivered = asyncio.Event()
        first, last = b"\x01\x00" * 3, b"\x02\x00" * 4
        parts = [SimpleNamespace(inline_data=SimpleNamespace(mime_type=mime, data=data))
                 for mime, data in (("audio/pcm;rate=24000", first),
                                    ("image/jpeg", b"non-audio"), ("audio/pcm", last))]

        class Session:
            async def receive(self):
                yield SimpleNamespace(
                    server_content=SimpleNamespace(model_turn=SimpleNamespace(parts=parts),
                                                   generation_complete=True),
                    data=first + b"non-audio" + last, tool_call=None,
                )
                delivered.set()
                await asyncio.Event().wait()

        app = SimpleNamespace(session=Session(), _clear_stall=lambda: None, _interrupted=False,
                              _playback_generation=PlaybackGeneration(), _engine_caps=None,
                              audio_in_queue=asyncio.Queue())
        task = asyncio.create_task(method(app))
        try:
            await asyncio.wait_for(delivered.wait(), 1)
            self.assertEqual(app.audio_in_queue.get_nowait(), (0, first + last))
            self.assertEqual(app.audio_in_queue.get_nowait(), (0, None))
            self.assertTrue(app.audio_in_queue.empty())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_odd_transport_chunks_preserve_pcm_and_order_the_end_marker(self):
        method, _ = _desktop_method("_receive_audio")
        pcm = np.arange(12, dtype="<i2").tobytes()
        delivered = asyncio.Event()

        class Session:
            async def receive(self):
                yield SimpleNamespace(data=pcm[:9], server_content=None, tool_call=None)
                yield SimpleNamespace(data=pcm[9:], tool_call=None,
                                      server_content=SimpleNamespace(generation_complete=True))
                yield SimpleNamespace(data=pcm[:2], tool_call=None,
                                      server_content=SimpleNamespace(generation_complete=True))
                delivered.set()
                await asyncio.Event().wait()

        app = SimpleNamespace(session=Session(), _clear_stall=lambda: None,
                              _interrupted=False, _playback_generation=PlaybackGeneration(),
                              audio_in_queue=asyncio.Queue())
        task = asyncio.create_task(method(app))
        try:
            await asyncio.wait_for(delivered.wait(), timeout=1)
            self.assertEqual([app.audio_in_queue.get_nowait() for _ in range(4)],
                             [(0, pcm), (0, None), (0, pcm[:2]), (0, None)])
            self.assertTrue(app.audio_in_queue.empty())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_only_pipeline_tool_pause_releases_the_acknowledgment_tail(self):
        method, _ = _desktop_method("_receive_audio")
        ack, reply = b"\x01\x00" * 51, b"\x02\x00" * 64

        for local in (True, False):
            with self.subTest(local=local):
                delivered = asyncio.Event()

                class Session:
                    async def receive(self):
                        yield SimpleNamespace(data=ack, server_content=None, tool_call=None)
                        yield SimpleNamespace(data=None, server_content=None,
                                              tool_call=SimpleNamespace(function_calls=[]))
                        if local:
                            self_test.assertEqual(app.audio_in_queue.get_nowait(), (0, ack))
                            self_test.assertEqual(app.audio_in_queue.get_nowait(), (0, b""))
                        self_test.assertTrue(app.audio_in_queue.empty())
                        yield SimpleNamespace(data=reply, tool_call=None,
                                              server_content=SimpleNamespace(generation_complete=True))
                        delivered.set()
                        await asyncio.Event().wait()

                self_test = self
                session = Session()
                app = SimpleNamespace(session=session, _engine=session if local else None,
                                      _clear_stall=lambda: None, _interrupted=False,
                                      _playback_generation=PlaybackGeneration(), audio_in_queue=asyncio.Queue())
                task = asyncio.create_task(method(app))
                try:
                    await asyncio.wait_for(delivered.wait(), 1)
                    self.assertEqual(app.audio_in_queue.get_nowait(), (0, reply if local else ack + reply))
                    self.assertEqual(app.audio_in_queue.get_nowait(), (0, None))
                    self.assertTrue(app.audio_in_queue.empty())
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_large_live_packet_preserves_all_pcm_under_backpressure(self):
        method, _ = _desktop_method("_receive_audio")
        # A single 400 ms PCM packet exceeds the real queue's 320 ms capacity.
        # A burst must retain its opening words while playback drains it.
        pcm = np.arange(9600, dtype=np.int16).tobytes()
        delivered = asyncio.Event()

        class Session:
            async def receive(self):
                yield SimpleNamespace(data=pcm, server_content=None, tool_call=None)
                delivered.set()
                await asyncio.Event().wait()

        app = SimpleNamespace(
            session=Session(),
            _clear_stall=lambda: None,
            _interrupted=False,
            _playback_generation=PlaybackGeneration(),
            _engine_caps=None,
            audio_in_queue=asyncio.Queue(maxsize=16),
        )
        received = bytearray()
        task = asyncio.create_task(method(app))
        try:
            while not delivered.is_set() or not app.audio_in_queue.empty():
                try:
                    generation, chunk = await asyncio.wait_for(
                        app.audio_in_queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    if task.done():
                        task.result()
                    if delivered.is_set():
                        break
                    self.fail("receive did not deliver the PCM packet")
                self.assertEqual(generation, 0)
                received.extend(chunk)
                await asyncio.sleep(0)
            self.assertEqual(bytes(received), pcm)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class MicrophonePermissionFlowTests(unittest.IsolatedAsyncioTestCase):
    def _capture(self):
        method, namespace = _desktop_method("_listen_audio")
        statuses, opened, closed = [], [], []
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()

        class Stream:
            active = False

            def __init__(self, **_):
                opened.append(True)

            def start(self):
                self.active = True
                loop.call_soon_threadsafe(ready.set)

            def stop(self):
                self.active = False

            def close(self):
                closed.append(True)

        async def short_sleep(_):
            await asyncio.sleep(0.001)

        namespace.update(
            asyncio=SimpleNamespace(to_thread=asyncio.to_thread, sleep=short_sleep,
                                    CancelledError=asyncio.CancelledError),
            AudioRingBuffer=AudioRingBuffer, BargeInGate=BargeInGate,
            _MIC_RING_SLOTS=16, SEND_SAMPLE_RATE=16000, CHUNK_SIZE=320,
            get_input_device=lambda: "",
            sd=SimpleNamespace(InputStream=Stream),
        )
        app = SimpleNamespace(
            ui=SimpleNamespace(muted=False, write_log=lambda *_: None,
                               show_content=lambda *_: None,
                               set_microphone_status=statuses.append),
            _phone_active=False, _ptt_enabled=False,
        )
        return method, app, statuses, opened, closed, ready

    async def test_pending_denied_then_granted_never_opens_capture_early(self):
        states = iter(("pending", "denied", "pending", "authorized"))
        observed = []

        def permission(**_):
            value = next(states, "authorized")
            observed.append(value)
            return value

        method, app, statuses, opened, closed, ready = self._capture()
        active = asyncio.Event()

        def record_status(value):
            statuses.append(value)
            if value in ("permission", "blocked"):
                self.assertEqual(opened, [], "capture opened without microphone permission")
            if value == "active":
                active.set()

        app.ui.set_microphone_status = record_status
        with patch("core.native_desktop.microphone_permission", side_effect=permission):
            task = asyncio.create_task(method(app))
            ready_wait = asyncio.create_task(active.wait())
            try:
                done, _ = await asyncio.wait(
                    {task, ready_wait},
                    timeout=6, return_when=asyncio.FIRST_COMPLETED,
                )
                if task in done:
                    await task
                self.assertTrue(active.is_set(), "capture never reported active")
                self.assertTrue(ready.is_set())
                self.assertEqual(observed[:4], ["pending", "denied", "pending", "authorized"])
                self.assertEqual(statuses[:5], ["permission", "blocked", "permission", "connecting", "active"])
                self.assertEqual(len(opened), 1)
            finally:
                task.cancel()
                ready_wait.cancel()
                await asyncio.gather(task, ready_wait, return_exceptions=True)
        self.assertTrue(closed, "cancelled capture left its microphone open")

    async def test_native_permission_wait_keeps_event_loop_responsive_and_cancellable(self):
        release = threading.Event()
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def permission(**_):
            loop.call_soon_threadsafe(started.set)
            release.wait(2)
            return "denied"

        method, app, _, opened, _, _ = self._capture()
        with patch("core.native_desktop.microphone_permission", side_effect=permission):
            task = asyncio.create_task(method(app))
            try:
                await asyncio.wait_for(started.wait(), timeout=1)
                self.assertFalse(release.is_set())
                self.assertFalse(task.done())
                task.cancel()
                result = await asyncio.wait_for(
                    asyncio.gather(task, return_exceptions=True), timeout=0.5)
                self.assertIsInstance(result[0], asyncio.CancelledError)
                self.assertEqual(opened, [])
            finally:
                release.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_capture_catchup_yields_before_processing_the_full_ring(self):
        method, app, _, _, _, _ = self._capture()
        namespace = method.__globals__
        loop = asyncio.get_running_loop()
        processed = []
        streams = []
        interleaved = loop.create_future()
        finished = asyncio.Event()
        samples = np.full((320, 1), 1000, dtype=np.int16)

        class Stream:
            def __init__(self, callback, **_):
                self.callback = callback
                self.active = False

            def start(self):
                self.active = True

            def close(self):
                self.active = False

        def open_stream(**settings):
            stream = Stream(**settings)
            streams.append(stream)
            return stream

        def fill_ring():
            for _ in range(15):
                streams[0].callback(samples, 320, None, None)

        def capture_status(status):
            if status == "active":
                loop.call_soon(fill_ring)

        def process(data):
            processed.append(data)
            if len(processed) == 1:
                loop.call_soon(lambda: interleaved.set_result(len(processed)))
            if len(processed) == 15:
                finished.set()

        namespace["sd"] = SimpleNamespace(InputStream=open_stream)
        namespace["audio_devices"].shared_buffer_size = lambda *_: 320
        app.ui.set_microphone_status = capture_status
        app._awake = False
        app._wake_enabled = True
        app._wake_detector = SimpleNamespace(feed=process)
        with patch("core.native_desktop.microphone_permission", return_value="authorized"):
            task = asyncio.create_task(method(app))
            try:
                await asyncio.wait_for(finished.wait(), 1)
                self.assertEqual(await interleaved, 4)
                self.assertEqual(processed, [samples.tobytes()] * 15)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


class MicrophoneSilenceTests(unittest.TestCase):
    def _processor(self, *, awake=True, muted=False, app_overrides=None,
                   accept_interruption=None, clock=time):
        path = Path(__file__).resolve().parents[1] / "main.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == "ZorvexLive")
        listen = next(node for node in cls.body
                      if isinstance(node, ast.AsyncFunctionDef)
                      and node.name == "_listen_audio")
        process = next(node for node in listen.body
                       if isinstance(node, ast.FunctionDef)
                       and node.name == "_process_frame")
        factory = ast.parse(
            "def factory(self):\n"
            "    no_signal_since = None\n"
            "    no_signal_reported = False\n"
            "    tolerance = None\n"
            "    tolerance_generation = None\n"
        ).body[0]
        factory.body.extend(node for node in listen.body if isinstance(node, ast.FunctionDef)
                            and node.name in ("reset_interruption", "check_interruption_scope",
                                              "apply_interruption_decision"))
        factory.body.extend([process, ast.Return(value=ast.Name(id="_process_frame", ctx=ast.Load()))])
        chunks = []
        namespace = {
            "np": np,
            "time": clock,
            "SEND_SAMPLE_RATE": 16000,
            "enqueue": chunks.append,
            "gate": BargeInGate(),
            "accept_interruption": accept_interruption or (lambda *_: None),
            "_show_mic_alert": lambda *_: None,
            "_pcm_level": lambda pcm: float(np.max(np.abs(pcm.astype(np.int32)))) / 32768,
        }
        module = ast.fix_missing_locations(ast.Module(body=[factory], type_ignores=[]))
        exec(compile(module, str(path), "exec"), namespace)
        app = SimpleNamespace(
            ui=SimpleNamespace(muted=muted, set_audio_level=lambda *_: None),
            _wake_enabled=not awake,
            _awake=awake,
            _wake_detector=None,
            _speaking_lock=threading.Lock(),
            _is_speaking=False,
            _echo=SimpleNamespace(_hist=[]),
            _tail_active=lambda: False,
            _ptt_enabled=False,
            _phone_active=False,
            _stall_limit=lambda: 6.0,
        )
        app.__dict__.update(app_overrides or {})
        return namespace["factory"](app), chunks

    def test_zero_pcm_after_speech_reaches_end_of_speech_detection(self):
        process, chunks = self._processor()
        speech = np.full((320, 1), 6000, dtype=np.int16)
        silence = np.zeros((320, 1), dtype=np.int16)
        process(speech.tobytes())
        process(silence.tobytes())
        self.assertEqual(chunks, [speech.tobytes(), silence.tobytes()])

    def test_silence_preserves_mute_and_sleep_privacy_gates(self):
        for options in ({"awake": False}, {"muted": True}):
            with self.subTest(**options):
                process, chunks = self._processor(**options)
                process(np.full((320, 1), 6000, dtype=np.int16).tobytes())
                process(bytes(640))
                self.assertEqual(chunks, [])

    def test_short_sound_during_playback_does_not_interrupt(self):
        interruptions = []
        echo = SimpleNamespace(
            required_duration_s=0.320,
            is_user_speech=lambda *_, **__: True)
        process, chunks = self._processor(
            app_overrides={"_is_speaking": True, "_echo": echo},
            accept_interruption=interruptions.append)
        speech = np.full((320, 1), 6000, dtype=np.int16)
        for _ in range(15):
            process(speech.tobytes())
        self.assertEqual(interruptions, [])
        self.assertEqual(chunks, [])
        process(speech.tobytes())
        self.assertEqual(interruptions, [[speech.tobytes()] * 16])

    def test_muting_during_playback_resets_pending_interruption(self):
        interruptions = []
        ui = SimpleNamespace(muted=False, set_audio_level=lambda *_: None)
        echo = SimpleNamespace(
            required_duration_s=0.320,
            is_user_speech=lambda *_, **__: True)
        process, chunks = self._processor(
            app_overrides={"_is_speaking": True, "_echo": echo, "ui": ui},
            accept_interruption=interruptions.append)
        speech = np.full((320, 1), 6000, dtype=np.int16)
        for _ in range(10):
            process(speech.tobytes())
        ui.muted = True
        process(speech.tobytes())
        ui.muted = False
        for _ in range(15):
            process(speech.tobytes())
        self.assertEqual(interruptions, [])
        self.assertEqual(chunks, [])
        process(speech.tobytes())
        self.assertEqual(len(interruptions), 1)

    def test_optional_acknowledgment_keeps_playback_then_preserves_real_onset(self):
        async def exercise():
            clock = SimpleNamespace(now=0.0)
            clock.monotonic = lambda: clock.now
            speech = b"\x00\x10" * 320
            silence = bytes(640)
            echo = SimpleNamespace(required_duration_s=0.320,
                                   is_user_speech=lambda pcm, *_, **__: pcm == speech)
            recognized = []

            async def recognize(pcm, rate):
                recognized.append((pcm, rate))
                return "okay"

            interruptions = []
            process, chunks = self._processor(
                app_overrides={"_is_speaking": True, "_echo": echo,
                               "_playback_generation": PlaybackGeneration(),
                               "_engine": SimpleNamespace(interruption_transcriber=lambda: recognize)},
                accept_interruption=interruptions.append, clock=clock)

            async def feed(frames):
                for block in frames:
                    clock.now += .02
                    process(block)
                    await asyncio.sleep(0)

            await feed([speech] * 19 + [silence] * 4)
            self.assertEqual(len(recognized), 1)
            self.assertEqual(interruptions, [])
            self.assertEqual(chunks, [])
            await feed([speech] * 23)
            self.assertEqual(len(interruptions), 1)
            self.assertTrue(b"".join(interruptions[0]).startswith(speech * 16))

        asyncio.run(exercise())


def test_capture_ring_marks_only_the_first_block_after_a_drop():
    buffer = AudioRingBuffer(slots=3, max_frames=64)
    pcm = np.ones((64, 1), dtype=np.int16)
    assert buffer.write(pcm, 64)
    assert buffer.write(pcm, 64)
    assert not buffer.write(pcm, 64)
    assert buffer.read(with_gap=True)[1] is False
    assert buffer.write(pcm, 64)
    assert buffer.read(with_gap=True)[1] is False
    assert buffer.read(with_gap=True)[1] is True
    assert buffer.write(pcm, 64)
    assert buffer.write(pcm, 64, discontinuity=True)
    assert buffer.read(with_gap=True)[1] is False
    assert buffer.read(with_gap=True)[1] is True


if __name__ == "__main__":
    unittest.main()
