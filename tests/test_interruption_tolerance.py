import asyncio

import pytest

from core.interruption_tolerance import InterruptionTolerance


_VOICE = b"\x34\x12" * 320
_QUIET = bytes(640)
_ONSET = [_VOICE] * 16


@pytest.mark.parametrize("text", ["Yeah!", " MM–hm. ", "okay", "ठीक है।", " Theek   hai "])
def test_bare_acknowledgments_are_suppressed_after_trailing_quiet(text):
    async def scenario():
        calls = []

        async def recognize(pcm, sample_rate):
            calls.append((pcm, sample_rate))
            return text

        tolerance = InterruptionTolerance(recognize)
        assert tolerance.start(_ONSET, 0.32)
        assert tolerance.feed(_VOICE, True, 0.34) is None
        assert tolerance.feed(_QUIET, False, 0.36) is None
        await asyncio.sleep(0)
        assert calls == []
        assert tolerance.feed(_QUIET, False, 0.38) is None
        await asyncio.sleep(0)
        assert tolerance.poll(0.38) == []
        assert calls == [(_VOICE * 17, 16_000)]
        assert not tolerance.active
        await tolerance.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("text", ["Okay, stop", "हाँ, रुको", "", None, RuntimeError("bad decode")])
def test_non_acknowledgment_or_failed_recognition_releases_all_chunks(text):
    async def scenario():
        async def recognize(pcm, sample_rate):
            if isinstance(text, Exception):
                raise text
            return text

        tolerance = InterruptionTolerance(recognize)
        assert tolerance.start(_ONSET, 0.32)
        assert tolerance.feed(_QUIET, False, 0.34) is None
        assert tolerance.feed(_QUIET, False, 0.36) is None
        await asyncio.sleep(0)
        assert tolerance.poll(0.39) == _ONSET + [_QUIET] * 2
        assert not tolerance.active
        await tolerance.close()

    asyncio.run(scenario())


def test_long_or_resumed_speech_preserves_interruption():
    async def scenario():
        async def recognize(pcm, sample_rate):
            return "okay"

        tolerance = InterruptionTolerance(recognize)
        assert not tolerance.start([_VOICE] * 22, 0.44)
        assert tolerance.start(_ONSET, 0.32)
        for index in range(5):
            assert tolerance.feed(_VOICE, True, 0.34 + index * 0.02) is None
        assert tolerance.feed(_VOICE, True, 0.44) == [_VOICE] * 22

        assert tolerance.start(_ONSET, 1.32)
        tolerance.feed(_QUIET, False, 1.34)
        tolerance.feed(_QUIET, False, 1.36)
        await asyncio.sleep(0)
        assert tolerance.feed(_VOICE, True, 1.38) == _ONSET + [_QUIET] * 2 + [_VOICE]
        await tolerance.close()

    asyncio.run(scenario())


def test_deadline_gives_precedence_to_interruption_and_prevents_overlapping_recognition():
    async def scenario():
        started = asyncio.Event()
        done = asyncio.Event()

        async def recognize(pcm, sample_rate):
            started.set()
            await done.wait()
            return "okay"

        tolerance = InterruptionTolerance(recognize)
        assert tolerance.start(_ONSET, 0.32)
        tolerance.feed(_QUIET, False, 0.34)
        tolerance.feed(_QUIET, False, 0.36)
        await started.wait()
        assert tolerance.poll(0.519) is None
        assert tolerance.poll(0.520) == _ONSET + [_QUIET] * 2
        assert not tolerance.start(_ONSET, 0.53)
        done.set()
        await asyncio.sleep(0)
        assert tolerance.poll(0.54) is None
        assert tolerance.start(_ONSET, 1.32)
        assert tolerance.release() == _ONSET
        await tolerance.close()

    asyncio.run(scenario())


def test_discard_blocks_unstarted_recognition_and_extra_pcm_is_bounded():
    async def scenario():
        async def recognize(pcm, sample_rate):
            pytest.fail("Unstarted discarded work must never reach recognition")

        tolerance = InterruptionTolerance(recognize)
        assert tolerance.start(_ONSET, 1.0)
        for _ in range(9):
            assert tolerance.feed(_QUIET, False, 1.0) is None
        assert tolerance.feed(_QUIET, False, 1.0) == _ONSET + [_QUIET] * 10
        await asyncio.sleep(0)
        assert tolerance.start(_ONSET, 2.0)
        tolerance.feed(_QUIET, False, 2.02)
        tolerance.feed(_QUIET, False, 2.04)
        tolerance.discard()
        await asyncio.sleep(0)
        assert not tolerance.active
        assert tolerance.release() == []
        await tolerance.close()

    asyncio.run(scenario())


def test_close_joins_running_recognizer_after_cancellation():
    async def scenario():
        started = asyncio.Event()
        cancelling = asyncio.Event()
        release_cleanup = asyncio.Event()

        async def recognize(pcm, sample_rate):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelling.set()
                await release_cleanup.wait()
                raise

        tolerance = InterruptionTolerance(recognize)
        tolerance.start(_ONSET, 0.32)
        tolerance.feed(_QUIET, False, 0.34)
        tolerance.feed(_QUIET, False, 0.36)
        await started.wait()
        shutdown = asyncio.create_task(tolerance.close())
        await cancelling.wait()
        assert not tolerance.active
        assert not shutdown.done()
        release_cleanup.set()
        await shutdown
        assert not tolerance.start(_ONSET, 0.52)

    asyncio.run(scenario())
