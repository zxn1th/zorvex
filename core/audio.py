"""Small real-time audio primitives shared by the desktop capture path."""
from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import numpy as np
import threading
import time


_audio_control = ThreadPoolExecutor(max_workers=2, thread_name_prefix="zorvex_audio")


async def run_audio_control(operation, /, *args):
    """Run blocking device control independently of the tool and model workers."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_audio_control, copy_context().run, operation, *args)


class PlaybackGeneration:
    """Cheap generation tags for invalidating audio queued before an interrupt.

    Readers use the lock-free ``value`` property on the audio path. Writers are
    rare (interrupts and session resets), so they serialize the increment to
    avoid losing an update when multiple UI/input sources interrupt together.
    """

    def __init__(self):
        self._value = 0
        self._lock = threading.Lock()

    @property
    def value(self) -> int:
        return self._value

    def advance(self) -> int:
        with self._lock:
            self._value += 1
            return self._value


class _SpeakerQueue:
    """Byte cursors have one writer each. Publish packets before advancing written."""

    __slots__ = ("generation", "packets", "written", "played", "finished_at", "last_append_at")

    def __init__(self, generation):
        self.generation = generation
        self.packets = deque()
        self.written = self.played = 0
        self.finished_at = None
        self.last_append_at = 0.0


class SpeakerBuffer:
    """Bounded single-producer PCM queue consumed by the PortAudio callback."""

    def __init__(self, rate: int, generation: PlaybackGeneration, callback_frames: int | None = None,
                 *, prebuffer: float = .24, recovered_prebuffer: float | None = None,
                 network_stream: bool = False):
        self.rate = rate
        self._network_stream = network_stream
        self._bytes_per_second = rate * 2
        self._capacity = round(rate * .72) * 2
        self._base_target = round(rate * max(.12, min(.64, prebuffer))) * 2
        self._max_target = round(rate * .64) * 2
        self._target_step = round(rate * .10) * 2
        recovered = round(rate * recovered_prebuffer) * 2 if recovered_prebuffer is not None else 0
        self._target = min(self._max_target, max(self._base_target, recovered))
        self._fade_length = max(2, round(rate * .003))
        self._fade_in = np.linspace(0, 1, self._fade_length, dtype=np.float32)
        self._fade_out = self._fade_in[::-1]
        self._silence = memoryview(bytes((callback_frames or rate) * 2))
        self._generation = generation
        self._pending = _SpeakerQueue(generation.value)
        # The producer replaces the mailbox on interrupt. The callback keeps
        # its own playback state and never waits for append, finish or poll.
        self._playing_queue = None
        self._receipts = deque(maxlen=64)
        self.hardware_underruns = 0
        self.rebuffers = 0
        self.mid_reply_rebuffers = 0
        self.late_end_markers = 0
        self.rebuffer_seconds = 0.0
        self.first_pcm_at = None
        self._reset_callback()

    def _reset_callback(self):
        self._offset = 0
        self._last_sample = 0
        self._attack_left = 0
        self._decay_left = 0
        self._decay_sample = 0
        self._last_dac_end = 0.0
        self._completed_at = None
        self._drained_at = None
        self._recovering_at = None
        self._starvation_dac_at = None
        self._recovery_target = self._target
        self._starved = False
        self._playing = False
        self._priming_at = None
        self._priming_extra = 0
        self._priming_until = None

    def _producer_queue(self, generation):
        if generation != self._generation.value:
            return None
        if self._pending.generation != generation:
            self._pending = _SpeakerQueue(generation)
        return self._pending

    def append(self, generation: int, pcm: bytes, source: bytes) -> bool:
        queue = self._producer_queue(generation)
        if queue is None or not pcm:
            return True
        if len(pcm) % 2:
            raise ValueError("Speaker PCM must contain complete 16-bit samples")
        end = queue.written + len(pcm)
        if end - queue.played > self._capacity:
            return False
        queue.packets.append((memoryview(pcm), source))
        queue.last_append_at = time.monotonic()
        queue.written = end
        return True

    def finish(self, generation: int):
        queue = self._producer_queue(generation)
        if queue is not None:
            queue.finished_at = queue.written

    @property
    def boundary_drained(self) -> bool:
        """The callback has consumed the producer's current segment boundary."""
        queue = self._pending
        return (self._playing_queue is queue and queue.finished_at is not None
                and self._drained_at == queue.finished_at)

    def poll(self):
        """Get the batches handed to the DAC and the current drain state."""
        generation = self._generation.value
        receipts = []
        for _ in range(len(self._receipts)):
            receipt = self._receipts.popleft()
            if receipt[0] == generation:
                receipts.append(receipt)
        queue = self._producer_queue(generation)
        if queue is None:
            return [], 0, 0.0
        return receipts, queue.written - queue.played, (
            self._last_dac_end if self._playing_queue is queue else 0.0)

    @property
    def prebuffer_seconds(self) -> float:
        return self._target / self._bytes_per_second

    def callback(self, outdata, _frames, time_info, status):
        out = memoryview(outdata).cast("B")
        output_underflow = bool(status and status.output_underflow)
        if output_underflow:
            self.hardware_underruns += 1
        queue = self._pending
        if queue is not self._playing_queue:
            self._reset_callback()
            self._playing_queue = queue
        if queue.generation != self._generation.value:
            self._fill_silence(out)
            return
        released = queue.written
        available = released - queue.played
        finished = queue.finished_at == released
        if (not self._playing and not self._decay_left and not available
                and (not finished or self._completed_at == released)):
            self._fill_silence(out)
            return

        if output_underflow and self._playing:
            self._attack_left = self._fade_length
        now = time.monotonic()
        dac_delay = time_info.outputBufferDacTime - time_info.currentTime
        dac_at = now + (dac_delay if 0 <= dac_delay <= 1.0 else 0.0)
        # Complete an in-progress fade, then use the rest of this same device
        # block if the new speech is ready.
        offset = 2 * self._write_decay(out) if self._decay_left else 0
        if self._recovering_at is not None and available:
            gap = queue.last_append_at - self._recovering_at
            self._recovering_at = None
            if 0 < gap < self._max_target / self._bytes_per_second:
                needed = self._recovery_target + 2 * round(gap * self.rate)
                self._target = min(self._max_target, max(self._target, needed))

        if not self._playing and available and offset < len(out):
            target = self._target
            opening_ready = True
            if self._network_stream and not finished:
                if self._priming_at is None:
                    self._priming_at = now
                # A fast first burst can fill the PCM target in one callback
                # even when the next burst is late. Give an unfinished reply
                # three 20 ms transport packets of wall-clock headroom. Time
                # spent reaching the normal target already counts toward it.
                opening_ready = self._starved or now - self._priming_at >= .060
                if available < target:
                    # Would the opening burst have run out by the next DAC block?
                    elapsed_bytes = round((now - self._priming_at) * self._bytes_per_second)
                    deficit = elapsed_bytes + len(out) - available
                    self._priming_extra = max(self._priming_extra, deficit)
                elif self._priming_extra:
                    # Cover the observed gap with extra PCM or a short head
                    # start on the next packet. Cap the added wait at 120 ms.
                    extra = min(self._priming_extra, round(.12 * self._bytes_per_second))
                    if self._priming_until is None:
                        self._priming_until = now + extra / self._bytes_per_second
                    if now < self._priming_until:
                        target = min(self._max_target, target + extra)
            if finished or (opening_ready and (available >= target or now - queue.last_append_at >= .45)):
                self._attack_left = self._fade_length
                self._playing = True
                self._priming_at = None
                self._priming_extra = 0
                self._priming_until = None

        budget = min(available, len(out) - offset) if self._playing else 0
        pcm_at = dac_at + offset / self._bytes_per_second
        written = self._copy_samples(queue, out[offset:], budget, pcm_at)
        resumed_from = self._starvation_dac_at
        if written:
            self._starvation_dac_at = None
            signal = out[offset:offset + written]
            self._taper_samples(signal, (available - written) // 2 if finished else None)
            self._last_sample = int.from_bytes(signal[-2:], "little", signed=True)

        if finished and available == written:
            self._playing = False
            if self._completed_at != released:
                # An end marker following the last sample with no later PCM
                # means there was no mid-reply stall to learn from.
                if self._recovering_at is not None:
                    self._target = self._recovery_target
                    self.late_end_markers += 1
                    self._starvation_dac_at = None
                elif not self._starved:
                    self._target = max(self._base_target, self._target - self._target_step // 4)
                self._completed_at = released
                self._recovering_at = None
                self._starved = False
        elif self._playing and offset + written < len(out):
            self._playing = False
            self.rebuffers += 1
            self._starved = True
            self._recovery_target = self._target
            self._recovering_at = now + (offset + written) / self._bytes_per_second
            self._starvation_dac_at = pcm_at + written / self._bytes_per_second
            self._target = min(self._max_target, self._target + self._target_step)

        end = offset + written
        if end < len(out):
            tail = out[end:]
            self._fill_silence(tail)
            if not self._playing and self._last_sample:
                self._decay_sample = self._last_sample
                self._decay_left = self._fade_length
                self._last_sample = 0
                end += 2 * self._write_decay(tail)
        if end:
            self._last_dac_end = dac_at + end / self._bytes_per_second
        queue.played += written
        if queue.generation != self._generation.value:
            self._fill_silence(out)
            return
        if written:
            if self.first_pcm_at is None:
                self.first_pcm_at = pcm_at
            if resumed_from is not None:
                self.mid_reply_rebuffers += 1
                self.rebuffer_seconds += max(0.0, pcm_at - resumed_from)
        # Publish the acknowledgement only after the final fade and its DAC
        # time have been committed, including fades split across callbacks.
        if finished and self._completed_at == released and not self._decay_left:
            self._drained_at = released

    def _copy_samples(self, queue, out, budget, dac_at):
        written = 0
        while written < budget:
            pcm, source = queue.packets[0]
            count = min(budget - written, len(pcm) - self._offset)
            if self._offset == 0 and source:
                self._receipts.append((
                    queue.generation, source, dac_at + written / self._bytes_per_second,
                ))
            out[written:written + count] = pcm[self._offset:self._offset + count]
            self._offset += count
            written += count
            if self._offset == len(pcm):
                queue.packets.popleft()
                self._offset = 0
        return written

    def _taper_samples(self, signal, remaining):
        if self._attack_left:
            count = min(len(signal) // 2, self._attack_left)
            start = self._fade_length - self._attack_left
            samples = np.frombuffer(signal[:count * 2], dtype="<i2")
            np.multiply(samples, self._fade_in[start:start + count],
                        out=samples, casting="unsafe")
            self._attack_left -= count
        if remaining is not None and remaining < self._fade_length:
            count = min(len(signal) // 2, self._fade_length - remaining)
            samples = np.frombuffer(signal[-count * 2:], dtype="<i2")
            fade = self._fade_in[remaining:remaining + count][::-1]
            np.multiply(samples, fade, out=samples, casting="unsafe")

    def _write_decay(self, out) -> int:
        count = min(len(out) // 2, self._decay_left)
        if count:
            start = self._fade_length - self._decay_left
            samples = np.frombuffer(out[:count * 2], dtype="<i2")
            np.multiply(self._decay_sample, self._fade_out[start:start + count],
                        out=samples, casting="unsafe")
            self._decay_left -= count
        return count

    def _fill_silence(self, out):
        size = len(out)
        out[:] = self._silence[:size] if size <= len(self._silence) else bytes(size)


def flush_async_queue(queue) -> int:
    """Drop every immediately queued item without waiting or yielding."""
    if queue is None:
        return 0
    dropped = 0
    while True:
        try:
            queue.get_nowait()
            dropped += 1
        except Exception as exc:
            # asyncio.QueueEmpty and queue.Queue.Empty have the same contract;
            # preserve unexpected errors instead of hiding a broken queue.
            if exc.__class__.__name__ not in {"QueueEmpty", "Empty"}:
                raise
            return dropped


async def retry_audio_open(open_operation, delay_s: float = 0.5):
    """Retry a failed blocking PortAudio open after a short device re-query.

    ``open_operation`` is run in the dedicated audio executor. Its caller can
    resolve the default device inside the operation, so a Bluetooth or sleep
    transition is picked up on the retry.
    """
    try:
        return await run_audio_control(open_operation)
    except Exception:
        await asyncio.sleep(max(0.0, float(delay_s)))
        return await run_audio_control(open_operation)


async def open_audio_stream(open_operation, close_operation, *, retry=False):
    """Dispose of a stream opened by a worker after its caller is cancelled."""
    opening = asyncio.create_task(retry_audio_open(open_operation) if retry
                                  else run_audio_control(open_operation))
    try:
        return await asyncio.shield(opening)
    except asyncio.CancelledError:
        try:
            stream, _ = await opening
        except Exception:
            pass
        else:
            await run_audio_control(close_operation, stream)
        raise


class AudioRingBuffer:
    """Preallocated single-producer/single-consumer PCM ring.

    `write()` copies into an existing NumPy slot and does no allocation. It is
    suitable for a PortAudio callback; conversions and copies out happen on the
    consumer thread.
    """

    def __init__(self, slots: int = 64, max_frames: int = 4096, channels: int = 1):
        if slots < 2 or max_frames < 1 or channels < 1:
            raise ValueError("Invalid audio ring dimensions")
        self._capacity = int(slots)
        self._max_frames = int(max_frames)
        self._channels = int(channels)
        self._data = np.empty((self._capacity, self._max_frames, self._channels), dtype=np.int16)
        self._slots = [self._data[index] for index in range(self._capacity)]
        self._lengths = [0] * self._capacity
        self._gaps = bytearray(self._capacity)
        self._gap_pending = False
        self._head = 0
        self._tail = 0
        self.dropped = 0

    def write(self, source, frames: int, *, discontinuity=False) -> bool:
        frames = int(frames)
        self._gap_pending |= discontinuity
        if frames <= 0:
            return True
        if frames > self._max_frames:
            self.dropped += 1
            self._gap_pending = True
            return False
        nxt = (self._head + 1) % self._capacity
        if nxt == self._tail:
            self.dropped += 1
            self._gap_pending = True
            return False
        try:
            destination = self._slots[self._head]
            if frames != self._max_frames:
                destination = destination[:frames]
            if source.shape == destination.shape:
                destination[...] = source
            elif source.ndim == 1:
                np.copyto(destination[:, 0], source[:frames], casting="unsafe")
            else:
                np.copyto(destination, source[:frames, :self._channels], casting="unsafe")
        except (AttributeError, ValueError, TypeError):
            self.dropped += 1
            self._gap_pending = True
            return False
        self._lengths[self._head] = frames
        self._gaps[self._head] = self._gap_pending
        self._gap_pending = False
        self._head = nxt
        return True

    def read(self, *, with_gap=False):
        if self._tail == self._head:
            return None
        frames = self._lengths[self._tail]
        slot = self._slots[self._tail]
        block = slot.copy() if frames == self._max_frames else slot[:frames].copy()
        gap = bool(self._gaps[self._tail])
        self._tail = (self._tail + 1) % self._capacity
        return (block, gap) if with_gap else block

    def clear(self) -> None:
        self._tail = self._head

    def __len__(self) -> int:
        return (self._head - self._tail) % self._capacity


def playback_packets(blocks, tail, packet_bytes):
    """Frame PCM across transport parts, keeping less than one packet of carry."""
    for pcm in blocks:
        if len(pcm) == packet_bytes and not tail:
            yield pcm
            continue
        offset = 0
        if tail:
            offset = min(packet_bytes - len(tail), len(pcm))
            tail.extend(pcm[:offset])
            if len(tail) == packet_bytes:
                packet = bytes(tail)
                tail.clear()
                yield packet
        end = len(pcm) - (len(pcm) - offset) % packet_bytes
        for start in range(offset, end, packet_bytes):
            yield pcm[start:start + packet_bytes]
        tail.extend(pcm[end:])


async def batch_gemini_mic_frames(queue, first):
    """Combine consecutive 20 ms frames for one Gemini Live WebSocket send."""
    mime = first.get("mime_type", "audio/pcm")
    turn = first.get("ptt_turn")
    frame_bytes = 640  # 20 ms of mono PCM16 at 16 kHz

    def matches(item):
        return ("end_ptt_turn" not in item and item.get("ptt_turn") == turn
                and item.get("mime_type", "audio/pcm") == mime
                and len(item.get("data", b"")) == frame_bytes)

    if mime not in {"audio/pcm", "audio/pcm;rate=16000"} or not matches(first):
        return first, None

    frames = [first["data"]]
    pending = None
    while len(frames) < 4:
        try:
            pending = queue.get_nowait()
        except asyncio.QueueEmpty:
            if len(frames) > 1:
                break
            # Allow one more capture tick. Flush a final frame on timeout
            # even when muting, echo suppression or sleep stops the producer.
            try:
                async with asyncio.timeout(0.025):
                    pending = await queue.get()
            except TimeoutError:
                break
        if not matches(pending):
            break
        frames.append(pending["data"])
        pending = None
    if len(frames) > 1:
        first = {**first, "data": b"".join(frames)}
    return first, pending
