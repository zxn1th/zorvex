import asyncio
import os
import sys
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from providers import audio, tts_piper


VOICE = "en_US-ryan-medium"


def _install_download_stub(monkeypatch, tmp_path, transfer):
    monkeypatch.setattr(tts_piper, "_VOICE_DIR", tmp_path)
    monkeypatch.setitem(sys.modules, "piper.download_voices", SimpleNamespace(download_voice=transfer))


def _write_voice(folder, voice, model=b"complete model"):
    (folder / f"{voice}.onnx").write_bytes(model)
    (folder / f"{voice}.onnx.json").write_text("{}", encoding="utf-8")


def test_piper_retries_interrupted_download_and_shares_the_completed_pair(monkeypatch, tmp_path):
    calls = []

    def transfer(voice, folder):
        calls.append(voice)
        if len(calls) == 1:
            (folder / f"{voice}.onnx").write_bytes(b"partial model")
            raise OSError("simulated transfer interrupted")
        _write_voice(folder, voice)

    _install_download_stub(monkeypatch, tmp_path, transfer)
    with pytest.raises(OSError, match="transfer interrupted"):
        tts_piper.download(VOICE)
    assert not list(tmp_path.iterdir())
    assert tts_piper.installed() == []

    with ThreadPoolExecutor(max_workers=4) as workers:
        paths = list(workers.map(tts_piper.download, [VOICE] * 4))
    assert calls == [VOICE, VOICE]
    assert paths == [tmp_path / f"{VOICE}.onnx"] * 4
    assert paths[0].read_bytes() == b"complete model"
    assert tts_piper.installed() == [VOICE]
    assert not list(tmp_path.glob(".piper-*"))


def test_piper_keeps_incomplete_existing_assets_and_reports_the_conflict(monkeypatch, tmp_path):
    _install_download_stub(monkeypatch, tmp_path, lambda voice, folder: _write_voice(folder, voice))
    path = tmp_path / f"{VOICE}.onnx"
    path.write_bytes(b"existing local model")

    results = []
    tts_piper.prepare({"voice": VOICE}, lambda status, message: results.append((status, message)))
    assert results[-1][0] is False
    assert "restore the matching voice pair" in results[-1][1]
    assert path.read_bytes() == b"existing local model"
    assert not path.with_suffix(".onnx.json").exists()
    assert not list(tmp_path.glob(".piper-*"))


def test_cached_piper_voice_is_available_during_another_cold_load(monkeypatch, tmp_path):
    cold_voice = "hi_IN-rohan-medium"
    cached = object()
    started, release = threading.Event(), threading.Event()

    def transfer(voice, folder):
        started.set()
        assert release.wait(2.0)
        _write_voice(folder, voice)

    _install_download_stub(monkeypatch, tmp_path, transfer)
    monkeypatch.setattr(tts_piper, "_voices", OrderedDict([(VOICE, cached)]))
    monkeypatch.setitem(sys.modules, "piper", SimpleNamespace(
        PiperVoice=SimpleNamespace(load=lambda path: path.stem),
    ))
    provider = tts_piper.PiperTTS({"voice": VOICE})
    with ThreadPoolExecutor(max_workers=2) as workers:
        cold = workers.submit(provider._load, cold_voice)
        try:
            assert started.wait(1.0)
            assert workers.submit(provider._load, VOICE).result(timeout=1.0) is cached
        finally:
            release.set()
        assert cold.result(timeout=1.0) == cold_voice


