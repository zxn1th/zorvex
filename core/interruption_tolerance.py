"""Briefly classify short overlaps before interrupting spoken output."""
from __future__ import annotations

import asyncio
import re
import unicodedata

from providers.audio import MIC_RATE, SAMPLE_WIDTH


_BYTES_PER_MS = MIC_RATE * SAMPLE_WIDTH // 1000
_MAX_SPEECH_BYTES = 420 * _BYTES_PER_MS
_TRAILING_QUIET_BYTES = 40 * _BYTES_PER_MS
_MAX_HOLD_BYTES = 200 * _BYTES_PER_MS
_MAX_HOLD_S = 0.200
_ACKNOWLEDGMENTS = frozenset({
    "yeah", "okay", "ok", "right", "hmm", "mhm", "mmhmm", "mm hm", "mm hmm",
    "uh huh", "haan", "han", "theek hai", "thik hai", "achha", "accha",
    "हाँ", "हां", "हम्म", "ठीक है", "अच्छा", "ओके",
})
_DASHES = re.compile(r"[-\u2010-\u2015]")


def _is_acknowledgment(text: str | None) -> bool:
    if not isinstance(text, str):
        return False
    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = normalized.strip(" \t\n\r.!?…।,;:\"“”")
    return " ".join(_DASHES.sub(" ", normalized).split()) in _ACKNOWLEDGMENTS


class InterruptionTolerance:
    """Hold onset until recognition votes, speech continues, or the deadline."""

    def __init__(self, recognize):
        self._recognize = recognize
        self._job: asyncio.Task[bool] | None = None
        self._chunks: list[bytes] | None = None
        self._last_speech_chunk = 0
        self._voiced_bytes = 0
        self._extra_bytes = 0
        self._quiet_bytes = 0
        self._deadline = 0.0
        self._closed = False

    @property
    def active(self) -> bool:
        return self._chunks is not None

    def start(self, chunks: list[bytes], now: float) -> bool:
        """Begin holding an accepted onset. False leaves interruption immediate."""
        if (self._closed or self.active
                or (self._job is not None and not self._job.done())):
            return False
        size = sum(map(len, chunks))
        if size <= 0 or size > _MAX_SPEECH_BYTES:
            return False
        self._job = None
        self._chunks = list(chunks)
        self._last_speech_chunk = len(chunks)
        self._voiced_bytes = size
        self._extra_bytes = self._quiet_bytes = 0
        self._deadline = now + _MAX_HOLD_S
        return True

    def feed(self, data: bytes, is_speech: bool, now: float) -> list[bytes] | None:
        """Return None pending, [] for a bare acknowledgment, or retained speech."""
        if self._chunks is None:
            return None
        self._chunks.append(data)
        self._extra_bytes += len(data)
        if is_speech:
            self._voiced_bytes += len(data)
            self._last_speech_chunk = len(self._chunks)
            self._quiet_bytes = 0
            if self._voiced_bytes > _MAX_SPEECH_BYTES or self._job is not None:
                return self.release()
        else:
            self._quiet_bytes += len(data)
        if self._extra_bytes >= _MAX_HOLD_BYTES:
            return self.release()
        decision = self.poll(now)
        if decision is not None:
            return decision
        if self._job is None and self._quiet_bytes >= _TRAILING_QUIET_BYTES:
            self._job = asyncio.create_task(self._classify(), name="voice-interruption-tolerance")
        return None

    async def _classify(self) -> bool:
        if self._chunks is None:
            return False
        pcm = b"".join(self._chunks[:self._last_speech_chunk])
        try:
            return _is_acknowledgment(await self._recognize(pcm, MIC_RATE))
        except Exception:
            return False

    def poll(self, now: float) -> list[bytes] | None:
        """Check a pending recognition result or timeout without adding audio."""
        if not self.active:
            return None
        if now >= self._deadline:
            return self.release()
        if self._job is not None and self._job.done():
            if not self._job.cancelled() and self._job.result():
                self.discard()
                return []
            return self.release()
        return None

    def release(self) -> list[bytes]:
        """Return the buffered PCM when output finishes or speech must continue."""
        chunks, self._chunks = self._chunks, None
        return chunks or []

    def discard(self) -> None:
        """Drop retained PCM and prevent any unstarted recognition from running."""
        self._chunks = None

    async def close(self) -> None:
        job = self._job
        if not self._closed:
            self._closed = True
            self.discard()
            if job is not None and not job.done():
                job.cancel()
        if job is None:
            return
        try:
            await asyncio.shield(job)
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if caller is not None and caller.cancelling():
                raise
        self._job = None
