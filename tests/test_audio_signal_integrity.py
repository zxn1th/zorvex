"""Deterministic speech PCM checks without a microphone or provider request."""
import asyncio
import base64
import io
from types import SimpleNamespace
import wave

import numpy as np
import pytest

from providers import audio
from providers.engine_pipeline import PipelineEngine


@pytest.mark.parametrize('source_rate, output_rate', [
    (48_000, 16_000), (44_100, 16_000), (24_000, 44_100), (24_000, 48_000), (24_000, 24_000),
])
def test_streaming_audio_matches_unsplit_stream_across_byte_boundaries(source_rate, output_rate):
    samples = np.rint(12_000 * np.sin(2 * np.pi * 440 * np.arange(source_rate) / source_rate))
    pcm = samples.astype('<i2').tobytes()
    resampler = audio.LinearPCM16Resampler(source_rate, output_rate)
    frames = [resampler.process(pcm[i:i + 967]) for i in range(0, len(pcm), 967)]
    frames.append(resampler.flush())
    assert all(len(frame) % 2 == 0 for frame in frames)
    assert sum(map(len, frames)) == output_rate * 2
    single_block = audio.LinearPCM16Resampler(source_rate, output_rate)
    assert b''.join(frames) == single_block.process(pcm) + single_block.flush()
    assert resampler.flush() == b''


def test_capture_resampling_rejects_out_of_band_aliases_without_losing_voice():
    source_rate = 48_000
    def output_rms(frequency):
        samples = 12_000 * np.sin(2 * np.pi * frequency * np.arange(source_rate) / source_rate)
        converter = audio.LinearPCM16Resampler(source_rate, 16_000)
        pcm = converter.process(samples.astype('<i2').tobytes())
        signal = np.frombuffer(pcm, dtype='<i2')[100:].astype(np.float32)
        return np.sqrt(np.mean(signal ** 2))

    voice = output_rms(440)
    assert 8_000 < voice < 9_000
    assert output_rms(9_000) / voice < 0.01
    assert output_rms(12_000) / voice < 0.01


def test_pcm_requantization_preserves_full_signed_range():
    pcm = np.array([-32768, -12345, -1, 0, 1, 12345, 32767], dtype='<i2').tobytes()
    assert audio.to_pcm16(audio.to_float32(pcm)) == pcm
    clipped = np.frombuffer(audio.to_pcm16([-np.inf, np.nan, np.inf]), dtype='<i2')
    assert list(clipped) == [-32768, 0, 32767]


def test_wav_uses_complete_frames_and_rejects_non_wav_bytes():
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as wav:
        wav.setparams((2, 4, audio.SPEAKER_RATE, 0, 'NONE', 'not compressed'))
        wav.writeframes(np.array([[-2**31, -2**31], [2**31 - 1, 2**31 - 1]], dtype='<i4').tobytes())
    truncated = buffer.getvalue()[:-1]
    assert audio.wav_to_pcm(truncated) == b'\x00\x80'
    assert audio.wav_to_pcm(b'invalid format metadata' + b'\xaa' * 50) == b''

    # Some streaming containers advertise a short RIFF size even though each
    # individual PCM chunk is complete.
    malformed_riff = bytearray(audio.to_wav(b'\x00\x80', audio.SPEAKER_RATE))
    malformed_riff[4:8] = (4).to_bytes(4, 'little')
    assert audio.wav_to_pcm(bytes(malformed_riff)) == b'\x00\x80'


def test_pipeline_keeps_split_pcm_aligned_and_isolates_truncated_sentences():
    async def scenario():
        pcm = np.array([14_300, -200, 1100], dtype='<i2').tobytes()

        class Voice:
            async def speak(self, text):
                if text == 'First.':
                    yield pcm[:1]
                    yield pcm[1:3]
                    yield pcm[3:] + b'\xff'
                else:
                    yield pcm

        engine = PipelineEngine(object(), tts=Voice())
        try:
            await engine._speak('First.')
            await engine._speak('Next.')
            received = [engine._queue.get_nowait().data for _ in range(engine._queue.qsize())]
            assert all(len(piece) % 2 == 0 for piece in received)
            assert b''.join(received) == pcm * 2
            assert engine._fallback_tts is None
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_pipeline_coalesces_tiny_fragments_before_the_voice_finishes():
    async def scenario():
        first_fragments, finish = asyncio.Event(), asyncio.Event()
        pcm = np.arange(1201, dtype='<i2').tobytes()

        class Voice:
            async def speak(self, text):
                for offset in range(0, len(pcm), 3):
                    yield pcm[offset:offset + 3]
                first_fragments.set()
                await finish.wait()

        engine = PipelineEngine(object(), tts=Voice())
        speech = asyncio.create_task(engine._speak('Test speech.'))
        try:
            await asyncio.wait_for(first_fragments.wait(), 1)
            frames = [engine._queue.get_nowait().data for _ in range(engine._queue.qsize())]
            assert list(map(len, frames)) == [960, 960]
            finish.set()
            await asyncio.wait_for(speech, 1)
            tail = engine._queue.get_nowait().data
            assert b''.join([*frames, tail]) == pcm
        finally:
            speech.cancel()
            await asyncio.gather(speech, return_exceptions=True)
            await engine.close()

    asyncio.run(scenario())


