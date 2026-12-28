"""Use generated PCM and a fake model to verify the offline checker."""
import json
import struct
import sys
import wave
from types import ModuleType, SimpleNamespace

import pytest

from scripts import check_wake_model as checker


def _wav(path, samples, *, rate=16_000, channels=1):
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    with wave.open(str(path), "wb") as target:
        target.setnchannels(channels)
        target.setsampwidth(2)
        target.setframerate(rate)
        target.writeframes(pcm)
    return path


class _Model:
    def __init__(self):
        self.resets = 0
        self.blocks = []

    def reset(self):
        self.resets += 1

    def predict(self, samples):
        assert samples.shape == (1280,)
        assert samples.dtype.str == "<i2"
        self.blocks.append((int(samples.max()), int(samples[-1])))
        return {"zorvex": self.blocks[-1][0] / 100, "other": 0.99}


@pytest.fixture
def model_path(tmp_path):
    # The test placeholder exercises path validation and is never loaded.
    model = tmp_path / "zorvex.onnx"
    model.touch()
    return model


def test_cli_reports_clip_scores_errors_and_zero_padding(tmp_path, monkeypatch, capsys, model_path):
    positive = _wav(tmp_path / "detected.wav", [40] * 1280 + [50])
    missed = _wav(tmp_path / "missed.wav", [40] * 1280)
    false_accept = _wav(tmp_path / "false-accept.wav", [60] * 1280)
    rejected = _wav(tmp_path / "rejected.wav", [20] * 1280)
    model = _Model()
    inputs = []

    def load(path):
        inputs.append(path)
        return model

    monkeypatch.setattr(checker, "_load_model", load)
    assert checker.main([
        "--model", str(model_path), "--positive", str(positive), str(missed),
        "--negative", str(false_accept), "--negative", str(rejected), "--threshold", "0.5",
    ]) == 0

    out = capsys.readouterr()
    assert out.err == ""
    assert inputs == [model_path]
    report = json.loads(out.out)
    assert report["measurement"] == "supplied_labeled_wav_clips"
    assert report["frame_ms"] == 80
    assert report["leading_warmup_ms"] == 400
    assert report["trailing_padding"] == "zeros_to_complete_final_frame"
    assert report["false_accepts"] == report["misses"] == 1
    assert report["false_accept_rate_per_negative_clip"] == report["miss_rate_per_positive_clip"] == 0.5
    assert [row["max_score"] for row in report["clips"]] == [0.5, 0.4, 0.6, 0.2]
    assert [row["accepted"] for row in report["clips"]] == [True, False, True, False]
    assert model.resets == 4
    warmup = [(0, 0)] * 5
    assert model.blocks == (
        warmup + [(40, 40), (50, 0)] + warmup + [(40, 40)]
        + warmup + [(60, 60)] + warmup + [(20, 20)]
    )


@pytest.mark.parametrize("invalid", ["stereo", "rate", "short", "truncated", "duplicate", "too_many", "too_long"])
def test_bad_input_never_loads_the_model(tmp_path, monkeypatch, invalid, model_path):
    def unexpected(_path):
        pytest.fail("Invalid clips must be rejected before creating a model")

    monkeypatch.setattr(checker, "_load_model", unexpected)
    positive = _wav(tmp_path / "positive.wav", [40] * 1280)
    negative = tmp_path / "negative.wav"
    if invalid == "stereo":
        _wav(negative, [40] * 2560, channels=2)
    elif invalid == "rate":
        _wav(negative, [40] * 1280, rate=8000)
    elif invalid == "short":
        _wav(negative, [40] * 1279)
    elif invalid == "truncated":
        _wav(negative, [40] * 1280)
        negative.write_bytes(negative.read_bytes()[:-1])
    elif invalid == "duplicate":
        negative = positive
    elif invalid == "too_many":
        monkeypatch.setattr(checker, "_MAX_CLIPS", 1)
        _wav(negative, [40] * 1280)
    else:
        monkeypatch.setattr(checker, "_MAX_TOTAL_SECONDS", 0.10)
        _wav(negative, [40] * 1280)

    with pytest.raises(ValueError):
        checker.check_wake_model(model_path, [positive], [negative])


def test_load_checks_packages_and_exact_local_onnx_assets(tmp_path, monkeypatch, model_path):
    mock_package = ModuleType("openwakeword")
    mock_model = ModuleType("openwakeword.model")
    inputs = []

    def constructor(**kwargs):
        inputs.append(kwargs)
        return _Model()

    mock_model.Model = constructor
    monkeypatch.setitem(sys.modules, "openwakeword", mock_package)
    monkeypatch.setitem(sys.modules, "openwakeword.model", mock_model)
    monkeypatch.setattr(checker, "find_spec", lambda _: None)
    with pytest.raises(ValueError, match="existing openWakeWord and ONNX Runtime"):
        checker._load_model(model_path)
    assert not inputs

    package = tmp_path / "openwakeword" / "__init__.py"
    monkeypatch.setattr(checker, "find_spec", lambda _: SimpleNamespace(origin=str(package)))
    assets = package.parent / "resources" / "models"
    assets.mkdir(parents=True)
    (assets / "melspectrogram.tflite").touch()
    with pytest.raises(ValueError, match="melspectrogram.onnx, embedding_model.onnx"):
        checker._load_model(model_path)
    assert not inputs

    (assets / "melspectrogram.onnx").touch()
    (assets / "embedding_model.onnx").touch()
    assert isinstance(checker._load_model(model_path), _Model)
    assert inputs == [{"wakeword_models": [str(model_path.resolve())], "inference_framework": "onnx"}]


def test_invalid_predictions_do_not_report_accuracy(tmp_path, monkeypatch, model_path):
    model = _Model()
    monkeypatch.setattr(model, "predict", lambda _: {"zorvex": float("nan")})
    monkeypatch.setattr(checker, "_load_model", lambda _: model)
    positive = _wav(tmp_path / "positive.wav", [40] * 1280)
    negative = _wav(tmp_path / "negative.wav", [40] * 1280)
    with pytest.raises(ValueError, match=r"outside \[0, 1\]"):
        checker.check_wake_model(model_path, [positive], [negative])
