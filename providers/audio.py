"""
Sample rates, formats and the conversions between them.

WHY THIS IS SHARED RATHER THAN REPEATED
    Three rates meet in this app and none of them agree. The microphone opens at
    16 kHz because that is what the Live API wants; the speaker opens at 24 kHz
    because that is what the Live API sends; and every speech engine has its own
    idea — Piper builds most voices at 22.05 kHz, Windows SAPI answers at
    whatever the voice was recorded at, macOS `say` gives you what you ask for,
    ElevenLabs will hand over 24 kHz if you ask precisely.

    Getting that wrong does not raise. It plays the sentence at the wrong speed
    and pitch — a 22.05 kHz clip through a 24 kHz stream is nine percent fast
    and slightly chipmunked, which sounds like a bad voice rather than a bug,
    and so gets reported as "the local voice is terrible".

    So the conversion lives in one place, and every provider states its own rate
    rather than assuming the app's.

    NumPy provides streaming interpolation and a low-pass filter to keep
    frequencies above the destination Nyquist limit out of downsampled audio.
"""
from __future__ import annotations

import io
import struct
import sys
import wave
from functools import lru_cache
from typing import Iterator
import numpy as np

# What main.py opens its streams at — see SEND_SAMPLE_RATE / RECEIVE_SAMPLE_RATE.
# Named here so a provider never has to guess, and so changing one of them is a
# single edit rather than a hunt.
MIC_RATE = 16_000
SPEAKER_RATE = 24_000
SAMPLE_WIDTH = 2          # 16-bit signed little-endian
CHANNELS = 1


def to_float32(pcm: bytes):
    """16-bit PCM -> float32 in [-1, 1], which is what speech models take."""
    if not pcm:
        return np.zeros(0, dtype=np.float32)
    # An odd byte count means a chunk was cut mid-sample. Dropping the stray
    # byte is right; letting numpy raise would lose the whole utterance over one
    # byte at the end of a buffer.
    if len(pcm) % 2:
        pcm = pcm[:-1]
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def to_pcm16(samples) -> bytes:
    """float32 in [-1, 1] -> 16-bit PCM, clipped rather than wrapped.

    Wrapping is what happens if you cast without clipping, and it turns a moment
    of loudness into a burst of white noise — much worse than the clipping it
    replaces."""
    arr = np.asarray(samples, dtype=np.float32)
    return _quantize(np.where(np.isnan(arr), 0, arr))


def _quantize(samples) -> bytes:
    return np.rint(np.clip(samples, -1.0, 32767.0 / 32768.0) * 32768.0).astype("<i2").tobytes()


def _pack_pcm16(samples) -> bytes:
    samples.clip(-32768, 32767, out=samples)
    np.rint(samples, out=samples)
    return samples.astype("<i2").tobytes()


def _lowpass_kernel(src_rate: int, dst_rate: int):
    ratio = src_rate / dst_rate
    half = min(96, max(16, int(np.ceil(8 * ratio))))
    cutoff = 0.45 / ratio
    taps = np.arange(-half, half + 1, dtype=np.float64)
    weights = np.sinc(2 * cutoff * taps) * np.hamming(taps.size)
    return (weights / weights.sum()).astype(np.float32)


@lru_cache(maxsize=1)
def _mac_decimator():
    if sys.platform != "darwin":
        return None
    import ctypes
    try:
        lib = ctypes.CDLL("/System/Library/Frameworks/Accelerate.framework/Accelerate")
        ptr, stride, size = ctypes.c_void_p, ctypes.c_long, ctypes.c_ulong
        filt, pack = lib.vDSP_desamp, lib.vDSP_vfixr16
        filt.argtypes = [ptr, stride, ptr, ptr, size, size]
        pack.argtypes = [ptr, stride, ptr, stride, size]
        filt.restype = pack.restype = None
        return filt, pack
    except (AttributeError, OSError):
        return None


