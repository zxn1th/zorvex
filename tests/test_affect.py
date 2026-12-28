"""Exercise acoustic cues with generated waves, without labeling real emotions."""
from dataclasses import asdict

import numpy as np
import pytest

from core.affect import AffectHint, estimate_affect


_RATE = 16_000


def _tone(hz, amplitude, seconds, rate=_RATE):
    timeline = np.arange(round(seconds * rate)) / rate
    signal = amplitude * np.sin(2 * np.pi * hz * timeline)
    return (signal * 32767).astype("<i2").tobytes()


def _quiet(seconds, rate=_RATE):
    return bytes(round(seconds * rate) * 2)


def _phrases(amplitude, rate=_RATE):
    return (_tone(164, amplitude, 0.54, rate) + _quiet(0.22, rate)
            + _tone(172, amplitude, 0.56, rate))


@pytest.mark.parametrize("amplitude, label", [(0.022, "low-energy"), (0.10, "calm"), (0.33, "raised")])
def test_modest_hints_follow_synthetic_energy_patterns(amplitude, label):
    hint = estimate_affect(_phrases(amplitude))
    assert isinstance(hint, AffectHint)
    assert hint.kind == label
    assert 0.40 <= hint.confidence <= 0.70
    assert asdict(hint) == {"kind": label, "confidence": hint.confidence}


def test_repeated_short_pauses_and_pitch_changes_give_hurried_hint():
    pcm = _quiet(0.06).join(_tone(pitch, 0.10, 0.22) for pitch in [145, 215, 160, 236, 185, 205])
    hint = estimate_affect(pcm)
    assert hint is not None and hint.kind == "hurried"
    assert 0.40 <= hint.confidence <= 0.70


@pytest.mark.parametrize("rate", [8000, 24_000, 48_000])
def test_sample_rates_preserve_a_stable_synthetic_pattern(rate):
    assert estimate_affect(_phrases(0.10, rate), rate).kind == "calm"


def test_silence_short_audio_white_noise_and_steady_tone_are_unclassified():
    rng = np.random.default_rng(296)
    noise = rng.integers(-9000, 9000, size=_RATE * 3, dtype=np.int16).astype("<i2").tobytes()
    assert estimate_affect(_quiet(1)) is None
    assert estimate_affect(_tone(200, 0.25, 0.26)) is None
    assert estimate_affect(noise) is None
    assert estimate_affect(_quiet(0.2) + _tone(200, 0.25, 1) + _quiet(0.2)) is None
    assert estimate_affect(_phrases(0.10), 4000) is None


def test_only_recent_complete_pcm_samples_affect_result():
    phrases = _phrases(0.10)
    tail = bytes(round(3.5 * _RATE) * 2 - len(phrases)) + phrases
    old_pcm = _phrases(0.33) * 20
    expected = estimate_affect(tail)
    assert expected is not None and expected.kind == "calm"
    assert estimate_affect(old_pcm + tail + b"x") == expected
