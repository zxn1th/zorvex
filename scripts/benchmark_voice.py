"""Replay annotated voice fixtures through the pipeline with offline fake providers.

Even supplied WAVs have synthetic timings. No microphone, speaker, hosted
service or installed speech model is used.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
from unittest.mock import patch
import wave
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

import numpy as np

from providers import audio, engine_pipeline
from scripts.benchmark_voice_barge import collect_barge_in


FRAME_MS = 20
BYTES_PER_MS = audio.MIC_RATE * audio.SAMPLE_WIDTH // 1000
FRAME_BYTES = FRAME_MS * BYTES_PER_MS
TAIL_MS = 1800
LLM_MS = 45
TTS_MS = 35


@dataclass(frozen=True)
class Fixture:
    name: str
    pcm: bytes
    speech_end_ms: int | None
    input_kind: str = "generated"


def _silence(ms: int) -> bytes:
    return bytes(ms * BYTES_PER_MS)


def _speech(ms: int, *, taper: bool = False) -> bytes:
    count = ms * audio.MIC_RATE // 1000
    time = np.arange(count) / audio.MIC_RATE
    envelope = np.ones(count)
    if taper:
        width = min(count, audio.MIC_RATE // 5)
        envelope[-width:] = np.linspace(1.0, 0.12, width)
    return audio.to_pcm16(envelope * (0.15 * np.sin(2 * np.pi * 175 * time)
                                     + 0.06 * np.sin(2 * np.pi * 350 * time)))


def default_fixtures() -> tuple[Fixture, ...]:
    return (
        Fixture("complete_request", _silence(200) + _speech(600, taper=True), 800),
        Fixture("thinking_pause", _silence(200) + _speech(600) + _silence(860)
                + _speech(460, taper=True), 2120),
        Fixture("brief_noise", _silence(200) + _speech(100), None),
    )


def read_wav(path: Path, speech_end_ms: int, *, name: str) -> Fixture:
    with wave.open(str(path), "rb") as recording:
        if (recording.getnchannels(), recording.getsampwidth(),
                recording.getframerate()) != (1, audio.SAMPLE_WIDTH, audio.MIC_RATE):
            raise ValueError("WAV must be 16 kHz mono PCM16")
        frames = recording.getnframes()
        if not 0 < frames <= audio.MIC_RATE * 120:
            raise ValueError("WAV must contain up to 120 seconds of audio")
        pcm = recording.readframes(frames)
    if len(pcm) != frames * audio.SAMPLE_WIDTH:
        raise ValueError("WAV ends before the declared frame count")
    if not 0 < speech_end_ms * BYTES_PER_MS <= len(pcm):
        raise ValueError("speech-end annotation must be inside the WAV")
    return Fixture(name, pcm, speech_end_ms, "supplied WAV")


class FixtureClock:
    def __init__(self):
        self.ms = 0.0
        self._endpoint = False
        self._advance = asyncio.Event()

    def monotonic(self) -> float:
        return self.ms / 1000

    def capture(self, ms: float) -> None:
        self.ms = ms
        self._endpoint = False
        self._advance.set()
        self._advance = asyncio.Event()

    def endpoint(self) -> None:
        self._endpoint = True
        self._advance.set()

    async def decode_during_capture(self, cost_ms: float) -> None:
        ready = self.ms + cost_ms
        while self.ms < ready and not self._endpoint:
            await self._advance.wait()
        self.ms = max(self.ms, ready)


class FakeSTT:
    caps = {}

    def __init__(self, clock):
        self.clock = clock

    @staticmethod
    def cost_ms(pcm, sample_rate):
        duration_ms = len(pcm) * 1000 / (sample_rate * audio.SAMPLE_WIDTH)
        return 30 + duration_ms / 10

    async def transcribe(self, pcm, sample_rate):
        self.clock.ms += self.cost_ms(pcm, sample_rate)
        return "Fixture request."


class FakeRollingSTT(FakeSTT):
    caps = {"partial": True}
    partial_enabled = True

    def __init__(self, clock):
        super().__init__(clock)
        self.decoder = asyncio.Lock()

    async def transcribe(self, pcm, sample_rate):
        async with self.decoder:
            return await super().transcribe(pcm, sample_rate)

    async def transcribe_rolling(self, pcm, sample_rate):
        async with self.decoder:
            await self.clock.decode_during_capture(self.cost_ms(pcm, sample_rate))
            return "Fixture request."


class FakeLLM:
    caps = {}

    def __init__(self, clock):
        self.clock = clock

    async def chat(self, messages, tools=None):
        self.clock.ms += LLM_MS
        yield {"text": "Understood."}


class FakeTTS:
    caps = {}

    def __init__(self, clock):
        self.clock = clock

    async def speak(self, text, voice=""):
        # Let the producer finish its one-event stream before accounting for
        # synthesis on the shared fixture clock.
        await asyncio.sleep(0)
        self.clock.ms += TTS_MS
        yield b"\x01\x00" * (audio.SPEAKER_RATE * FRAME_MS // 1000)


class ObservedPipeline(engine_pipeline.PipelineEngine):
    """Read the pipeline's endpoint and timing results without a runtime flag."""

    def __init__(self, clock, *, adaptive_endpointing=False, rolling_recognition=False):
        recognizer = FakeRollingSTT(clock) if rolling_recognition else FakeSTT(clock)
        super().__init__(FakeLLM(clock), recognizer, FakeTTS(clock))
        self.endpoint = False
        self.stage_ms = {}
        if adaptive_endpointing:
            self.configure_endpointing(adaptive=True)
        self.set_automatic_turns(True)

    def _flush_microphone_background(self):
        if self._mic and not self._closed:
            self.endpoint = True
        super()._flush_microphone_background()

    def _print_timing(self):
        self.stage_ms = {
            key: round(self._timing[key] * 1000, 3)
            for key in ("stt", "llm", "llm_first", "tts", "tts_first")
            if self._timing.get(key) is not None
        }
        self._timing = {}


