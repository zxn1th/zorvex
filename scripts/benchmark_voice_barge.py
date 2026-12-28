"""Offline interruption fixtures for the voice benchmark."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from core import audio
from core.barge_in import BargeInGate
from core.echo import EchoGuard


_MIC_RATE = 16_000
_SPEAKER_RATE = 24_000
_FRAME_MS = 20
_DAC_LEAD_MS = 10
_WARMUP_BLOCKS = 20
_OBSERVATION_BLOCKS = 56


@dataclass(frozen=True)
class _Fixture:
    name: str
    expects_stop: bool
    voice_blocks: int = 0
    distorted_echo: bool = False


_FIXTURES = (
    _Fixture("echo_only", False),
    _Fixture("distorted_echo_only", False, distorted_echo=True),
    _Fixture("short_acknowledgment", False, voice_blocks=19),
    _Fixture("short_intended_interrupt", True, voice_blocks=14),
    _Fixture("sustained_interrupt", True, voice_blocks=48),
    _Fixture("sustained_interrupt_with_distorted_echo", True, voice_blocks=48, distorted_echo=True),
)


def _tone(frequency_hz, rate, amplitude):
    seconds = np.arange(rate * _FRAME_MS // 1000) / rate
    return amplitude * np.sin(2 * np.pi * frequency_hz * seconds)


def _level(samples):
    # Match the desktop PCM level scale without importing the application.
    rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
    return min(1.0, max(0.0, (rms - 60.0) / 2540.0))


async def _run_fixture(fixture, *, tolerate_acknowledgments=False):
    generation = audio.PlaybackGeneration()
    speaker = _tone(500, _SPEAKER_RATE, 5000).astype("<i2")
    speaker_pcm = speaker.tobytes()
    normal_room = _tone(500, _MIC_RATE, 2500)
    distortion = _tone(1000, _MIC_RATE, 1250) if fixture.distorted_echo else 0.0
    echo = normal_room + distortion
    near_end = _tone(2200, _MIC_RATE, 5000)
    buffer = audio.SpeakerBuffer(_SPEAKER_RATE, generation, len(speaker), prebuffer=.18)
    reserve_blocks = round(buffer.prebuffer_seconds * 1000 / _FRAME_MS)
    if not buffer.append(generation.value, speaker_pcm * reserve_blocks, b""):
        raise RuntimeError("The initial speaker reserve exceeded its buffer")
    detector = EchoGuard()
    gate = BargeInGate()
    reference_ms = _WARMUP_BLOCKS * _FRAME_MS
    detector_ms = decision_ms = stop_ms = retained_onset_ms = None
    required_s = detector.required_duration_s
    callback_ms = 0
    holding = suppressed = False
    recognizer_calls = 0
    tolerance = None
    if tolerate_acknowledgments:
        from core.interruption_tolerance import InterruptionTolerance

        async def recognize(pcm, sample_rate):
            nonlocal recognizer_calls
            if not pcm or sample_rate != _MIC_RATE:
                raise ValueError("The interruption fixture received invalid recognition audio")
            recognizer_calls += 1
            return "yeah" if fixture.name == "short_acknowledgment" else "stop now"

        tolerance = InterruptionTolerance(recognize)

    def render():
        output = bytearray(speaker.nbytes)
        timing = SimpleNamespace(currentTime=callback_ms / 1000,
                                 outputBufferDacTime=(callback_ms + _DAC_LEAD_MS) / 1000)
        buffer.callback(output, len(speaker), timing, None)
        return np.frombuffer(output, dtype="<i2")

    # Use a fixed clock for the real callback with no PortAudio device.
    with patch.object(audio, "time", SimpleNamespace(monotonic=lambda: callback_ms / 1000)):
        try:
            for block in range(_WARMUP_BLOCKS + _OBSERVATION_BLOCKS):
                callback_ms = block * _FRAME_MS
                output = render()
                if not output.any():
                    raise RuntimeError("The simulated speaker stopped before the detector fired")
                detector.note_output(output, _SPEAKER_RATE, _level(output),
                                     when=(callback_ms + _DAC_LEAD_MS) / 1000)
                if not buffer.append(generation.value, speaker_pcm, b""):
                    raise RuntimeError("The simulated speaker overflowed its buffer")
                voice_active = _WARMUP_BLOCKS <= block < _WARMUP_BLOCKS + fixture.voice_blocks
                samples = (echo + (near_end if voice_active else 0.0)).astype("<i2")
                pcm = samples.tobytes()
                frame_end_ms = callback_ms + _FRAME_MS
                now = frame_end_ms / 1000
                is_speech = detector.is_user_speech(
                    pcm, _MIC_RATE, _level(samples), when=now, playback_active=True)
                required_s = detector.required_duration_s
                if holding:
                    onset = tolerance.feed(pcm, is_speech, now)
                    if onset is None:
                        # Give the scripted recognizer a turn on the real loop without
                        # advancing the fixture's sample clock.
                        await asyncio.sleep(0)
                        onset = tolerance.poll(now)
                    if onset == []:
                        holding = False
                        suppressed = True
                        gate.reset()
                else:
                    onset = gate.feed(pcm, is_speech, required_s, _MIC_RATE)
                    if onset:
                        detector_ms = frame_end_ms - reference_ms
                        if tolerance is not None and tolerance.start(onset, now):
                            holding = True
                            continue
                if not onset:
                    continue
                decision_ms = frame_end_ms - reference_ms
                retained_onset_ms = sum(len(frame) for frame in onset) * 1000 // (_MIC_RATE * 2)
                generation.advance()
                callback_ms = frame_end_ms
                if render().any():
                    raise RuntimeError("The speaker callback kept rendering invalidated playback")
                stop_ms = callback_ms + _DAC_LEAD_MS - reference_ms
                break
        finally:
            if tolerance is not None:
                await tolerance.close()

    stopped = stop_ms is not None
    report = {
        "fixture": fixture.name,
        "measurement": "synthetic",
        "expected_stop": fixture.expects_stop,
        "stopped": stopped,
        "false_interrupt": stopped and not fixture.expects_stop,
        "missed_interrupt": fixture.expects_stop and not stopped,
        "stimulus_duration_ms": fixture.voice_blocks * _FRAME_MS,
        "required_evidence_ms": round(required_s * 1000),
        "retained_onset_ms": retained_onset_ms,
        "stimulus_to_detector_decision_ms": detector_ms,
        "stimulus_to_simulated_stop_ms": stop_ms,
        "decision_to_simulated_stop_ms": (
            stop_ms - decision_ms if stop_ms is not None and decision_ms is not None else None),
    }
    if tolerate_acknowledgments:
        report.update(
            acknowledgment_suppressed=suppressed,
            scripted_recognizer_calls=recognizer_calls,
            stimulus_to_interrupt_decision_ms=decision_ms,
            added_interrupt_decision_ms=(
                decision_ms - detector_ms if decision_ms is not None and detector_ms is not None else None),
        )
    return report


async def _run_fixtures(tolerate_acknowledgments):
    return [await _run_fixture(fixture, tolerate_acknowledgments=tolerate_acknowledgments)
            for fixture in _FIXTURES]


def collect_barge_in(*, tolerate_acknowledgments=False):
    """Measure the real echo gate and playback callback on synthetic PCM."""
    cases = asyncio.run(_run_fixtures(tolerate_acknowledgments))
    detection = (
        "Acknowledgment tolerance uses a scripted local recognizer returning one fixed response per fixture. "
        "The playback generation advances at the interrupt decision and the real SpeakerBuffer callback "
        if tolerate_acknowledgments else
        "The playback generation advances at detection and the real SpeakerBuffer callback "
    )
    return {
        "measurement": "synthetic",
        "method": (
            "EchoGuard and BargeInGate process synthetic tone mixtures after echo warmup. "
            "Speech intent is scripted and the tones contain no spoken words. "
            + detection +
            "renders its next block on a simulated DAC schedule. "
            "No hardware timing or room acoustics were measured."
        ),
        "frame_ms": _FRAME_MS,
        "simulated_dac_lead_ms": _DAC_LEAD_MS,
        "warmup_ms": _WARMUP_BLOCKS * _FRAME_MS,
        "observation_ms": _OBSERVATION_BLOCKS * _FRAME_MS,
        "false_interrupts": sum(case["false_interrupt"] for case in cases),
        "missed_interrupts": sum(case["missed_interrupt"] for case in cases),
        "expected_non_interruptions": sum(not case["expected_stop"] for case in cases),
        "expected_interruptions": sum(case["expected_stop"] for case in cases),
        "cases": cases,
    }