def resample(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Convert a complete PCM clip, keeping its original duration and phase."""
    if not pcm:
        return pcm
    if src_rate == dst_rate:
        return pcm if len(pcm) % SAMPLE_WIDTH == 0 else pcm[:-1]
    if src_rate <= 0 or dst_rate <= 0:
        raise ValueError("Sample rates must be positive")
    count = round((len(pcm) // SAMPLE_WIDTH) * dst_rate / src_rate)
    if not count:
        return b""
    source = np.frombuffer(pcm[:len(pcm) - len(pcm) % SAMPLE_WIDTH], dtype="<i2").astype(np.float32)
    if src_rate > dst_rate:
        kernel = _lowpass_kernel(src_rate, dst_rate)
        # A complete clip has both edges available. Center the filter so its
        # delay does not shift the vocals or shorten the end of the recording.
        source = np.convolve(np.pad(source, kernel.size // 2, mode="edge"), kernel, mode="valid")
    positions = np.arange(count, dtype=np.int64) * src_rate / dst_rate
    return _pack_pcm16(np.interp(positions, np.arange(source.size), source))


class LinearPCM16Resampler:
    """Phase-continuous mono PCM16 conversion for a stream or a clip."""

    def __init__(self, src_rate: int, dst_rate: int):
        if src_rate <= 0 or dst_rate <= 0:
            raise ValueError("Sample rates must be positive")
        self.src_rate = int(src_rate)
        self.dst_rate = int(dst_rate)
        self._next_position = 0  # source sample position in units of 1 / dst_rate
        self._input_count = 0
        self._last = None
        self._partial = b""
        self._kernel = None
        self._filter_history = None
        self._decimation = 0
        self._decimation_block = None
        self._decimation_windows = None
        self._decimation_offset = None
        if self.src_rate > self.dst_rate:
            self._kernel = _lowpass_kernel(self.src_rate, self.dst_rate)
            if self.src_rate % self.dst_rate == 0:
                self._decimation = self.src_rate // self.dst_rate
                self._accelerate = _mac_decimator()

    def process(self, pcm: bytes) -> bytes:
        if self._partial:
            pcm = self._partial + pcm
        if len(pcm) % SAMPLE_WIDTH:
            self._partial = pcm[-1:]
            pcm = pcm[:-1]
        else:
            self._partial = b""
        if self.src_rate == self.dst_rate:
            return pcm
        if not pcm:
            return b""
        source = np.frombuffer(pcm, dtype="<i2")
        start = self._input_count
        self._input_count += source.size
        offset = self._next_position - start * self.dst_rate
        end = (source.size - 1) * self.dst_rate
        count = (end - offset) // self.src_rate + 1
        if self._decimation:
            return self._decimate(source, offset // self.dst_rate, count)
        source = source.astype(np.float32)
        if self._kernel is not None:
            history = self._filter_history
            keep = self._kernel.size - 1
            if history is None:
                history = np.full(keep, source[0], dtype=np.float32)
            joined = np.concatenate((history, source))
            self._filter_history = joined[-keep:].copy()
            source = np.convolve(joined, self._kernel, mode="valid")
        previous = self._last
        self._last = source[-1]
        if count <= 0:
            return b""
        self._next_position += count * self.src_rate

        if offset < 0:
            source = np.concatenate((previous.reshape(1), source))
            offset += self.dst_rate
        positions = offset + np.arange(count, dtype=np.int64) * self.src_rate
        output = np.interp(positions / self.dst_rate, np.arange(source.size), source)
        return _pack_pcm16(output)

    def _decimate(self, source, offset, count):
        # Audio devices normally deliver a fixed block size. Reuse both the
        # filter history and its strided view for those steady-state calls.
        keep = self._kernel.size - 1
        previous = self._decimation_block
        if previous is None or len(previous) != keep + len(source):
            self._decimation_block = np.empty(keep + len(source), dtype=np.float32)
            self._decimation_offset = None
        block = self._decimation_block
        block[:keep] = source[0] if previous is None else previous[-keep:]
        block[keep:] = source
        if count <= 0:
            return b""
        if self._decimation_offset != offset:
            step = block.itemsize
            if self._accelerate is None:
                self._decimation_windows = np.ndarray(
                    (count, self._kernel.size), dtype=block.dtype, buffer=block,
                    offset=offset * step, strides=(self._decimation * step, step))
            else:
                self._filtered = np.empty(count, dtype=np.float32)
                self._packed = np.empty(count, dtype="<i2")
                self._source_ptr = block.ctypes.data + offset * step
                self._filter_ptr = self._kernel.ctypes.data
                self._result_ptr = self._filtered.ctypes.data
                self._pcm_ptr = self._packed.ctypes.data
            self._decimation_offset = offset
        self._next_position += count * self.src_rate
        if self._accelerate is not None:
            filt, pack = self._accelerate
            filt(self._source_ptr, self._decimation, self._filter_ptr,
                 self._result_ptr, count, self._kernel.size)
            pack(self._result_ptr, 1, self._pcm_ptr, 1, count)
            return self._packed.tobytes()
        return _pack_pcm16(np.einsum("ij,j->i", self._decimation_windows, self._kernel))

    def flush(self) -> bytes:
        """Emit the remaining resampled frames and discard an incomplete byte."""
        self._partial = b""
        if self._last is None:
            return b""
        expected = round(self._input_count * self.dst_rate / self.src_rate)
        remaining = expected - self._next_position // self.src_rate
        if remaining <= 0:
            return b""
        self._next_position += remaining * self.src_rate
        return _pack_pcm16(np.full(remaining, self._last, dtype=np.float32))


def to_mono(pcm: bytes, channels: int) -> bytes:
    """Average interleaved channels down to one. Some system voices answer in
    stereo even when asked for mono, and playing that as mono halves the pitch."""
    if channels <= 1 or not pcm:
        return pcm
    arr = to_float32(pcm)
    usable = (arr.size // channels) * channels
    return _quantize(arr[:usable].reshape(-1, channels).mean(axis=1))


def wav_to_pcm(data: bytes, want_rate: int = SPEAKER_RATE) -> bytes:
    """A WAV file (however it was produced) -> mono 16-bit PCM at `want_rate`.

    This is how every system speech engine hands audio back: Windows SAPI writes
    a wave file, macOS `say` writes one, espeak-ng writes one to stdout. Parsed
    with the standard library, so there is nothing to install and nothing that
    behaves differently per platform.
    """
    if not data:
        return b""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            channels = w.getnchannels()
            width = w.getsampwidth()
            rate = w.getframerate()
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        # Some engines stream a RIFF header with an incorrect container size.
        parsed = _salvage(data)
        if parsed is None:
            return b""
        channels, width, rate, frames = parsed
    if rate <= 0 or channels <= 0 or width not in (1, 2, 3, 4):
        return b""
    frame_width = width * channels
    frames = frames[:len(frames) - len(frames) % frame_width]
    if width != SAMPLE_WIDTH:
        frames = _requantise(frames, width)
    frames = to_mono(frames, channels)
    return resample(frames, rate, want_rate)


def _requantise(frames: bytes, width: int) -> bytes:
    """8-, 24- or 32-bit PCM down to 16-bit. Rare, but a voice that reports 32
    is not a reason to play silence."""
    if width == 1:                                   # unsigned 8-bit
        arr = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128) / 128.0
    elif width == 3:                                 # packed 24-bit
        raw = np.frombuffer(frames, dtype=np.uint8)
        usable = (raw.size // 3) * 3
        b = raw[:usable].reshape(-1, 3).astype(np.int32)
        val = (b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16))
        val = np.where(val & 0x800000, val - 0x1000000, val)
        arr = val.astype(np.float32) / 8388608.0
    elif width == 4:
        arr = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        return frames
    return _quantize(arr)


def _salvage(data: bytes):
    """Recover PCM with a valid format and chunk layout despite a bad RIFF length."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    offset = 12
    settings = None
    while offset + 8 <= len(data):
        name, size = struct.unpack_from("<4sI", data, offset)
        start = offset + 8
        end = start + size
        if name == b"fmt " and size >= 16 and start + 16 <= len(data):
            encoding, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", data, start)
            if encoding != 1 or bits not in (8, 16, 24, 32):
                return None
            settings = (channels, bits // 8, rate)
        elif name == b"data" and settings is not None:
            return (*settings, data[start:end])
        offset = end + size % 2
    return None


def chunk(pcm: bytes, ms: int = 50, rate: int = SPEAKER_RATE) -> Iterator[bytes]:
    """Split PCM into slices for playback.

    Fifty milliseconds because that is the size main.py already cuts Live's
    audio into, and it is what bounds how quickly an interrupt can stop the
    speakers: playback stops at the next slice boundary, so the slice length is
    the worst-case delay between the user talking over the assistant and the
    assistant going quiet.
    """
    step = max(2, int(rate * (ms / 1000.0)) * SAMPLE_WIDTH)
    step -= step % SAMPLE_WIDTH
    end = len(pcm) - len(pcm) % SAMPLE_WIDTH
    for i in range(0, end, step):
        yield pcm[i:min(i + step, end)]


def to_wav(pcm: bytes, rate: int = MIC_RATE, channels: int = CHANNELS) -> bytes:
    """Raw PCM wrapped in a WAV header — what a transcription API expects to be
    uploaded, and what makes a captured utterance playable for debugging."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(rate)
        frame_width = channels * SAMPLE_WIDTH
        w.writeframes(pcm[:len(pcm) - len(pcm) % frame_width])
    return buf.getvalue()


def duration_s(pcm: bytes, rate: int = MIC_RATE) -> float:
    return (len(pcm) // (SAMPLE_WIDTH * CHANNELS)) / rate if rate else 0.0
