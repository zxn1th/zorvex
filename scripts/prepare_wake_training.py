"""Prepare an offline, explicit Zorvex wake-word training command and config."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shlex
import sys


ROOT = Path(__file__).resolve().parents[1]


def _require(path: Path, *, directory: bool = False) -> Path:
    path = path.expanduser().resolve()
    if not (path.is_dir() if directory else path.is_file()):
        raise ValueError(f"Required {'directory' if directory else 'file'} is missing: {path}")
    return path


def prepare(args) -> tuple[Path, list[str]]:
    trainer = _require(args.openwakeword / "openwakeword" / "train.py")
    generator = _require(args.piper / "generate_samples.py").parent
    checkpoint = _require(generator / "models" / "en-us-libritts-high.pt")
    _require(checkpoint.with_suffix(".pt.json"))
    room_impulses = _require(args.rir, directory=True)
    background = _require(args.background, directory=True)
    validation = _require(args.validation_features)
    negatives = _require(args.negative_features)
    output = args.output.expanduser().resolve()
    if output.is_relative_to(ROOT):
        raise ValueError("Choose a training output directory outside the Zorvex checkout.")
    configuration = {
        "model_name": "zorvex",
        "target_phrase": ["zorvex"],
        "custom_negative_phrases": ["hey jarvis", "vortex"],
        "n_samples": 20_000,
        "n_samples_val": 2_000,
        "tts_batch_size": 48,
        "augmentation_batch_size": 16,
        "piper_sample_generator_path": str(generator),
        "output_dir": str(output),
        "rir_paths": [str(room_impulses)],
        "background_paths": [str(background)],
        "background_paths_duplication_rate": [1],
        "false_positive_validation_data_path": str(validation),
        "augmentation_rounds": 1,
        "feature_data_files": {"background_reference": str(negatives)},
        "batch_n_per_class": {"background_reference": 1024, "adversarial_negative": 50, "positive": 50},
        "model_type": "dnn",
        "layer_size": 32,
        "steps": 50_000,
        "max_negative_weight": 1500,
        "target_false_positives_per_hour": 0.2,
    }
    output.mkdir(parents=True, exist_ok=True)
    config_path = output / "zorvex-training.json"
    with config_path.open("x", encoding="utf-8") as target:
        json.dump(configuration, target, indent=2)
        target.write("\n")
    command = [
        sys.executable, str(trainer), "--training_config", str(config_path),
        "--generate_clips", "--augment_clips", "--train_model",
    ]
    return config_path, command


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openwakeword", type=Path, required=True, help="Pinned openWakeWord source checkout")
    parser.add_argument("--piper", type=Path, required=True, help="Pinned Piper sample generator source checkout")
    parser.add_argument("--rir", type=Path, required=True, help="Local directory of room impulse responses")
    parser.add_argument("--background", type=Path, required=True, help="Local directory of background audio")
    parser.add_argument("--validation-features", type=Path, required=True, help="Held-out features in NumPy format")
    parser.add_argument("--negative-features", type=Path, required=True, help="Training negative features in NumPy format")
    parser.add_argument("--output", type=Path, required=True, help="Training directory outside the assistant checkout")
    args = parser.parse_args(argv)
    try:
        config_path, command = prepare(args)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Config written to {config_path}")
    print(shlex.join(command))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
