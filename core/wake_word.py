"""
Local wake-word detection for Zorvex ("Zorvex").

Design goals:
  • ZERO cost when the feature is off — openwakeword is imported ONLY inside
    start()/install helpers, never at module load. If the user never enables
    wake word, none of this touches the app.
  • ZERO latency on the audio path — the microphone callback only ever does a
    cheap, non-blocking queue push (feed()); the actual model inference runs in
    this module's own background thread, so the real-time audio thread and the
    Gemini stream are never slowed.
  • Fully local & offline — audio fed here never leaves the machine; there is no
    network call except the one-time model download the user triggers from the UI.

openwakeword ships small ONNX models (a few MB each) and runs comfortably on a
CPU.

Wake phrase: openwakeword has NO pretrained "Zorvex" model. Out of the box
this module therefore falls back to the pretrained "hey_jarvis" model, which
responds to the spoken phrase "Hey Jarvis". To trigger on the user's requested
name, train a custom model and drop it at   models/zorvex.onnx   (or .tflite)
in the project root. The older models/hey_zorvex.* filename remains supported
and expects "Hey Zorvex". Custom files are picked up on the next start.
"""
from __future__ import annotations

import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

# Pretrained openwakeword fallback model (responds to the phrase "Hey Jarvis").
WAKE_MODEL = "hey_jarvis"
# Optional user-trained custom model that responds to "Zorvex".
CUSTOM_MODEL_NAME = "zorvex"
LEGACY_CUSTOM_MODEL_NAME = "hey_zorvex"
CUSTOM_MODEL_DIR = Path(__file__).resolve().parent.parent / "models"


def custom_model_path():
    """Path of a user-supplied Zorvex wake model, or None if absent."""
    for model_name in (CUSTOM_MODEL_NAME, LEGACY_CUSTOM_MODEL_NAME):
        for ext in (".onnx", ".tflite"):
            p = CUSTOM_MODEL_DIR / f"{model_name}{ext}"
            if p.is_file():
                return p
    return None


def active_phrase() -> str:
    """The phrase the user actually has to say with the model that will load."""
    path = custom_model_path()
    if path is None:
        return "Hey Jarvis"
    return "Hey Zorvex" if path.stem == LEGACY_CUSTOM_MODEL_NAME else "Zorvex"
# Score in [0,1]; above this counts as a detection. Tunable per environment.
DEFAULT_THRESHOLD = 0.5
# Mic frames arrive at 16 kHz int16; this is just the detector's input rate.
SAMPLE_RATE = 16000


def is_installed() -> bool:
    """True if the openwakeword package is importable (no model check)."""
    try:
        import importlib.util
        return importlib.util.find_spec("openwakeword") is not None
    except Exception:
        return False


def is_ready() -> bool:
    """True if openwakeword is installed AND its model files are present on disk.

    This is a cheap, DETERMINISTIC file-existence check. It deliberately does NOT
    construct a Model to probe readiness — doing that is slow and, worse, can clash
    with the detector's own Model when it's already running, which intermittently
    returned False and made the UI flicker to 'not downloaded'. Never raises.
    """
    if not is_installed():
        return False
    try:
        import openwakeword
        models_dir = Path(openwakeword.__file__).resolve().parent / "resources" / "models"
        if not models_dir.is_dir():
            return False
        has_wake = (custom_model_path() is not None
                    or any(models_dir.glob(f"{WAKE_MODEL}*.onnx"))
                    or any(models_dir.glob(f"{WAKE_MODEL}*.tflite")))
        has_mel = (any(models_dir.glob("melspectrogram*.onnx"))
                   or any(models_dir.glob("melspectrogram*.tflite")))
        has_emb = (any(models_dir.glob("embedding_model*.onnx"))
                   or any(models_dir.glob("embedding_model*.tflite")))
        return bool(has_wake and has_mel and has_emb)
    except Exception:
        return False