def test_pipeline_recognizer_gets_whole_samples_and_rejects_invalid_blob_data():
    async def scenario():
        received = []

        class Recognizer:
            async def transcribe(self, pcm, rate):
                received.append((pcm, rate))
                return ''

        engine = PipelineEngine(object(), stt=Recognizer())
        try:
            await engine.send_realtime_input(audio={'data': 12})
            await engine.send_realtime_input(audio={'data': 'garbage!'})
            await engine.send_realtime_input(audio=b'\x10')
            await engine.send_realtime_input(audio={'data': base64.b64encode(b'\xa0\x20').decode('ascii')})
            await engine.send_realtime_input(audio=SimpleNamespace(data=b'\xb0\xff'))
            await engine.flush_microphone()
            assert received == [(b'\x10\xa0\x20\xb0', audio.MIC_RATE)]
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_continuous_microphone_keeps_a_split_sample_across_automatic_turns():
    async def scenario():
        snapshot = []
        engine = PipelineEngine(object(), stt=object())
        engine.auto_turn = True

        async def end_turn(_):
            snapshot.append(engine._take_microphone())

        engine._watch_for_turn_end = end_turn
        try:
            await engine.send_realtime_input(audio=b'\x01\x02\x03')
            await engine.send_realtime_input(audio=b'\x04')
            assert snapshot == [b'\x01\x02', b'\x03\x04']
        finally:
            await engine.close()

    asyncio.run(scenario())


def test_transcription_fails_over_on_timeout_and_skips_cooling_keys(monkeypatch):
    from providers.speech_gemini import FailoverTranscribe, GeminiTranscribe

    calls = []

    async def slow_primary(**_):
        calls.append("primary")
        await asyncio.Event().wait()

    async def secondary(**_):
        calls.append("secondary")
        if calls.count("secondary") >= 3:
            raise RuntimeError("provider unavailable")
        if calls.count("secondary") == 2:
            return SimpleNamespace(candidates=[])
        segment = SimpleNamespace(text="Bonjour", language_code="fr")
        candidate = SimpleNamespace(content=SimpleNamespace(
            parts=[SimpleNamespace(audio_transcription=segment)]))
        return SimpleNamespace(candidates=[candidate])

    class Local:
        detected_language = "en"

        async def transcribe(self, *_):
            calls.append("local")
            return "Hello"

        async def warmup(self, _):
            calls.append("warmup")

    def cloud(generate_content):
        return GeminiTranscribe(SimpleNamespace(models=SimpleNamespace(
            generate_content=generate_content)))

    async def scenario():
        local = Local()
        recognizer = FailoverTranscribe([cloud(slow_primary), cloud(secondary), local])
        monkeypatch.setattr(recognizer, "_cloud_timeout_s", .01)
        await recognizer.warmup()
        pcm = b"\x00\x01" * 320

        assert await recognizer.transcribe(pcm) == "Bonjour"
        assert recognizer.detected_language == "fr"
        assert await recognizer.transcribe(pcm) == ""
        assert recognizer.detected_language == "fr"
        assert await recognizer.transcribe(pcm) == "Hello"
        assert recognizer.detected_language == "en"
        assert calls == ["primary", "secondary", "secondary", "secondary", "local"]
        await FailoverTranscribe([local]).warmup()
        assert calls[-1] == "warmup"

    asyncio.run(scenario())


def test_cancelling_transcription_does_not_send_audio_to_the_fallback():
    from providers.speech_gemini import FailoverTranscribe, GeminiTranscribe

    async def scenario():
        started = asyncio.Event()
        released = asyncio.Event()

        async def primary(**_):
            if started.is_set():
                return SimpleNamespace(candidates=[])
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                released.set()

        async def unexpected_fallback(**_):
            pytest.fail("A cancelled recording reached the fallback")

        def cloud(generate_content):
            return GeminiTranscribe(SimpleNamespace(models=SimpleNamespace(
                generate_content=generate_content)))

        recognizer = FailoverTranscribe([cloud(primary), cloud(unexpected_fallback)])
        pcm = b"\x00\x01" * 320
        task = asyncio.create_task(recognizer.transcribe(pcm))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert released.is_set()
        assert await recognizer.transcribe(pcm) == ""

    asyncio.run(scenario())


