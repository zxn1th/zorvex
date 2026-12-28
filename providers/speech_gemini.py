"""Gemini speech adapters for the desktop conversation pipeline."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing

from google.genai import errors, types

from . import audio


def _parts(response: types.GenerateContentResponse) -> list[types.Part]:
    candidate = response.candidates[0] if response.candidates else None
    return (candidate.content.parts or []) if candidate and candidate.content else []


class GeminiTranscribe:
    """Transcribe a microphone utterance with the dedicated Gemini model."""

    model = "gemini-3.5-transcribe"

    def __init__(self, client) -> None:
        self._models = client.models
        self.detected_language = ""

    async def transcribe(self, pcm: bytes, sample_rate: int = audio.MIC_RATE) -> str:
        self.detected_language = ""
        pcm = pcm[:len(pcm) - len(pcm) % audio.SAMPLE_WIDTH]
        if not pcm:
            return ""

        utterance = types.Part.from_bytes(data=audio.to_wav(pcm, sample_rate),
                                          mime_type="audio/wav")
        try:
            response = await self._models.generate_content(model=self.model, contents=[utterance])
        except errors.APIError as exc:
            raise RuntimeError(f"{self.model} returned HTTP {exc.code}") from None

        lines = []
        for part in _parts(response):
            segment = part.audio_transcription
            if segment is None or not (segment.text or "").strip():
                continue
            lines.append(segment.text.strip())
            if not self.detected_language and segment.language_code:
                self.detected_language = segment.language_code
        return " ".join(lines)


class FailoverTranscribe:
    """Try the configured Gemini keys in order, with optional local recognition."""

    _cloud_timeout_s = 5.0
    _cloud_cooldown_s = 20.0

    def __init__(self, providers) -> None:
        self._providers = tuple(providers)
        self._retry_after = [0.0] * len(self._providers)
        self.detected_language = ""

    async def transcribe(self, pcm: bytes, sample_rate: int = audio.MIC_RATE) -> str:
        if len(pcm) < audio.SAMPLE_WIDTH:
            return ""
        loop = asyncio.get_running_loop()
        for index, provider in enumerate(self._providers):
            cloud = isinstance(provider, GeminiTranscribe)
            if cloud and loop.time() < self._retry_after[index]:
                continue
            try:
                if cloud:
                    async with asyncio.timeout(self._cloud_timeout_s):
                        text = await provider.transcribe(pcm, sample_rate)
                else:
                    text = await provider.transcribe(pcm, sample_rate)
            except Exception:
                if cloud:
                    self._retry_after[index] = loop.time() + self._cloud_cooldown_s
                continue

            # A successful empty result means the provider heard no speech.
            # Replay audio only when a request failed.
            if text.strip() and provider.detected_language:
                self.detected_language = provider.detected_language
            return text
        raise RuntimeError("Speech recognition is temporarily unavailable. Try again or use text.")

    async def warmup(self, log=None) -> None:
        if self._providers and not isinstance(self._providers[0], GeminiTranscribe):
            await self._providers[0].warmup(log)


class GeminiTTS:
    """Stream the selected Gemini voice as mono 24 kHz PCM."""

    model = "gemini-3.8-flash-lite-tts"
    batch_sentences = True
    _style = ("Speak naturally and clearly in the selected voice. Keep the same vocal "
              "register, timbre, and pace across sentences, with light natural inflection.")

    def __init__(self, client, voice: str | None) -> None:
        self._models = client.models
        self.voice = voice or "Charon"

    async def speak(self, text: str, voice: str = "") -> AsyncIterator[bytes]:
        if not text.strip():
            return
        config = types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice or self.voice),
                ),
            ),
        )
        # The text remains the verbatim transcript. Older SDK versions can
        # synthesize it unchanged when speech metadata is unavailable.
        contents = text
        if "speech_metadata" in types.Part.model_fields:
            contents = types.Part(text=text, speech_metadata={"style": self._style})
        pending_byte = b""
        raw_rate = None
        resampler = None
        try:
            stream = await self._models.generate_content_stream(model=self.model, contents=contents,
                                                               config=config)
            async with aclosing(stream):
                async for response in stream:
                    for part in _parts(response):
                        blob = part.inline_data
                        if not blob or not blob.data:
                            continue
                        mime, *parameters = (blob.mime_type or "").lower().split(";")
                        if mime.strip() == "audio/wav":
                            if pending_byte:
                                raise RuntimeError("Gemini switched audio formats mid-sample")
                            if resampler is not None:
                                for chunk in audio.chunk(resampler.flush()):
                                    yield chunk
                            pcm = audio.wav_to_pcm(blob.data)
                            raw_rate = resampler = None
                        elif mime.strip() in {"audio/l16", "audio/pcm"}:
                            settings = {}
                            for parameter in parameters:
                                key, _, value = parameter.partition("=")
                                settings[key.strip()] = value.strip().strip('"')
                            try:
                                rate = int(settings.get("rate", audio.SPEAKER_RATE))
                                channels = int(settings.get("channels", audio.CHANNELS))
                            except (TypeError, ValueError):
                                raise RuntimeError("Gemini returned an unsupported PCM format") from None
                            if not 8000 <= rate <= 96000 or channels != audio.CHANNELS:
                                raise RuntimeError("Gemini returned an unsupported PCM format")
                            if raw_rate != rate:
                                if pending_byte:
                                    raise RuntimeError("Gemini switched audio formats mid-sample")
                                if resampler is not None:
                                    for chunk in audio.chunk(resampler.flush()):
                                        yield chunk
                                raw_rate = rate
                                resampler = (audio.LinearPCM16Resampler(rate, audio.SPEAKER_RATE)
                                             if rate != audio.SPEAKER_RATE else None)
                            # Gemini's streamed L16 payload is signed little-endian PCM.
                            pcm = blob.data
                        else:
                            raise RuntimeError("Gemini returned an unsupported audio type")

                        pcm = pending_byte + pcm
                        size = len(pcm) - len(pcm) % audio.SAMPLE_WIDTH
                        pending_byte = pcm[size:]
                        aligned = pcm[:size]
                        if resampler is not None:
                            aligned = resampler.process(aligned)
                        for chunk in audio.chunk(aligned):
                            yield chunk
        except errors.APIError as exc:
            raise RuntimeError(f"{self.model} returned HTTP {exc.code}") from None
        if pending_byte:
            raise RuntimeError("Gemini returned an incomplete PCM sample")
        if resampler is not None:
            for chunk in audio.chunk(resampler.flush()):
                yield chunk
