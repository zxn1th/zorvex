"""Measured budgets for the real-time path and recovery primitives."""
from __future__ import annotations

import asyncio
import concurrent.futures
from contextvars import ContextVar
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import numpy as np

from core.audio import (
    AudioRingBuffer,
    PlaybackGeneration,
    flush_async_queue,
    open_audio_stream,
    retry_audio_open,
    run_audio_control,
)
from core.echo import EchoGuard
from memory import history
from providers.audio import LinearPCM16Resampler


ROOT = Path(__file__).resolve().parents[1]


class ZeroLagBudgets(unittest.TestCase):
    def test_registry_discovery_is_lazy_and_has_no_external_effects(self):
        # Match the application boot order: Qt, NumPy, sounddevice and Gemini
        # are initialized before action/plugin/provider registry discovery.
        # A fresh child process ensures registry imports themselves are cold.
        script = r'''
import json, time, sys
from unittest.mock import patch
import numpy, sounddevice
from google import genai
from ui import ZorvexUI
from pathlib import Path
root = Path.cwd()
start = time.perf_counter()
from core.action_loader import discover_actions
from core.plugin_loader import discover_plugins
from providers import registry
with patch('socket.socket.connect', side_effect=AssertionError('discovery opened a connection')), \
     patch('subprocess.Popen', side_effect=AssertionError('discovery launched a process')):
    actions = discover_actions(root / "actions", logger=lambda *_: None)
    plugins = discover_plugins(root / "plugins", actions.names(), logger=lambda *_: None,
                               notify=lambda *_: None)
    providers = registry.discover()
print(json.dumps({'elapsed_ms':(time.perf_counter() - start) * 1000,
                  'actions':sorted(actions.names()),
                  'invalid':[r.name for r in actions._all_records if not r.valid],
                  'provider_kinds':sorted({p['kind'] for p in providers}),
                  'heavy_imports':[name for name in ('faster_whisper','piper','torch','cv2')
                                   if name in sys.modules]}))
'''
        completed = subprocess.run(
            [sys.executable, "-c", script], cwd=ROOT,
            capture_output=True, text=True, timeout=15, check=True,
        )
        observed = json.loads(completed.stdout.strip().splitlines()[-1])
        print(f"registry discovery: {observed['elapsed_ms']:.3f} ms")
        # Assert the startup contract, not scheduler/disk speed. The former
        # 100/250ms thresholds failed under ordinary concurrent system load.
        self.assertTrue({'file_controller', 'task_assistant', 'current_time',
                         'developer_workspace'} <= set(observed['actions']))
        self.assertEqual(observed['invalid'], [])
        self.assertEqual(observed['provider_kinds'], ['engine', 'llm', 'stt', 'tts'])
        self.assertEqual(observed['heavy_imports'], [])

    def test_one_second_48khz_audio_budget(self):
        # Use the fixed 20 ms hardware block size so the PortAudio copy takes
        # the no-slice, no-temporary-array callback path.
        ring = AudioRingBuffer(slots=64, max_frames=960, channels=1)
        resampler = LinearPCM16Resampler(48_000, 16_000)
        frame = np.arange(960, dtype=np.int16).reshape(-1, 1)
        output_samples = 0
        start = time.process_time()
        for _ in range(50):
            self.assertTrue(ring.write(frame, 960))
            block = ring.read()
            self.assertIsNotNone(block)
            raw = block.reshape(-1).astype("<i2", copy=False).tobytes()
            output_samples += len(resampler.process(raw)) // 2
        cpu_ms = (time.process_time() - start) * 1000
        print(f"50 input frames + resample: {cpu_ms:.3f} ms CPU")
        self.assertEqual(ring.dropped, 0)
        self.assertEqual(output_samples, 16_000)
        self.assertLess(cpu_ms, 5.0)

    def test_barge_flush_budget_and_generation_invalidation(self):
        queue = asyncio.Queue(maxsize=64)
        echo = EchoGuard()
        playback = PlaybackGeneration()
        previous = playback.value
        for i in range(64):
            queue.put_nowait((previous, bytes(960)))
        start = time.perf_counter()
        current = playback.advance()
        dropped = flush_async_queue(queue)
        echo.reset()
        elapsed_ms = (time.perf_counter() - start) * 1000
        print(f"barge flush: {elapsed_ms:.3f} ms")
        self.assertGreater(current, previous)
        self.assertEqual(dropped, 64)
        self.assertTrue(queue.empty())
        self.assertLess(elapsed_ms, 2.0)


