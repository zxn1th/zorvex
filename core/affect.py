"""Bounded acoustic cues for optional, uncertain speech delivery hints."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AffectHint:
    kind: str
    confidence: float


_FRAME_MS = 20
_MAX_FRAMES = 175
_MIN_FRAMES = 25
_MAX_PITCH_WINDOWS = 12


def _pitch(signal, rate, np):
    """Estimate rough periodicity from a short, centered audio window."""
    stride = max(1, rate // 8000)
    signal = signal[::stride] - signal[::stride].mean()
    low = max(2, rate // stride // 420)
    high = min(signal.size - 2, rate // stride // 80)
    correlation = np.correlate(signal, signal, mode="full")[signal.size - 1:]
    if correlation[0] <= 1e-9:
        return None
    scores = correlation / correlation[0]
    lags = np.flatnonzero(
        (scores[low:high + 1] > scores[low - 1:high])
        & (scores[low:high + 1] >= scores[low + 1:high + 2])) + low
    if not lags.size:
        return None
    best = float(scores[lags].max())
    if best < 0.48:
        return None
    lag = next(lag for lag in lags if scores[lag] >= max(0.48, best * 0.88))
    return rate / (stride * int(lag))


def estimate_affect(pcm: bytes, sample_rate: int = 16_000) -> AffectHint | None:
    """Classify a recent PCM16 speech pattern without retaining input or state."""
    if (not isinstance(sample_rate, int) or isinstance(sample_rate, bool)
            or not 8000 <= sample_rate <= 48_000):
        return None
    samples = len(pcm) // 2
    frame_samples = sample_rate * _FRAME_MS // 1000
    count = min(_MAX_FRAMES, samples // frame_samples)
    if count < _MIN_FRAMES:
        return None

    import numpy as np

    sample_count = count * frame_samples
    recent = np.frombuffer(pcm, dtype="<i2", count=sample_count, offset=(samples - sample_count) * 2)
    frames = recent.astype(np.float32).reshape(count, frame_samples) / 32768
    rms = np.sqrt(np.mean((frames - frames.mean(axis=1, keepdims=True)) ** 2, axis=1))
    floor, peak = np.percentile(rms, [20, 90])
    if peak < 0.006:
        return None
    voiced = rms >= max(0.004, min(floor * 2.2, peak * 0.40))
    voiced_frames = np.flatnonzero(voiced)
    if voiced_frames.size < 16:
        return None

    # Prefer windows with continuous voicing and reject unpitched noise.
    centers = np.flatnonzero(voiced[:-1] & voiced[1:])
    if not centers.size:
        return None
    picks = np.linspace(0, centers.size - 1, min(centers.size, _MAX_PITCH_WINDOWS), dtype=int)
    pitches = [
        pitch for index in centers[picks]
        if (pitch := _pitch(frames[index:index + 2].reshape(-1), sample_rate, np)) is not None
    ]
    if len(pitches) < 4 or len(pitches) * 2 < len(picks):
        return None
    pitch_low, pitch_mid, pitch_high = np.percentile(pitches, [10, 50, 90])
    pitch_variation = (pitch_high - pitch_low) / pitch_mid
    energy = float(np.median(rms[voiced]))
    energy_low, energy_high = np.percentile(rms[voiced], [10, 90])
    voiced_span = voiced_frames[-1] - voiced_frames[0] + 1
    if (voiced_frames.size == voiced_span and pitch_variation < 0.03
            and energy_high - energy_low < energy * 0.10):
        # A steady tonal source has neither speech pauses nor changes in delivery.
        return None

    gaps = np.diff(voiced_frames) - 1
    pauses = gaps[gaps >= 3]
    short_pauses = int(np.count_nonzero(pauses <= 13))
    span = voiced_span * _FRAME_MS / 1000
    onset_rate = (1 + short_pauses) / span
    pause_share = float(pauses.sum() / voiced_span)
    evidence = len(pitches) / len(picks)

    if energy >= 0.18:
        return AffectHint("raised", round(min(0.70, 0.49 + 0.08 * evidence + energy * 0.3), 2))
    if energy < 0.025:
        return AffectHint("low-energy", round(0.46 + 0.12 * evidence, 2))
    if (short_pauses >= 2 and onset_rate >= 2.6 and pause_share < 0.40
            and (pitch_variation >= 0.06 or onset_rate >= 3.4)):
        return AffectHint("hurried", round(min(0.69, 0.47 + 0.11 * evidence + pitch_variation * 0.25), 2))
    return AffectHint("calm", round(0.42 + 0.13 * evidence, 2))
