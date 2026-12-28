"""Measure local synthesis with fixed phrases and without opening a speaker."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import aclosing
import json
import platform
from pathlib import Path
import resource
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from providers import audio


FIXTURES = (
    ("short", "en-US", "Systems ready."),
    ("numbers", "en-US", "The reading is 3.14. Check items 2, 7, and 19 at 9:30."),
    ("hindi", "hi-IN", "सभी प्रणालियाँ तैयार हैं। अगली जाँच नौ बजे है।"),
    ("mixed", "hi-IN", "Zorvex, रिपोर्ट तैयार है। Please check status at 9:30."),
    ("long", "en-US", (
        "The system is ready for the next check. Each result will be reported in order, "
        "and the assistant will continue after a short pause. "
    ) * 12),
)


def signal_metrics(pcm: bytes) -> dict:
    if not pcm or len(pcm) % audio.SAMPLE_WIDTH:
        raise ValueError("The provider must produce nonempty, frame-aligned PCM16.")
    frames = np.frombuffer(pcm, dtype="<i2")
    samples = frames.astype(np.float64) / 32768
    return {
        "frames": frames.size,
        "peak_fs": float(np.abs(samples).max()),
        "rms_fs": float(np.sqrt(np.mean(samples ** 2))),
        "dc_offset_fs": float(samples.mean()),
        "full_scale_percent": 100 * np.count_nonzero((frames == -32768) | (frames == 32767)) / frames.size,
    }


async def measure(voice, text: str, language: str) -> tuple[dict, bytes]:
    started = time.perf_counter()
    first = previous = None
    max_gap = 0.0
    chunks = []
    async with aclosing(voice.speak(text, language=language)) as stream:
        async for data in stream:
            if not data:
                continue
            if len(data) % audio.SAMPLE_WIDTH:
                raise ValueError("A provider chunk ends inside a PCM16 frame.")
            now = time.perf_counter()
            if first is None:
                first = now - started
            if previous is not None:
                max_gap = max(max_gap, now - previous)
            previous = now
            chunks.append(data)
    elapsed = time.perf_counter() - started
    pcm = b"".join(chunks)
    metrics = signal_metrics(pcm)
    duration = metrics["frames"] / audio.SPEAKER_RATE
    metrics.update(
        synthesis_s=elapsed,
        audio_s=duration,
        realtime_factor=elapsed / duration,
        first_pcm_s=first,
        max_pcm_gap_s=max_gap,
        chunks=len(chunks),
        voice=getattr(voice, "last_voice", None) or voice.timing_name,
    )
    return metrics, pcm


def make_voice(args):
    if args.provider == "system":
        from providers.tts_system import SystemTTS

        return SystemTTS({"voice": args.voice or "", "rate": args.rate})

    from providers import tts_piper

    if args.voice is None or args.voice not in tts_piper.installed():
        raise ValueError("Piper diagnostics require --voice with an installed model name.")
    return tts_piper.PiperTTS({
        "voice": args.voice,
        "speed": args.speed,
        "follow_language": args.follow_language,
    })


async def diagnose(voice, wav_dir: Path | None, repetitions: int) -> list[dict]:
    results = []
    try:
        for repetition in range(1, repetitions + 1):
            for name, language, text in FIXTURES:
                metrics, pcm = await measure(voice, text, language)
                results.append({"fixture": name, "repetition": repetition, **metrics})
                if wav_dir is not None:
                    with (wav_dir / f"{repetition}-{name}.wav").open("xb") as file:
                        file.write(audio.to_wav(pcm, audio.SPEAKER_RATE))
    finally:
        close = getattr(voice, "aclose", None)
        if close is not None:
            await close()
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("system", "piper"), default="system")
    parser.add_argument("--voice", help="Installed macOS voice or Piper model name")
    parser.add_argument("--rate", type=int, default=0, help="System voice speaking-rate setting")
    parser.add_argument("--speed", type=float, default=1.0, help="Piper speaking speed")
    parser.add_argument("--follow-language", action="store_true", help="Use installed Piper voices by locale")
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--wav-dir", type=Path, help="Write fixture WAVs to this existing directory")
    args = parser.parse_args(argv)
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    if args.wav_dir is not None and not args.wav_dir.is_dir():
        parser.error("--wav-dir must be an existing directory")
    try:
        voice = make_voice(args)
        started = time.perf_counter()
        cases = asyncio.run(diagnose(voice, args.wav_dir, args.repetitions))
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        parser.exit(1, f"TTS diagnostic failed ({type(exc).__name__}): {exc}\n")
    usage = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    rss_unit = 1 if sys.platform == "darwin" else 1024
    print(json.dumps({
        "provider": args.provider,
        "platform": platform.system(),
        "sample_rate_hz": audio.SPEAKER_RATE,
        "channels": audio.CHANNELS,
        "pcm_format": "signed 16-bit little-endian",
        "wall_s": time.perf_counter() - started,
        "process_cpu_s": usage.ru_utime + usage.ru_stime,
        "child_cpu_s": children.ru_utime + children.ru_stime,
        "process_max_rss_bytes": usage.ru_maxrss * rss_unit,
        "child_max_rss_bytes": children.ru_maxrss * rss_unit,
        "cases": cases,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