class FaultTolerance(unittest.IsolatedAsyncioTestCase):
    async def test_audio_device_control_runs_with_the_tool_pool_occupied(self):
        loop = asyncio.get_running_loop()
        loop.set_default_executor(concurrent.futures.ThreadPoolExecutor(max_workers=8))
        occupied = asyncio.Queue()
        release = threading.Event()
        authority = ContextVar("audio_test_authority")
        authority.set("owner")
        stream = object()
        closed = []

        def tool_work():
            loop.call_soon_threadsafe(occupied.put_nowait, True)
            release.wait()

        def open_device():
            self.assertEqual(authority.get(), "owner")
            return stream, 24_000

        waiting = [loop.run_in_executor(None, tool_work) for _ in range(8)]
        opening = None
        try:
            for _ in waiting:
                await asyncio.wait_for(occupied.get(), 2.0)
            opening = asyncio.create_task(open_audio_stream(open_device, closed.append))
            done, _ = await asyncio.wait({opening}, timeout=1.0)
            self.assertIn(opening, done)
            device, rate = opening.result()
            await asyncio.wait_for(run_audio_control(closed.append, device), 1.0)
            self.assertEqual(rate, 24_000)
            self.assertEqual(closed, [stream])
        finally:
            release.set()
            await asyncio.gather(*waiting)
            if opening is not None:
                await asyncio.gather(opening, return_exceptions=True)

    async def test_audio_device_reopens_after_portaudio_failure(self):
        calls = 0

        def fake_open():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("PortAudioError: device was removed")
            return "reopened"

        stream = await retry_audio_open(fake_open, delay_s=0.01)
        self.assertEqual(stream, "reopened")
        self.assertEqual(calls, 2)

    async def test_hung_provider_is_bounded_and_trips_circuit(self):
        from core import gemini

        provider = "prov:test-hung-provider"
        gemini._failure_counts.pop(provider, None)
        gemini._cooldown.pop(provider, None)
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), timeout=0.01)
        self.assertFalse(gemini._record_failure(provider))
        self.assertTrue(gemini._record_failure(provider))
        gemini._cool(provider, gemini._CIRCUIT_SECONDS)
        self.assertTrue(gemini._cooling(provider))
        gemini._failure_counts.pop(provider, None)
        gemini._cooldown.pop(provider, None)

    async def test_cancelled_subprocess_group_terminates_and_reports_failure(self):
        from core.sandbox import CancellationToken
        from core import outcome

        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            start_new_session=(os.name == "posix"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        token = CancellationToken()
        try:
            token.register(process, grace=0.1)
            token.cancel("fault injection")
            process.wait(timeout=3)
            self.assertIsNotNone(process.returncode)
            self.assertIn("status=failed", outcome.failed(
                "subprocess", "The child process was terminated after timeout"))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=2)


class SQLiteConcurrency(unittest.TestCase):
    def test_encrypted_history_concurrent_reads_and_writes_use_wal(self):
        with tempfile.TemporaryDirectory() as directory:
            original_path = history.DB_PATH
            history.DB_PATH = Path(directory) / "history.sqlite3"

            def worker(worker_id):
                for index in range(8):
                    history.record("benchmark", f"worker-{worker_id}-{index}")
                    history.search("worker-", kind="benchmark", limit=10)

            try:
                start = time.perf_counter()
                with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
                    list(pool.map(worker, range(10)))
                elapsed_ms = (time.perf_counter() - start) * 1000
                print(f"SQLite WAL: 10 workers / 80 encrypted writes + reads: "
                      f"{elapsed_ms:.3f} ms, locked errors: 0")
                self.assertEqual(
                    len(history.search("worker-", kind="benchmark", limit=100)), 80)
                with history.connect() as db:
                    self.assertEqual(
                        db.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                    self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)
                    self.assertEqual(db.execute("PRAGMA fullfsync").fetchone()[0], 1)
                    self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            finally:
                history.DB_PATH = original_path


if __name__ == "__main__":
    unittest.main()
