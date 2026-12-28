import asyncio

import pytest

from core.rolling_recognition import RollingRecognition


_CAPTURE = b"\x34\x12" * 320
_SILENCE = bytes(640)


def test_uses_one_guess_per_pause_and_reuses_only_an_exact_turn():
    async def scenario():
        calls = []

        class Recognizer:
            async def transcribe_rolling(self, pcm, sample_rate):
                calls.append((pcm, sample_rate))
                return " ready "

        rolling = RollingRecognition(Recognizer())
        rolling.consider([_CAPTURE], len(_CAPTURE), 21.0)
        assert rolling.busy and rolling.partial_text() == ""
        await asyncio.sleep(0)
        assert not rolling.busy and rolling.partial_text() == "ready"
        rolling.consider([_CAPTURE], len(_CAPTURE), 21.0)
        assert calls == [(_CAPTURE + _SILENCE * 2, 16_000)]
        assert rolling.take(_CAPTURE + _SILENCE + _CAPTURE) is None
        assert rolling.partial_text() == ""

        rolling.consider([_CAPTURE], len(_CAPTURE), 1.0)
        job = rolling.take(_CAPTURE + _SILENCE)
        assert job is not None
        assert await rolling.result(job) == "ready"
        assert rolling.take(_CAPTURE + _SILENCE) is None
        assert calls == [(_CAPTURE + _SILENCE * 2, 16_000), (_CAPTURE + _SILENCE, 16_000)]
        await rolling.close()

    asyncio.run(scenario())


def test_discard_skips_unstarted_work_and_never_overlaps_an_active_guess():
    async def scenario():
        calls = []
        started = asyncio.Event()
        released = asyncio.Event()

        class Recognizer:
            async def transcribe_rolling(self, pcm, sample_rate):
                calls.append(pcm)
                started.set()
                await released.wait()
                return "discard me"

        rolling = RollingRecognition(Recognizer())
        rolling.consider([_CAPTURE], len(_CAPTURE), 20.0)
        rolling.discard()
        await asyncio.sleep(0)
        assert calls == []

        rolling.consider([_CAPTURE], len(_CAPTURE), 20.0)
        await started.wait()
        rolling.discard()
        rolling.consider([_CAPTURE], len(_CAPTURE), 40.0)
        assert rolling.busy
        released.set()
        await asyncio.sleep(0)
        assert calls == [_CAPTURE + _SILENCE]
        assert rolling.partial_text() == ""
        assert rolling.take(_CAPTURE + _SILENCE) is None
        await rolling.close()

    asyncio.run(scenario())


def test_large_or_misaligned_turn_falls_back_without_starting_work():
    async def scenario():
        class Recognizer:
            async def transcribe_rolling(self, pcm, sample_rate):
                pytest.fail("Ineligible audio must not reach the recognizer")

        rolling = RollingRecognition(Recognizer())
        rolling.consider([_CAPTURE * 200], len(_CAPTURE) * 200, 20.0)
        rolling.consider([_CAPTURE[:-1]], len(_CAPTURE) - 1, 20.0)
        rolling.consider([_CAPTURE], len(_CAPTURE) * 2, 20.0)
        rolling.consider([_CAPTURE], len(_CAPTURE), float("inf"))
        assert not rolling.busy
        await asyncio.sleep(0)
        await rolling.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("bad_result", ["", " ", RuntimeError("decode failed"), asyncio.CancelledError()])
def test_failed_or_cancelled_guess_returns_batch_fallback(bad_result):
    async def scenario():
        class Recognizer:
            async def transcribe_rolling(self, pcm, sample_rate):
                if isinstance(bad_result, BaseException):
                    raise bad_result
                return bad_result

        rolling = RollingRecognition(Recognizer())
        rolling.consider([_CAPTURE], len(_CAPTURE), 20.0)
        job = rolling.take(_CAPTURE + _SILENCE)
        assert job is not None
        assert await rolling.result(job) is None
        await rolling.close()

    asyncio.run(scenario())


def test_cancelled_waiter_leaves_owned_work_and_shutdown_joins_cleanup():
    async def scenario():
        started = asyncio.Event()
        cleanup_started = asyncio.Event()
        cleanup_release = asyncio.Event()

        class Recognizer:
            async def transcribe_rolling(self, pcm, sample_rate):
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cleanup_started.set()
                    await cleanup_release.wait()
                    raise

        rolling = RollingRecognition(Recognizer())
        rolling.consider([_CAPTURE], len(_CAPTURE), 20.0)
        job = rolling.take(_CAPTURE + _SILENCE)
        assert job is not None
        waiter = asyncio.create_task(rolling.result(job))
        await started.wait()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert rolling.busy and not cleanup_started.is_set()

        shutdown = asyncio.create_task(rolling.close())
        await cleanup_started.wait()
        assert not shutdown.done()
        cleanup_release.set()
        await shutdown
        assert not rolling.busy and job.cancelled()

    asyncio.run(scenario())
