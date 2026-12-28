"""One bounded speculative recognition job per potential voice endpoint."""
from __future__ import annotations

import asyncio
from math import ceil

from providers.audio import MIC_RATE, SAMPLE_WIDTH


_BLOCK_MS = 20
_BLOCK_BYTES = MIC_RATE * SAMPLE_WIDTH * _BLOCK_MS // 1000
_MAX_MS = 4000
_MAX_PCM_BYTES = MIC_RATE * SAMPLE_WIDTH * _MAX_MS // 1000


class RollingRecognition:
    def __init__(self, recognizer):
        self._transcribe = getattr(recognizer, "transcribe_rolling", None)
        self._job: asyncio.Task[str | None] | None = None
        self._candidate_pcm: bytes | None = None
        self._unstarted_pcm: bytes | None = None
        self._attempted = False
        self._closed = False

    @property
    def busy(self) -> bool:
        return self._job is not None and not self._job.done()

    def consider(self, chunks: list[bytes], pcm_bytes: int, remaining_ms: float) -> None:
        """Decode captured PCM plus predicted digital silence while capture continues."""
        if (self._closed or self._attempted or self.busy or not callable(self._transcribe)
                or not 0 < remaining_ms <= _MAX_MS or pcm_bytes <= 0
                or pcm_bytes % SAMPLE_WIDTH):
            return
        padding = ceil(remaining_ms / _BLOCK_MS) * _BLOCK_BYTES
        if pcm_bytes + padding > _MAX_PCM_BYTES or sum(map(len, chunks)) != pcm_bytes:
            return
        candidate = b"".join(chunks) + bytes(padding)
        self._candidate_pcm = self._unstarted_pcm = candidate
        self._attempted = True
        self._job = asyncio.create_task(self._recognize(), name="voice-rolling-recognition")
        self._job.add_done_callback(self._release_finished_job)

    async def _recognize(self) -> str | None:
        pcm, self._unstarted_pcm = self._unstarted_pcm, None
        if pcm is None:
            return None
        try:
            text = await self._transcribe(pcm, MIC_RATE)
        except Exception:
            return None
        if not isinstance(text, str):
            return None
        trimmed = text.strip()
        # Keep metadata on an already-normalized recognition result.
        return (text if text == trimmed else trimmed) if trimmed else None

    def _release_finished_job(self, job: asyncio.Task[str | None]) -> None:
        if self._job is job and self._candidate_pcm is None:
            self._job = None

    def partial_text(self) -> str:
        """Read a completed, unclaimed guess for endpoint heuristics only."""
        job = self._job
        if self._candidate_pcm is None or job is None or not job.done() or job.cancelled():
            return ""
        return job.result() or ""

    def take(self, pcm: bytes) -> asyncio.Task[str | None] | None:
        """Hand the ordered worker a candidate only for a byte-identical turn."""
        if self._candidate_pcm != pcm:
            self.discard()
            return None
        job = self._job
        self._candidate_pcm = None
        self._attempted = False
        if job is not None and job.done():
            self._job = None
            if job.cancelled() or job.result() is None:
                return None
        return job

    async def result(self, job: asyncio.Task[str | None]) -> str | None:
        """Keep ownership of inference if the ordered worker is cancelled."""
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if caller is not None and caller.cancelling():
                raise
            return None
        except Exception:
            return None

    def discard(self) -> None:
        """Invalidate the current guess while retaining ownership of active work."""
        if self._candidate_pcm is not None:
            self._unstarted_pcm = None
        self._candidate_pcm = None
        self._attempted = False
        if self._job is not None and self._job.done():
            self._job = None

    async def close(self) -> None:
        job = self._job
        if not self._closed:
            self._closed = True
            self.discard()
            self._unstarted_pcm = None
            if job is not None and not job.done():
                job.cancel()
        if job is not None:
            await self.result(job)
            self._job = None