def install_and_download(logger: Callable[[str], None] = print,
                         notify: Callable[[str], None] | None = None) -> tuple[bool, str]:
    """
    One-click setup for the UI button: pip-install openwakeword if missing, then
    download the wake model. Returns (ok, message). Never raises — every failure
    is reported through the returned message and the logger.
    """
    _tell = notify or (lambda _msg: None)
    try:
        if not is_installed():
            logger("Wake word: installing openwakeword (one-time)…")
            _tell("Wake word: installing openwakeword (one-time)…")
            r = subprocess.run(
                [sys.executable, "-m", "pip", "install", "openwakeword"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            if r.returncode != 0:
                tail = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or [""]
                return False, f"pip install failed: {tail[0][:160]}"
        # Download the pretrained melspectrogram/embedding + wake models.
        logger("Wake word: downloading models…")
        _tell("Wake word: downloading models…")
        try:
            import openwakeword.utils as _u
            try:
                _u.download_models([WAKE_MODEL])   # also fetches mel/embedding models
            except TypeError:
                _u.download_models()   # older signature downloads the default set
        except Exception as e:
            return False, f"model download failed: {e}"

        if not is_ready():
            return False, "installed, but the wake model could not be loaded."
        logger("Wake word: ready.")
        return True, "Wake word installed and ready."
    except Exception as e:
        return False, f"setup error: {e}"


class WakeWordDetector:
    """
    Runs the wake model in a dedicated thread. The mic thread calls feed() with
    raw int16 frames; detections invoke on_detect() (called from this thread —
    the callback must marshal to whatever loop/UI it needs).
    """

    def __init__(self, on_detect: Callable[[], None],
                 threshold: float = DEFAULT_THRESHOLD,
                 logger: Callable[[str], None] = print,
                 notify: Callable[[str], None] | None = None):
        self._on_detect = on_detect
        self._threshold = threshold
        self._logger    = logger
        # See PluginRegistry: `logger` is the console and gets everything,
        # `notify` is the activity log and gets only what the user must act on.
        self._notify    = notify or (lambda _msg: None)
        self._queue: queue.Queue = queue.Queue(maxsize=50)
        self._thread: threading.Thread | None = None
        self._running = False
        self._model = None
        self._ready = False
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.RLock()

    def start(self) -> bool:
        """Load the model and spawn the inference thread. Returns True on success.
        Safe to call again — a no-op if already running. Never raises."""
        with self._lifecycle_lock:
            return self._start()

    def _start(self) -> bool:
        if self._running and self._thread is not None and self._thread.is_alive():
            return True
        try:
            from openwakeword.model import Model
            _custom = custom_model_path()
            _target = str(_custom) if _custom else WAKE_MODEL
            _fw = "tflite" if (_custom and _custom.suffix == ".tflite") else "onnx"
            self._model = Model(wakeword_models=[_target], inference_framework=_fw)
        except Exception as e:
            self._logger(f"Wake word: could not load model — {e}")
            self._notify("Wake word unavailable — use the WAKE NOW button.")
            self._model = None
            return False
        # Each worker owns its queue, model and stop event. A previous inference
        # can finish after stop()/start(); it must not consume the new worker's
        # sentinel or predict with the replacement model.
        self._queue = queue.Queue(maxsize=50)
        self._stop_event = threading.Event()
        self._running = True
        self._ready = True
        self._thread = threading.Thread(
            target=self._loop, args=(self._stop_event, self._queue, self._model),
            daemon=True, name="WakeWordThread")
        self._thread.start()
        self._logger(f"Wake word: listening for '{active_phrase()}'.")
        return True

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._running = False
            self._stop_event.set()
            # Unblock the old worker without waiting on inference from the UI.
            self._drain(self._queue)
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
            self._model = None
            self._ready = False

    @property
    def ready(self) -> bool:
        return self._ready

    def feed(self, frame_int16) -> None:
        """Called from the mic callback (real-time thread). Must stay cheap and
        never block — the frame is copied and dropped if the queue is backed up."""
        if not self._running:
            return
        try:
            if isinstance(frame_int16, (bytes, bytearray, memoryview)):
                # The live capture path supplies little-endian PCM16 bytes.
                # Copy before queueing so mutable capture buffers are safe too.
                import numpy as np
                view = memoryview(frame_int16)
                data = np.frombuffer(view, dtype="<i2", count=view.nbytes // 2).copy()
            else:
                # Also accept the original NumPy array contract (2-D mono).
                data = frame_int16[:, 0].copy() if getattr(frame_int16, "ndim", 1) > 1 else frame_int16.copy()
            self._queue.put_nowait(data)
        except queue.Full:
            pass
        except Exception:
            pass

    def _loop(self, stop_event=None, input_queue=None, model=None) -> None:
        import numpy as np
        stop_event = stop_event if stop_event is not None else self._stop_event
        input_queue = input_queue if input_queue is not None else self._queue
        model = model if model is not None else self._model
        last_detection = float("-inf")
        while not stop_event.is_set():
            try:
                frame = input_queue.get(timeout=0.25)
                if frame is None or stop_event.is_set():
                    break
                scores = model.predict(np.asarray(frame, dtype=np.int16))
                if stop_event.is_set():
                    break
                score = 0.0
                if isinstance(scores, dict):
                    # match our model regardless of exact key suffix
                    for k, v in scores.items():
                        if ("zorvex" in k.lower()) or ("jarvis" in k.lower()):
                            score = max(score, float(v))
                    if score == 0.0 and scores:
                        score = max(float(v) for v in scores.values())
                if score >= self._threshold:
                    now = time.monotonic()
                    if now - last_detection < 1.5:
                        continue
                    last_detection = now
                    # drain any backlog so we don't double-fire on the same utterance
                    self._drain(input_queue)
                    try:
                        self._on_detect()
                    except Exception as e:
                        self._logger(f"Wake word: on_detect error — {e}")
            except queue.Empty:
                continue
            except Exception as e:
                self._logger(f"Wake word: inference error — {e}")

    def _drain(self, input_queue=None) -> None:
        input_queue = input_queue if input_queue is not None else self._queue
        try:
            while True:
                input_queue.get_nowait()
        except queue.Empty:
            pass
