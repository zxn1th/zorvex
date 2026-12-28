"""Score a local openWakeWord ONNX model against labeled WAV clips offline."""
from __future__ import annotations

import argparse
import json
import math
import wave
from importlib.util import find_spec
from pathlib import Path


_SAMPLE_RATE = 16_000
_FRAME_SAMPLES = 1280
_SAMPLE_BYTES = 2
_WARMUP_FRAMES = 5
_RESET_SEED = 0
_MAX_CLIPS = 512
_MAX_CLIP_SECONDS = 60
_MAX_TOTAL_SECONDS = 600
_FEATURE_MODELS = ("melspectrogram.onnx", "embedding_model.onnx")


def _clip_pcm(path: Path, remaining_samples: int) -> bytes:
    if not path.is_file():
        raise ValueError(f"{path}: expected a local WAV file")
    try:
        with wave.open(str(path), "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, _SAMPLE_RATE):
                raise ValueError(f"{path}: expected 16 kHz mono PCM16 WAV")
            count = source.getnframes()
            if not _FRAME_SAMPLES <= count <= _MAX_CLIP_SECONDS * _SAMPLE_RATE:
                raise ValueError(f"{path}: clip must be between 80 ms and {_MAX_CLIP_SECONDS} seconds")
            if count > remaining_samples:
                raise ValueError(f"Total clip duration exceeds {_MAX_TOTAL_SECONDS} seconds")
            pcm = source.readframes(count + 1)
    except (EOFError, OSError, wave.Error) as exc:
        raise ValueError(f"{path}: cannot read PCM WAV ({exc})") from exc
    if len(pcm) != count * _SAMPLE_BYTES:
        raise ValueError(f"{path}: incomplete PCM payload")
    return pcm


def _load_model(path: Path):
    package = find_spec("openwakeword")
    if package is None or package.origin is None or find_spec("onnxruntime") is None:
        raise ValueError("The checker requires an existing openWakeWord and ONNX Runtime installation")
    assets = Path(package.origin).resolve().parent / "resources" / "models"
    missing = [name for name in _FEATURE_MODELS if not (assets / name).is_file()]
    if missing:
        raise ValueError("Missing local openWakeWord feature models: " + ", ".join(missing))

    from openwakeword.model import Model

    return Model(wakeword_models=[str(path.resolve())], inference_framework="onnx")


def _maximum_score(model, pcm: bytes) -> float:
    import numpy as np

    # openWakeWord seeds its feature history from NumPy's legacy random state.
    state = np.random.get_state()
    try:
        np.random.seed(_RESET_SEED)
        model.reset()
    finally:
        np.random.set_state(state)
    # openWakeWord suppresses predictions on the first five model frames.
    silence = np.zeros(_FRAME_SAMPLES, dtype=np.int16)
    for _ in range(_WARMUP_FRAMES):
        model.predict(silence)
    maximum = 0.0
    frame_bytes = _FRAME_SAMPLES * _SAMPLE_BYTES
    for start in range(0, len(pcm), frame_bytes):
        block = pcm[start:start + frame_bytes].ljust(frame_bytes, b"\0")
        predictions = model.predict(np.frombuffer(block, dtype="<i2"))
        if not isinstance(predictions, dict) or not predictions:
            raise ValueError("The model did not return wake scores")
        scores = {key: float(score) for key, score in predictions.items()}
        if any(not math.isfinite(score) or not 0 <= score <= 1 for score in scores.values()):
            raise ValueError("The model returned a score outside [0, 1]")
        preferred = max((score for key, score in scores.items()
                         if "zorvex" in key.lower() or "jarvis" in key.lower()), default=0.0)
        maximum = max(maximum, preferred or max(scores.values()))
    return maximum


def check_wake_model(model_path: Path, positive: list[Path], negative: list[Path],
                     threshold: float = 0.5) -> dict:
    """Read and validate all labeled clips, then score them using local assets."""
    if model_path.suffix != ".onnx" or not model_path.is_file():
        raise ValueError(f"{model_path}: expected an existing .onnx model file")
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("Threshold must be between 0 and 1")
    if not positive or not negative or len(positive) + len(negative) > _MAX_CLIPS:
        raise ValueError(f"Supply at least one clip of each label and at most {_MAX_CLIPS} total")

    seen = set()
    clips = []
    remaining = _MAX_TOTAL_SECONDS * _SAMPLE_RATE
    for label, paths in (("positive", positive), ("negative", negative)):
        for path in paths:
            resolved = path.resolve()
            if resolved in seen:
                raise ValueError(f"{path}: duplicate clip")
            seen.add(resolved)
            pcm = _clip_pcm(path, remaining)
            remaining -= len(pcm) // _SAMPLE_BYTES
            clips.append((label, path, pcm))

    model = _load_model(model_path)
    results = []
    for label, path, pcm in clips:
        score = _maximum_score(model, pcm)
        results.append({
            "clip": str(path),
            "label": label,
            "duration_seconds": len(pcm) / (_SAMPLE_RATE * _SAMPLE_BYTES),
            "max_score": score,
            "accepted": score >= threshold,
        })
    false_accepts = sum(row["accepted"] for row in results if row["label"] == "negative")
    misses = sum(not row["accepted"] for row in results if row["label"] == "positive")
    return {
        "measurement": "supplied_labeled_wav_clips",
        "model": str(model_path),
        "threshold": threshold,
        "frame_ms": 80,
        "leading_warmup_ms": 80 * _WARMUP_FRAMES,
        "trailing_padding": "zeros_to_complete_final_frame",
        "model_reset_seed": _RESET_SEED,
        "positive_clips": len(positive),
        "negative_clips": len(negative),
        "false_accepts": false_accepts,
        "false_accept_rate_per_negative_clip": false_accepts / len(negative),
        "misses": misses,
        "miss_rate_per_positive_clip": misses / len(positive),
        "clips": results,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path, help="Existing local ONNX file")
    parser.add_argument("--positive", required=True, action="extend", nargs="+", type=Path,
                        help="WAV clips containing the wake phrase")
    parser.add_argument("--negative", required=True, action="extend", nargs="+", type=Path,
                        help="WAV clips without the wake phrase")
    parser.add_argument("--threshold", type=float, default=0.5)
    args = parser.parse_args(argv)
    try:
        result = check_wake_model(args.model, args.positive, args.negative, args.threshold)
    except Exception as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