async def _read_turn(receiver, clock) -> float:
    first = None
    async for event in receiver:
        if event.data and first is None:
            first = clock.ms
        if event.server_content and event.server_content.turn_complete:
            if first is None:
                raise RuntimeError("fake pipeline completed before emitting PCM")
            return first
    raise RuntimeError("fake pipeline closed before ending its turn")


async def _run_fixture(fixture: Fixture, *, adaptive_endpointing: bool,
                       rolling_recognition: bool) -> dict:
    clock = FixtureClock()
    engine = ObservedPipeline(clock, adaptive_endpointing=adaptive_endpointing,
                              rolling_recognition=rolling_recognition)
    receiver = engine.receive()
    pcm = fixture.pcm + _silence(TAIL_MS)
    endpoints = []
    # Keep real asyncio time for timeouts. Only the pipeline's stage clock is
    # replaced. Completing one fake reply at a time isolates service costs.
    with patch.object(engine_pipeline, "time", clock):
        try:
            for offset in range(0, len(pcm), FRAME_BYTES):
                frame = pcm[offset:offset + FRAME_BYTES]
                endpoint_ms = (offset + len(frame)) / BYTES_PER_MS
                clock.capture(endpoint_ms)
                await engine.send_realtime_input(audio={"data": frame})
                if not engine.endpoint:
                    if rolling_recognition:
                        await asyncio.sleep(0)
                    continue
                engine.endpoint = False
                clock.endpoint()
                first_audio = await asyncio.wait_for(_read_turn(receiver, clock), timeout=5)
                endpoints.append({
                    "endpoint_at_ms": round(endpoint_ms, 3),
                    "endpoint_to_first_audio_ms": round(first_audio - endpoint_ms, 3),
                    "pipeline_stages_ms": engine.stage_ms,
                })
        finally:
            await receiver.aclose()
            await engine.close()

    speech_end = fixture.speech_end_ms
    early_count = sum(speech_end is not None and event["endpoint_at_ms"] < speech_end
                      for event in endpoints)
    final = endpoints[early_count] if speech_end is not None and early_count < len(endpoints) else None
    end_to_endpoint = round(final["endpoint_at_ms"] - speech_end, 3) if final else None
    first_audio = final["endpoint_to_first_audio_ms"] if final else None
    return {
        "evidence": "synthetic",
        "name": fixture.name,
        "input": fixture.input_kind,
        "input_sha256": hashlib.sha256(fixture.pcm).hexdigest(),
        "expected_speech_end_ms": speech_end,
        "endpoints": endpoints,
        "false_cutoffs": early_count,
        "false_endpoints": len(endpoints) - early_count - int(final is not None),
        "missed_endpoint": speech_end is not None and final is None,
        "end_of_speech_to_endpoint_ms": end_to_endpoint,
        "endpoint_to_first_audio_ms": first_audio,
        "end_of_speech_to_first_audio_ms": (
            round(end_to_endpoint + first_audio, 3) if final else None),
    }


