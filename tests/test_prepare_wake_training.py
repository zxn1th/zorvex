import json
from pathlib import Path
import shlex

import pytest

from scripts.prepare_wake_training import main


def _training_args(tmp_path):
    upstream = tmp_path / "upstream source"
    piper = tmp_path / "piper"
    (upstream / "openwakeword").mkdir(parents=True)
    (piper / "models").mkdir(parents=True)
    (upstream / "openwakeword" / "train.py").write_text("raise AssertionError('trainer imported')")
    (piper / "generate_samples.py").write_text("raise AssertionError('piper imported')")
    for name in ("en-us-libritts-high.pt", "en-us-libritts-high.pt.json"):
        (piper / "models" / name).touch()
    rir, background = tmp_path / "rir", tmp_path / "background"
    rir.mkdir()
    background.mkdir()
    validation, negative = tmp_path / "validation.npy", tmp_path / "negative.npy"
    validation.touch()
    negative.touch()
    output = tmp_path / "staging path"
    return [
        "--openwakeword", str(upstream), "--piper", str(piper), "--rir", str(rir),
        "--background", str(background), "--validation-features", str(validation),
        "--negative-features", str(negative), "--output", str(output),
    ], output


def test_prepare_writes_only_configuration_and_prints_literal_training_args(tmp_path, capsys):
    args, output = _training_args(tmp_path)
    assert main(args) == 0
    files = list(output.iterdir())
    assert [file.name for file in files] == ["zorvex-training.json"]
    config = json.loads(files[0].read_text(encoding="utf-8"))
    assert config["model_name"] == "zorvex"
    assert config["target_phrase"] == ["zorvex"]
    assert config["output_dir"] == str(output.resolve())
    assert set(config["feature_data_files"]) < set(config["batch_n_per_class"])
    command = shlex.split(capsys.readouterr().out.splitlines()[-1])
    assert Path(command[1]).name == "train.py"
    assert command[2:] == [
        "--training_config", str(files[0].resolve()), "--generate_clips", "--augment_clips", "--train_model",
    ]
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2
    assert json.loads(files[0].read_text(encoding="utf-8")) == config


def test_prepare_rejects_missing_assets_before_creating_output(tmp_path):
    args, output = _training_args(tmp_path)
    (tmp_path / "negative.npy").unlink()
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2
    assert not output.exists()
