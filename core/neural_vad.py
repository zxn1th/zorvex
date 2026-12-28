"""Optional local Silero inference using the model from openWakeWord setup."""
from __future__ import annotations

from importlib.util import find_spec
from math import isfinite
from pathlib import Path

from core.lazyimport import LazyModule


_vad_module = LazyModule("openwakeword.vad")
_numpy = LazyModule("numpy")
_FRAME_SAMPLES = 480  # 30 ms at 16 kHz, as used by openWakeWord's VAD.predict.
_FRAME_BYTES = _FRAME_SAMPLES * 2
_MAX_FRAMES_PER_CALL = 4
_SPEECH_THRESHOLD = 0.5


class NeuralVAD:
    """Classify complete PCM16 frames and defer to energy when unavailable."""

    def __init__(self, model):
        self._model = model
        self._pending = b""

    def reset(self) -> None:
        """Discard buffered samples and recurrent state at a turn boundary."""
        self._pending = b""
        if self._model is not None:
            try:
                self._model.reset_states()
            except Exception:
                self._model = None

    def is_speech(self, pcm: bytes) -> bool | None:
        """Return the speech decision for new windows, or None for energy fallback."""
        if self._model is None or not pcm:
            return None
        total_bytes = len(self._pending) + len(pcm)
        frames, remaining = divmod(total_bytes, _FRAME_BYTES)
        if frames > _MAX_FRAMES_PER_CALL:
            # An oversized input falls back to energy without queuing stale work.
            self.reset()
            if self._model is not None and total_bytes % 2:
                self._pending = pcm[-1:]
            return None

        data = self._pending + pcm
        end = total_bytes - remaining
        self._pending = data[end:]
        if not frames:
            return None

        speech = False
        try:
            for offset in range(0, end, _FRAME_BYTES):
                samples = _numpy.frombuffer(data, dtype="<i2", count=_FRAME_SAMPLES,
                                            offset=offset)
                score = float(self._model.predict(samples, frame_size=_FRAME_SAMPLES))
                if not isfinite(score) or not 0 <= score <= 1:
                    raise ValueError("Invalid neural VAD score")
                speech |= score >= _SPEECH_THRESHOLD
        except Exception:
            # A broken optional model must not fail or retry on every mic frame.
            self._pending = b""
            self._model = None
            return None
        return speech


def try_load() -> NeuralVAD | None:
    """Load the existing model on demand. Missing or broken installs use energy."""
    try:
        package = find_spec("openwakeword")
        if package is None or package.origin is None or find_spec("onnxruntime") is None:
            return None
        model_path = Path(package.origin).parent / "resources" / "models" / "silero_vad.onnx"
        if not model_path.is_file():
            return None
        return NeuralVAD(_vad_module.VAD(model_path=str(model_path), n_threads=1))
    except Exception:
        return None