async def _run_fixtures(fixtures, *, adaptive_endpointing, rolling_recognition):
    return [await _run_fixture(fixture, adaptive_endpointing=adaptive_endpointing,
                               rolling_recognition=rolling_recognition)
            for fixture in fixtures]


def benchmark(fixtures: tuple[Fixture, ...] | None = None, *, baseline: dict | None = None,
              adaptive_endpointing: bool = False, rolling_recognition: bool = False,
              tolerate_acknowledgments: bool = False) -> dict:
    turns = asyncio.run(_run_fixtures(default_fixtures() if fixtures is None else fixtures,
                                     adaptive_endpointing=adaptive_endpointing,
                                     rolling_recognition=rolling_recognition))
    reference = {row["name"]: row for row in (baseline["turns"] if baseline is not None else turns)}
    for turn in turns:
        previous = reference.get(turn["name"])
        matching_input = previous and all(previous.get(key) == turn[key]
                                          for key in ("input_sha256", "expected_speech_end_ms"))
        before = previous.get("end_of_speech_to_first_audio_ms") if matching_input else None
        after = turn["end_of_speech_to_first_audio_ms"]
        turn["added_latency_ms"] = (
            round(after - before, 3) if before is not None and after is not None else None)
    return {
        "evidence": "synthetic",
        **({"endpointing": "adaptive"} if adaptive_endpointing else {}),
        **({"recognition": "rolling with identical PCM reuse"} if rolling_recognition else {}),
        "method": (
            "PipelineEngine with annotated PCM input, a sample clock, and fake providers. "
            "First audio is the first nonempty PCM event from receive()."),
        "capture_frame_ms": FRAME_MS,
        "trailing_silence_added_ms": TAIL_MS,
        "fake_provider_cost_ms": {
            "stt": "30 + 0.1 * input duration in milliseconds",
            "llm": LLM_MS,
            "first_tts_chunk": TTS_MS,
        },
        "added_latency_reference": "supplied baseline" if baseline is not None else "same run",
        "turns": turns,
        "barge_in": collect_barge_in(tolerate_acknowledgments=tolerate_acknowledgments),
    }


def main(argv=None) -> int:
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "benchmarks" / f"voice-{today}.json")
    parser.add_argument("--baseline", type=Path, help="Compare against a previous report with matching fixtures")
    parser.add_argument("--adaptive-endpointing", action="store_true",
                        help="Evaluate the opt-in acoustic pipeline endpointing")
    parser.add_argument("--rolling-recognition", action="store_true",
                        help="Evaluate an opt-in local decoder starting during capture")
    parser.add_argument("--tolerate-acknowledgments", action="store_true",
                        help="Compare barge-in with the opt-in acknowledgment detector")
    parser.add_argument("--wav", action="append", type=Path, default=[],
                        help="Replay a supplied PCM16 WAV instead of the generated scenarios (repeatable)")
    parser.add_argument("--speech-end-ms", action="append", type=int, default=[],
                        help="Annotate the last intended speech sample in each supplied WAV (repeatable)")
    args = parser.parse_args(argv)
    if len(args.wav) != len(args.speech_end_ms):
        parser.error("supply one --speech-end-ms for each --wav")
    try:
        fixtures = tuple(read_wav(path, end, name=f"wav_{index}")
                         for index, (path, end) in enumerate(zip(args.wav, args.speech_end_ms), 1))
        baseline = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline else None
        report = benchmark(fixtures or None, baseline=baseline,
                           adaptive_endpointing=args.adaptive_endpointing,
                           rolling_recognition=args.rolling_recognition,
                           tolerate_acknowledgments=args.tolerate_acknowledgments)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except (OSError, EOFError, wave.Error, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
