"""Multilingual on-device speech recognition using whisper.cpp."""
import asyncio
import os
import sys
import threading
from contextvars import ContextVar

from . import audio
from .base import Field


_speculative = ContextVar("whisper_cpp_speculative", default=False)


class _Preview(str):
    """An exact-audio preview can carry its language without publishing it."""

    def __new__(cls, text, language):
        result = super().__new__(cls, text)
        result.language = language
        return result


def _language_code(language):
    value = str(language or "").strip().lower().replace("_", "-")
    if value == "auto":
        return ""
    return {"hindi": "hi", "english": "en"}.get(value, value.split("-", 1)[0])


def _decoded_language(model):
    context = getattr(model, "_ctx", None)
    if context is None:
        return ""
    try:
        # pywhispercpp's native result exposes the language from this decode.
        # Running Model.auto_detect_language here would repeat encoder work.
        from pywhispercpp.model import pw
        identifier = pw.whisper_full_lang_id(context)
        return (pw.whisper_lang_str(identifier) or "") if identifier >= 0 else ""
    except (ImportError, AttributeError, RuntimeError, TypeError, ValueError):
        return ""


def _model_class():
    try:
        from pywhispercpp.model import Model
    except ImportError as exc:
        if sys.platform != "darwin" or "@rpath/lib" not in str(exc):
            raise
        # Some macOS wheels retain their temporary build directory as rpath.
        # Load only the dependent libraries installed by this distribution.
        import ctypes
        from importlib.metadata import distribution
        package = distribution("pywhispercpp")
        files = set(map(str, package.files or ()))
        for lib in ("libggml-base", "libggml-blas", "libggml-metal", "libggml-cpu", "libggml", "libwhisper"):
            name = lib + ".dylib"
            if name in files:
                ctypes.CDLL(str(package.locate_file(name)))
        from pywhispercpp.model import Model
    return Model


class WhisperCppSTT:
    def __init__(self, cfg):
        self.model_name = str(cfg.get("model") or "tiny")
        if self.model_name not in {"tiny", "base", "small"}:
            raise ValueError("Choose the tiny, base, or small Whisper speech model.")
        self.language = _language_code(cfg.get("language"))
        self.detected_language = ""
        self.partial_enabled = str(cfg.get("rolling_recognition", "")).strip().lower() in {
            "1", "true", "yes", "on"}
        self.model = None
        self._decoded = False
        self._lock = threading.Lock()

    def _load(self):
        if self.model is None:
            from huggingface_hub import hf_hub_download
            Model = _model_class()
            model = hf_hub_download("ggerganov/whisper.cpp", f"ggml-{self.model_name}.bin",
                                    revision="5359861c739e955e79d9a303bcbc70fb988958b1")
            self.model = Model(model, language="", no_context=True, print_progress=False,
                               print_timestamps=False, suppress_non_speech_tokens=True,
                               n_threads=max(1, min(4, (os.cpu_count() or 2) // 2)))

    def _decode(self, samples, language):
        # Whisper's encoder uses 50 frames/s. Leave margin around a short turn
        # instead of encoding 30 seconds of padding.
        frames = (len(samples) + 319) // 320
        context = min(1500, max(256, frames + 128))
        segments = self.model.transcribe(samples, language=language, audio_ctx=context)
        self._decoded = True
        return " ".join(segment.text.strip() for segment in segments if segment.text.strip())

    def _transcribe(self, samples, language):
        with self._lock:
            self._load()
            text = self._decode(samples, language)
            return text, (language or _decoded_language(self.model)) if text else ""

    async def transcribe(self, pcm, sample_rate=audio.MIC_RATE, language="", log=None):
        if audio.duration_s(pcm, sample_rate) < 0.25:
            return ""
        samples = audio.to_float32(audio.resample(pcm, sample_rate, 16000))
        if not samples.size or abs(samples).max() < 0.003:
            return ""
        requested = _language_code(language) if language else self.language
        text, detected = await asyncio.to_thread(self._transcribe, samples, requested)
        if detected and (requested or not self.detected_language or len(text) >= 12):
            if _speculative.get():
                return _Preview(text, detected)
            self.detected_language = detected
        return text

    async def transcribe_rolling(self, pcm, sample_rate=audio.MIC_RATE):
        """Use the batch decoder speculatively, without loading a cold model."""
        if self.model is None:
            return None
        token = _speculative.set(True)
        try:
            work = asyncio.create_task(self.transcribe(pcm, sample_rate))
        finally:
            _speculative.reset(token)
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            # Cancelling to_thread alone leaves native work using the model.
            await asyncio.gather(work, return_exceptions=True)
            raise

    async def warmup(self, log=None):
        def prepare():
            with self._lock:
                self._load()
                if not self._decoded:
                    # Prime native inference once per loaded model without
                    # accepting any text or language from synthetic silence.
                    silence = audio.to_float32(bytes(audio.MIC_RATE * audio.SAMPLE_WIDTH))
                    self._decode(silence, self.language)
        await asyncio.to_thread(prepare)

    def probe(self):
        with self._lock:
            self._load()
        return True, f"Whisper {self.model_name} loaded on this computer."


PROVIDER = {
    "id": "whisper_cpp", "kind": "stt", "label": "Whisper.cpp on this computer",
    "hint": "Free local speech recognition. Model weights download on first use.",
    "requires": ("pywhispercpp", "huggingface_hub"), "install": "pywhispercpp>=1.5.1,<2",
    "needs": (Field("model", "Speech model", kind="choice", choices=("tiny", "base", "small"),
                    default="tiny", required=False),
              Field("language", "Transcription language", kind="choice", choices=("auto", "hi", "en"),
                    default="auto", required=False, advanced=True,
                    hint="Auto for mixed languages. Use hi for Hindi or en for English."),
              Field("rolling_recognition", "Recognize during pauses", kind="bool",
                    default="0", required=False, advanced=True,
                    hint="Try local recognition during a pause. Changed audio uses batch recognition.")),
    "caps": {"partial": True},
    "factory": WhisperCppSTT,
}


def available():
    from importlib.util import find_spec
    return find_spec("pywhispercpp") is not None and find_spec("huggingface_hub") is not None
