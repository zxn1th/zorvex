"""Deterministic speaker callback checks without opening an audio device."""

import threading
import time
from types import SimpleNamespace

import numpy as np

from core.audio import PlaybackGeneration, SpeakerBuffer


RATE = 24_000
FRAMES = 240
CLOCK = SimpleNamespace(currentTime=0, outputBufferDacTime=0)


def pcm(blocks, level=12_000):
    return np.full(blocks * FRAMES, level, dtype="<i2").tobytes()


def play(buffer):
    out = bytearray(FRAMES * 2)
    buffer.callback(out, FRAMES, CLOCK, None)
    return np.frombuffer(out, dtype="<i2")


def test_live_priming_absorbs_late_bursts_with_a_bounded_start_delay(monkeypatch):
    now = 0.0
    monkeypatch.setattr("core.audio.time", SimpleNamespace(monotonic=lambda: now))

    def simulate(network_stream, second_burst):
        nonlocal now
        buffer = SpeakerBuffer(RATE, PlaybackGeneration(), FRAMES, network_stream=network_stream)
        rendered = []
        bursts = {0: 12, second_burst: 12, 48: 20, 62: 20}
        for step in range(130):
            now = step / 100
            if step in bursts:
                assert buffer.append(0, pcm(bursts[step]), b"")
            if step == 62:
                buffer.finish(0)
            rendered.append(play(buffer))
        start = next(i for i, block in enumerate(rendered) if block.any())
        assert buffer.poll()[1] == 0
        if buffer.rebuffers == 0:
            # The entire reply is continuous, aside from its endpoint fades.
            signal = np.concatenate(rendered[start:start + sum(bursts.values())])
            assert np.all(signal[72:-72] == 12_000)
        return start, buffer.rebuffers

    assert simulate(False, 18) == (18, 1)
    assert simulate(True, 18) == (24, 0)
    # An on-time second burst reaches the normal reserve and plays at once.
    assert simulate(True, 12)[0] == 12


def test_callback_plays_queued_audio_during_enqueue_contention(monkeypatch):
    buffer = SpeakerBuffer(RATE, PlaybackGeneration(), FRAMES, prebuffer=.18)
    ready = threading.Event()
    release = threading.Event()
    real_clock = time.monotonic

    def monotonic():
        if threading.current_thread() is producer:
            ready.set()
            assert release.wait(2)
        return real_clock()

    producer = threading.Thread(target=buffer.append, args=(0, pcm(1, 15_000), b""))
    monkeypatch.setattr("core.audio.time", SimpleNamespace(monotonic=monotonic))
    assert buffer.append(0, pcm(21), b"")
    assert play(buffer)[-1] == 12_000
    producer.start()
    try:
        assert ready.wait(2)
        # The new packet is not published yet. PCM already in the queue must
        # still reach the callback while the writer is suspended.
        assert np.all(play(buffer) == 12_000)
        assert buffer.rebuffers == 0
    finally:
        release.set()
        producer.join(timeout=2)
    assert not producer.is_alive()
    assert buffer.poll()[1] == 20 * FRAMES * 2


