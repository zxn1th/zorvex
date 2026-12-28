from types import SimpleNamespace

import pytest

from core import neural_vad


_FRAME = b"\x34\x12" * 480


class _FakeVAD:
    def __init__(self, scores):
        self.scores = iter(scores)
        self.frames = []
        self.resets = 0

    def predict(self, samples, *, frame_size):
        assert samples.size == frame_size == 480
        self.frames.append(samples.tobytes())
        score = next(self.scores)
        if isinstance(score, Exception):
            raise score
        return score

    def reset_states(self):
        self.resets += 1


@pytest.fixture
def fake_install(monkeypatch, tmp_path):
    package = tmp_path / "openwakeword"
    asset = package / "resources" / "models" / "silero_vad.onnx"
    monkeypatch.setattr(
        neural_vad,
        "find_spec",
        lambda name: SimpleNamespace(origin=str(package / "__init__.py")),
    )
    return asset


def test_loads_existing_model_on_one_thread(monkeypatch, fake_install):
    fake_install.parent.mkdir(parents=True)
    fake_install.touch()
    model = _FakeVAD([0.6])
    calls = []

    def load(**kwargs):
        calls.append(kwargs)
        return model

    monkeypatch.setattr(neural_vad, "_vad_module", SimpleNamespace(VAD=load))
    detector = neural_vad.try_load()
    assert calls == [{"model_path": str(fake_install), "n_threads": 1}]
    assert detector.is_speech(_FRAME) is True


@pytest.mark.parametrize("missing", ["openwakeword", "onnxruntime"])
def test_missing_dependencies_use_energy(monkeypatch, fake_install, missing):
    monkeypatch.setattr(
        neural_vad,
        "find_spec",
        lambda name: None if name == missing else SimpleNamespace(origin="openwakeword/__init__.py"),
    )
    monkeypatch.setattr(neural_vad, "_vad_module", None)
    assert neural_vad.try_load() is None


def test_missing_model_never_imports_optional_module(monkeypatch, fake_install):
    class UnexpectedImport:
        @property
        def VAD(self):
            pytest.fail("The VAD module must not load without the local asset")

    monkeypatch.setattr(neural_vad, "_vad_module", UnexpectedImport())
    assert neural_vad.try_load() is None


def test_broken_model_load_uses_energy(monkeypatch, fake_install):
    fake_install.parent.mkdir(parents=True)
    fake_install.touch()

    def load(**_kwargs):
        raise RuntimeError("incompatible model")

    monkeypatch.setattr(neural_vad, "_vad_module", SimpleNamespace(VAD=load))
    assert neural_vad.try_load() is None


def test_buffers_fragments_and_infers_all_complete_frames():
    model = _FakeVAD([0.2, 0.7, 0.1, 0.2])
    detector = neural_vad.NeuralVAD(model)
    assert detector.is_speech(b"") is None
    assert detector.is_speech(_FRAME[:641]) is None
    assert detector.is_speech(_FRAME[641:]) is False
    assert detector.is_speech(_FRAME * 2 + _FRAME[:456]) is True
    assert detector.is_speech(_FRAME[456:]) is False
    assert model.frames == [_FRAME] * 4


def test_reset_and_oversized_input_discard_pending_frames():
    model = _FakeVAD([0.6])
    detector = neural_vad.NeuralVAD(model)
    assert detector.is_speech(_FRAME[:900]) is None
    detector.reset()
    assert detector.is_speech(_FRAME[:2]) is None
    assert detector.is_speech(_FRAME * 5 + b"\x34") is None
    assert model.frames == []
    assert model.resets == 2
    assert detector.is_speech(_FRAME[1:]) is True
    assert model.frames == [_FRAME]


@pytest.mark.parametrize("bad_score", [RuntimeError("inference failure"), float("nan"), 1.1])
def test_bad_inference_uses_energy_without_repeated_failures(bad_score):
    model = _FakeVAD([bad_score, 0.6])
    detector = neural_vad.NeuralVAD(model)
    assert detector.is_speech(_FRAME + _FRAME[:640]) is None
    detector.reset()
    assert detector.is_speech(_FRAME) is None
    assert model.frames == [_FRAME]