def test_gemini_cannot_attach_raw_partial_sample_to_container_audio():
    from providers.speech_gemini import GeminiTTS

    async def generate_content_stream(**_):
        async def fixtures():
            blobs = [SimpleNamespace(data=b'\x40', mime_type='audio/l16;rate=24000'),
                     SimpleNamespace(data=audio.to_wav(b'\x00\x80'), mime_type='audio/wav')]
            for blob in blobs:
                yield SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(
                    parts=[SimpleNamespace(inline_data=blob)]))])
        return fixtures()

    async def scenario():
        client = SimpleNamespace(models=SimpleNamespace(generate_content_stream=generate_content_stream))
        voice = GeminiTTS(client, 'Charon')
        with pytest.raises(RuntimeError, match='formats mid-sample'):
            assert [piece async for piece in voice.speak('Test speech.')] == []

    asyncio.run(scenario())


def test_elevenlabs_releases_whole_pcm_before_flagging_incomplete_tail(monkeypatch):
    from providers.tts_elevenlabs import ElevenLabsTTS, _PCM

    pcm = np.arange(1211, dtype='<i2').tobytes()

    async def fixtures(*_):
        yield pcm[:957]
        yield pcm[957:] + b'\xff'

    async def scenario():
        voice = ElevenLabsTTS({})
        monkeypatch.setattr(voice, '_stream_once', fixtures)
        received = []
        with pytest.raises(RuntimeError, match='incomplete PCM sample'):
            async for piece in voice._emit(None, 'Test speech.', _PCM):
                received.append(piece)
        assert all(len(piece) % 2 == 0 for piece in received)
        assert b''.join(received) == pcm

    asyncio.run(scenario())


def test_gemini_applies_stable_delivery_and_resamples_raw_stream():
    from google.genai import types
    from providers.speech_gemini import GeminiTTS

    received = []
    pcm = np.arange(750, dtype='<i2').tobytes()

    async def generate_content_stream(**kwargs):
        received.append(kwargs)

        async def fixtures():
            for fragment in (pcm[:341], pcm[341:]):
                blob = SimpleNamespace(data=fragment, mime_type='audio/l16;rate=16000;channels=1')
                yield SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(
                    parts=[SimpleNamespace(inline_data=blob)]))])

        return fixtures()

    async def scenario():
        client = SimpleNamespace(models=SimpleNamespace(generate_content_stream=generate_content_stream))
        voice = GeminiTTS(client, 'Charon')
        streamed = b''.join([piece async for piece in voice.speak('A steady voice.')])
        assert len(streamed) == 2250
        converter = audio.LinearPCM16Resampler(16_000, audio.SPEAKER_RATE)
        assert streamed == converter.process(pcm) + converter.flush()
        content = received[0]['contents']
        if 'speech_metadata' in types.Part.model_fields:
            assert content.text == 'A steady voice.'
            assert 'same vocal register' in content.speech_metadata.style
        else:
            assert content == 'A steady voice.'
        assert received[0]['config'].speech_config.voice_config.prebuilt_voice_config.voice_name == 'Charon'

    asyncio.run(scenario())


def test_elevenlabs_keeps_one_session_client_and_one_off_voice_does_not_change_default(monkeypatch):
    from providers.tts_elevenlabs import ElevenLabsTTS
    import httpx

    created, requests, closed = [], [], []

    class Client:
        def __init__(self, **_):
            created.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            closed.append(self)

    async def scenario():
        voice = ElevenLabsTTS({'api_key': 'test', 'voice_id': 'selected'})

        async def stream(client, text, _, voice_id):
            requests.append((client, text, voice_id))
            yield b'\x00\x80'

        monkeypatch.setattr(httpx, 'AsyncClient', Client)
        monkeypatch.setattr(voice, '_stream_once', stream)
        engine = PipelineEngine(object(), tts=voice)
        try:
            await engine._speak('First.')
            await engine._speak('Second.')
            assert len(created) == 1
            assert requests == [(created[0], 'First.', 'selected'),
                                (created[0], 'Second.', 'selected')]
        finally:
            await engine.close()
        assert closed == created
        assert [piece async for piece in voice.speak('Preview.', 'another')] == [b'\x00\x80']
        assert requests[-1] == (created[-1], 'Preview.', 'another')
        assert voice.voice_id == 'selected'

    asyncio.run(scenario())