def test_full_opening_burst_bridges_a_five_callback_delivery_gap(monkeypatch):
    rate, frames = 48_000, 512
    now = 0.0
    monkeypatch.setattr("core.audio.time", SimpleNamespace(monotonic=lambda: now))
    buffer = SpeakerBuffer(rate, PlaybackGeneration(), frames, network_stream=True)
    # Sixteen 20 ms packets arrive together. The next burst arrives five
    # device callbacks (53.3 ms) after that first burst would have run dry.
    packet = np.full(rate // 50, 12000, dtype="<i2").tobytes()
    rendered = []
    for step in range(80):
        now = step * frames / rate
        if step in (0, 35):
            for _ in range(16):
                assert buffer.append(0, packet, b"")
        if step == 35:
            buffer.finish(0)
        out = bytearray(frames * 2)
        buffer.callback(out, frames, CLOCK, None)
        rendered.append(np.frombuffer(out, dtype="<i2"))
    assert buffer.mid_reply_rebuffers == 0, buffer.rebuffer_seconds
    assert buffer.rebuffers == 0
    assert 0 <= buffer.first_pcm_at <= .075
    samples = np.concatenate(rendered)
    voiced = np.flatnonzero(samples)
    assert voiced.size == 32 * (rate // 50) - 2
    assert voiced[-1] - voiced[0] + 1 == voiced.size


def test_completed_network_reply_skips_opening_jitter_guard(monkeypatch):
    monkeypatch.setattr("core.audio.time", SimpleNamespace(monotonic=lambda: 0.0))
    buffer = SpeakerBuffer(RATE, PlaybackGeneration(), FRAMES, network_stream=True)
    assert buffer.append(0, pcm(1), b"")
    buffer.finish(0)
    assert play(buffer).any()
    assert buffer.first_pcm_at == 0.0


def test_recovery_learns_a_burst_gap_and_prevents_a_repeated_stall(monkeypatch):
    generation = PlaybackGeneration()
    buffer = SpeakerBuffer(RATE, generation, FRAMES, prebuffer=.18)
    now = 0.0
    monkeypatch.setattr("core.audio.time", SimpleNamespace(monotonic=lambda: now))
    first_burst = pcm(18)
    follow_up = pcm(30)
    assert buffer.append(0, first_burst, b"")
    for stamp in range(18):
        now = stamp / 100
        assert play(buffer)[-1] == 12_000
    now = .18
    play(buffer)
    assert buffer.rebuffers == 1
    assert buffer.prebuffer_seconds == .28

    now = .38
    assert buffer.append(0, follow_up, b"")
    assert not play(buffer).any()
    assert buffer.prebuffer_seconds == .38
    buffer.finish(0)
    for stamp in range(30):
        now = .39 + stamp / 100
        play(buffer)
    assert buffer.prebuffer_seconds == .38
    assert buffer.mid_reply_rebuffers == 1
    assert abs(buffer.rebuffer_seconds - .21) < .001
    assert buffer.late_end_markers == 0

    reopened = SpeakerBuffer(RATE, generation, FRAMES, prebuffer=.18,
                             recovered_prebuffer=buffer.prebuffer_seconds)
    now = 10.0
    assert reopened.append(0, first_burst, b"")
    for stamp in range(38):
        now = 10.0 + stamp / 100
        assert not play(reopened).any()
    now = 10.38
    assert reopened.append(0, follow_up, b"")
    assert play(reopened)[-1] == 12_000
    reopened.finish(0)
    for stamp in range(47):
        now = 10.39 + stamp / 100
        play(reopened)
    assert reopened.rebuffers == 0
    assert reopened.poll()[1] == 0


def test_delayed_end_marker_does_not_retain_an_unneeded_cushion():
    buffer = SpeakerBuffer(RATE, PlaybackGeneration(), FRAMES, prebuffer=.18)
    assert buffer.append(0, pcm(18), b"")
    for _ in range(19):
        play(buffer)
    assert buffer.prebuffer_seconds == .28
    buffer.finish(0)
    play(buffer)
    assert buffer.prebuffer_seconds == .18
    assert buffer.late_end_markers == 1
    assert buffer.mid_reply_rebuffers == 0


def test_device_underflow_is_detected_independently_of_queue_starvation():
    buffer = SpeakerBuffer(RATE, PlaybackGeneration(), FRAMES)
    out = bytearray(FRAMES * 2)
    buffer.callback(out, FRAMES, CLOCK, SimpleNamespace(output_underflow=True))
    assert buffer.hardware_underruns == 1
    assert buffer.rebuffers == buffer.mid_reply_rebuffers == buffer.late_end_markers == 0
    assert buffer.first_pcm_at is None


def test_boundary_is_acknowledged_after_the_last_decay_block(monkeypatch):
    frames = 32
    buffer = SpeakerBuffer(RATE, PlaybackGeneration(), frames, prebuffer=.12)
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr("core.audio.time", SimpleNamespace(monotonic=lambda: clock.now))

    def render():
        buffer.callback(bytearray(frames * 2), frames, CLOCK, None)
        clock.now += frames / RATE

    assert buffer.append(0, pcm(12), b"")
    for _ in range(12 * FRAMES // frames):
        render()
    buffer.finish(0)
    dac_ends = []
    for callback_index in range(3):
        render()
        assert buffer.boundary_drained is (callback_index == 2)
        receipts, queued, dac_end = buffer.poll()
        assert not queued and not receipts
        dac_ends.append(dac_end)
    assert dac_ends[0] < dac_ends[1] < dac_ends[2]


def test_generation_change_during_callback_silences_inflight_pcm(monkeypatch):
    generation = PlaybackGeneration()
    buffer = SpeakerBuffer(RATE, generation, FRAMES, prebuffer=.18)
    data = pcm(18)
    assert buffer.append(0, data, data)
    taper = buffer._taper_samples

    def interrupt(signal, remaining):
        taper(signal, remaining)
        generation.advance()

    monkeypatch.setattr(buffer, "_taper_samples", interrupt)
    assert not play(buffer).any()
    assert buffer.poll() == ([], 0, 0.0)
    assert not play(buffer).any()


def test_new_pcm_can_follow_a_fade_inside_one_callback():
    frames = 32
    buffer = SpeakerBuffer(RATE, PlaybackGeneration(), frames, prebuffer=.18)
    original = np.full(frames * 135, 12_000, dtype="<i2").tobytes()
    follow_up = np.full(frames * 12, 14_000, dtype="<i2").tobytes()

    def callback():
        output = bytearray(frames * 2)
        buffer.callback(output, frames, CLOCK, None)
        return np.frombuffer(output, dtype="<i2")

    assert buffer.append(0, original, b"")
    for _ in range(136):
        callback()
    assert buffer.append(0, follow_up, b"")
    buffer.finish(0)
    callback()
    assert callback()[-1] > 0
    assert buffer.poll()[1] == len(follow_up) - (frames - 8) * 2
