"""Server interruption acknowledgements must not repeat a local barge-in."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
import time
from types import SimpleNamespace
import unittest

from core.audio import PlaybackGeneration
from core.barge_in import BargeInGate


def _receive_method():
    path = Path(__file__).resolve().parents[1] / "main.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "ZorvexLive")
    method = next(node for node in cls.body
                  if isinstance(node, ast.AsyncFunctionDef)
                  and node.name == "_receive_audio")
    namespace = {"asyncio": asyncio}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[method.name]


class InterruptionAcknowledgementTests(unittest.IsolatedAsyncioTestCase):
    async def _receive_interruption(self, *, local_first):
        delivered = asyncio.Event()
        new_pcm = b"next response!"

        class Session:
            async def receive(self):
                yield SimpleNamespace(
                    data=None,
                    server_content=SimpleNamespace(interrupted=True),
                    tool_call=None,
                )
                yield SimpleNamespace(data=new_pcm, server_content=SimpleNamespace(generation_complete=True),
                                      tool_call=None)
                delivered.set()
                await asyncio.Event().wait()

        calls = []
        app = SimpleNamespace(
            session=Session(),
            _clear_stall=lambda: None,
            _interrupted=False,
            _playback_generation=PlaybackGeneration(),
            _engine_caps=None,
            audio_in_queue=asyncio.Queue(),
        )

        def interrupt():
            calls.append("interrupted")
            app._interrupted = True
            app._playback_generation.advance()
            while not app.audio_in_queue.empty():
                app.audio_in_queue.get_nowait()

        app.interrupt = interrupt
        app.audio_in_queue.put_nowait((0, b"old response"))
        if local_first:
            interrupt()
        task = asyncio.create_task(_receive_method()(app))
        try:
            await asyncio.wait_for(delivered.wait(), timeout=1)
            self.assertEqual(calls, ["interrupted"])
            self.assertFalse(app._interrupted)
            self.assertEqual(app._playback_generation.value, 1)
            self.assertEqual(app.audio_in_queue.get_nowait(), (1, new_pcm))
            self.assertEqual(app.audio_in_queue.get_nowait(), (1, None))
            self.assertTrue(app.audio_in_queue.empty())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_server_acknowledgement_does_not_repeat_local_interruption(self):
        await self._receive_interruption(local_first=True)

    async def test_standalone_server_interruption_still_discards_old_audio(self):
        await self._receive_interruption(local_first=False)


class InterruptionOnsetTests(unittest.TestCase):
    def test_noisy_room_onset_survives_a_full_realtime_queue(self):
        path = Path(__file__).resolve().parents[1] / "main.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        put_latest = next(node for node in tree.body
                          if isinstance(node, ast.FunctionDef)
                          and node.name == "_put_latest")
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == "ZorvexLive")
        listen = next(node for node in cls.body
                      if isinstance(node, ast.AsyncFunctionDef)
                      and node.name == "_listen_audio")
        factory = ast.parse("def factory(self):\n    pass\n").body[0]
        factory.body = [node for node in listen.body
                        if isinstance(node, ast.FunctionDef)
                        and node.name in ("enqueue", "accept_interruption")]
        factory.body.append(ast.Return(value=ast.Name(
            id="accept_interruption", ctx=ast.Load())))
        namespace = {"asyncio": asyncio, "time": time}
        module = ast.fix_missing_locations(ast.Module(
            body=[put_latest, factory], type_ignores=[]))
        exec(compile(module, str(path), "exec"), namespace)

        queue = asyncio.Queue(maxsize=16)
        for _ in range(queue.maxsize):
            queue.put_nowait({"data": b"older microphone audio"})
        interrupted = []
        app = SimpleNamespace(
            out_queue=queue,
            interrupt=lambda: interrupted.append(True),
            _stall_limit=lambda: 6.0,
        )
        gate = BargeInGate()
        onset = [bytes([index]) * 640 for index in range(39)]
        for chunk in onset[:-1]:
            self.assertIsNone(gate.feed(chunk, True, 0.768))
        accepted = gate.feed(onset[-1], True, 0.768)
        self.assertEqual(accepted, onset)
        namespace["factory"](app)(accepted)

        queued = [queue.get_nowait() for _ in range(queue.qsize())]
        self.assertEqual(interrupted, [True])
        self.assertEqual(len(queued), queue.maxsize)
        self.assertEqual(queued[-1], {
            "data": b"".join(onset), "mime_type": "audio/pcm"})
        self.assertEqual(sum(len(item["data"]) for item in queued
                             if item.get("mime_type") == "audio/pcm"), 39 * 640)


if __name__ == "__main__":
    unittest.main()