def _chunk(rate=16_000, *, sample_channels=1, samples=None, pcm=None):
    if samples is None:
        time_axis = np.arange(rate // 20) / rate
        samples = (0.8 * np.sin(2 * np.pi * 400 * time_axis)).astype(np.float32)
    if pcm is None:
        pcm = audio.to_pcm16(samples)
    return SimpleNamespace(sample_rate=rate, sample_width=2, sample_channels=sample_channels,
                           audio_float_array=samples, audio_int16_bytes=pcm)


def _stub_provider(monkeypatch, synthesize, *, speed=1.0):
    monkeypatch.setitem(sys.modules, "piper", SimpleNamespace(SynthesisConfig=SimpleNamespace))
    provider = tts_piper.PiperTTS({"voice": VOICE, "speed": speed})
    model = SimpleNamespace(config=SimpleNamespace(sample_rate=16_000), synthesize=synthesize)
    monkeypatch.setattr(provider, "_load", lambda _: model)
    return provider


def test_piper_converts_native_rate_and_passes_speed_as_model_length_scale(monkeypatch):
    expected = _chunk()
    seen = []
    event_thread = threading.get_ident()

    def synthesize(text, cfg):
        seen.append((text, cfg.length_scale, threading.get_ident()))
        yield expected

    provider = _stub_provider(monkeypatch, synthesize, speed=0.8)
    english = "Version 2.4 is ready. "
    hindi = "आपकी प्रणाली तैयार है।"
    reply = english + hindi * 24

    async def run():
        return [piece async for piece in provider.speak(reply, language="hi")]

    pieces = asyncio.run(run())
    assert [text for text, _, _ in seen] == [english.strip(), *([hindi] * 24)]
    assert all(scale == 1.25 and thread_id != event_thread for _, scale, thread_id in seen)
    assert pieces == [audio.resample(expected.audio_int16_bytes, 16_000, 24_000)] * len(seen)
    assert all(len(piece) == 2_400 for piece in pieces)


@pytest.mark.parametrize(("chunk", "error"), [
    (_chunk(22_050), "chunk format"),
    (_chunk(sample_channels=2), "chunk format"),
    (_chunk(samples=np.array([np.nan]), pcm=b"\x00\x00"), "non-finite"),
    (_chunk(samples=np.array([np.inf]), pcm=b"\x00\x00"), "non-finite"),
    (_chunk(samples=np.array([0.2]), pcm=b"\x00"), "incomplete PCM16 frame"),
])
def test_piper_rejects_malformed_audio_before_playback(monkeypatch, chunk, error):
    provider = _stub_provider(monkeypatch, lambda *_: iter([chunk]))

    async def run():
        return [piece async for piece in provider.speak("Test speech.")]

    with pytest.raises(ValueError, match=error):
        asyncio.run(run())


def test_piper_cancellation_discards_inflight_synthesis_and_accepts_a_new_request(monkeypatch):
    started, release = threading.Event(), threading.Event()

    def synthesize(text, _):
        if text == "Interrupt me.":
            started.set()
            assert release.wait(2.0)
        yield _chunk()

    provider = _stub_provider(monkeypatch, synthesize)

    async def run():
        pending = provider.speak("Interrupt me.")
        first = asyncio.create_task(anext(pending))
        try:
            assert await asyncio.to_thread(started.wait, 1.0)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            newer = [piece async for piece in provider.speak("New request.")]
            assert len(newer) == 1
            with pytest.raises(StopAsyncIteration):
                await anext(pending)
        finally:
            release.set()
            await pending.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(("voice", "text", "language"), [
    (VOICE, "Systems online. Version 2.4 is ready.", "en"),
    ("hi_IN-rohan-medium", "नमस्ते। आपकी प्रणाली तैयार है।", "hi"),
    ("hi_IN-rohan-medium", "नमस्ते, the dashboard is ready। आज 27 तारीख है।", "hi"),
])
def test_installed_piper_voice_synthesizes_reference_speech(monkeypatch, voice, text, language):
    pytest.importorskip("piper")
    if folder := os.getenv("ZORVEX_PIPER_TEST_VOICES"):
        monkeypatch.setattr(tts_piper, "_VOICE_DIR", Path(folder))
    if voice not in tts_piper.installed():
        pytest.skip(f"Optional Piper reference voice {voice} is absent")
    provider = tts_piper.PiperTTS({"voice": VOICE, "follow_language": True})

    async def run():
        return [piece async for piece in provider.speak(text, language=language)]

    pieces = asyncio.run(run())
    samples = audio.to_float32(b"".join(pieces))
    assert provider.last_voice == voice
    assert len(samples) >= audio.SPEAKER_RATE // 4
    assert all(0 < len(piece) <= 2_400 and len(piece) % 2 == 0 for piece in pieces)
    assert np.isfinite(samples).all()
    assert np.sqrt(np.mean(samples**2)) > 0.005
    assert np.mean(np.abs(samples) >= 32767 / 32768) < 0.001
