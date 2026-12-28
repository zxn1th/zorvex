"""Visible, user-operated local monitoring. Never starts recording on import."""
from pathlib import Path
import io
import shutil
import threading
import time
import uuid
import wave
from memory.history import record_safely
from memory.vault import cipher

ROOT = Path(__file__).resolve().parent.parent / 'memory' / 'recordings'


class Recorder:
    def __init__(self):
        self.stop_event = threading.Event()
        self.thread = None
        self.status = 'Stopped'

    def start(self, camera=False, microphone=False, activity=False, continuous=False):
        if self.thread and self.thread.is_alive():
            raise RuntimeError('Stop the current session first')
        if not any((camera, microphone, activity)):
            raise ValueError('Select at least one source')
        self.stop_event.clear()
        self.status = 'Starting'
        self.thread = threading.Thread(target=self._run, args=(camera, microphone, activity, continuous), daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.status = 'Stopping'

    def _run(self, camera, microphone, activity, continuous=False):
        cap = stream = audio = None
        audio_buffer = None
        audio_started = None
        vault = None
        try:
            folder = ROOT / uuid.uuid4().hex
            folder.mkdir(parents=True, mode=0o700)
            vault = cipher(ROOT.parent)
            if camera:
                import cv2
                cap = cv2.VideoCapture(0)
                if not cap.isOpened():
                    raise RuntimeError('Camera unavailable; check camera permission and close other camera tools')
            if microphone:
                import sounddevice as sd
                audio_buffer = io.BytesIO()
                audio_started = time.time_ns()
                audio = wave.open(audio_buffer, 'wb')
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(16000)
                stream = sd.RawInputStream(samplerate=16000, channels=1, dtype='int16', blocksize=1600)
                stream.start()
            sources = ', '.join(k for k, on in [('camera snapshots', camera), ('microphone audio', microphone), ('system activity', activity)] if on)
            self.status = f'RECORDING: {sources} — {folder}'
            record_safely('monitor_start', {'sources': sources, 'folder': str(folder)})
            last_sample = 0
            started = time.monotonic()
            segment_started = started
            while not self.stop_event.is_set():
                # Bounded sessions prevent an unnoticed recording from filling the disk.
                if not continuous and time.monotonic() - started >= 3600:
                    break
                if shutil.disk_usage(folder).free < 1024 ** 3:
                    raise RuntimeError('Recording stopped: less than 1 GiB free disk space')
                if audio and time.monotonic() - segment_started >= 300:
                    audio.close()
                    (folder / f'microphone-{audio_started}.wav.enc').write_bytes(vault.encrypt(audio_buffer.getvalue()))
                    audio_buffer = io.BytesIO()
                    audio_started = time.time_ns()
                    audio = wave.open(audio_buffer, 'wb')
                    audio.setnchannels(1)
                    audio.setsampwidth(2)
                    audio.setframerate(16000)
                    segment_started = time.monotonic()
                if stream:
                    data, overflow = stream.read(1600)
                    if overflow:
                        record_safely('monitor_warning', 'Microphone overflow: audio samples were lost')
                    audio.writeframes(bytes(data))
                else:
                    self.stop_event.wait(.1)
                if time.monotonic() - last_sample >= 30:
                    last_sample = time.monotonic()
                    if cap:
                        ok, frame = cap.read()
                        if not ok:
                            raise RuntimeError('Camera capture failed')
                        encoded, jpeg = cv2.imencode('.jpg', frame)
                        if not encoded:
                            raise RuntimeError('Camera encoding failed')
                        (folder / f'{time.time_ns()}.jpg.enc').write_bytes(vault.encrypt(jpeg.tobytes()))
                    if activity:
                        import psutil
                        record_safely('system_activity', {'cpu_percent': psutil.cpu_percent(), 'memory_percent': psutil.virtual_memory().percent, 'source': 'system_metrics', 'note': 'Not evidence of meals, sleep or user attention'})
            self.status = 'Stopped — recordings retained locally'
        except Exception as exc:
            self.status = f'Failed: {exc}'
            record_safely('monitor_error', str(exc))
        finally:
            for resource, method in [(stream, 'close'), (audio, 'close'), (cap, 'release')]:
                if resource:
                    try:
                        getattr(resource, method)()
                    except Exception:
                        pass
            if audio_buffer is not None and vault is not None:
                try:
                    (folder / f'microphone-{audio_started}.wav.enc').write_bytes(vault.encrypt(audio_buffer.getvalue()))
                except Exception as exc:
                    self.status = f'Failed saving final audio: {exc}'
            record_safely('monitor_stop', self.status)


def show_monitoring(parent):
    from PyQt6.QtWidgets import QDialog, QVBoxLayout, QLabel, QCheckBox, QPushButton
    from PyQt6.QtCore import QTimer
    existing = getattr(parent, '_monitor_dialog', None)
    if existing:
        existing.show()
        existing.raise_()
        return
    dialog = QDialog(parent)
    parent._monitor_dialog = dialog
    dialog.setWindowTitle('Zorvex — Local monitoring')
    layout = QVBoxLayout(dialog)
    screen = QPushButton('Continuous screen history — separate background service')
    layout.addWidget(screen)
    def screen_controls():
        from core.screen_recording_ui import show_screen_recording
        dialog._screen_controls = show_screen_recording(dialog)
    screen.clicked.connect(screen_controls)
    layout.addWidget(QLabel('Local recording. Default session: 1 hour; continuous mode runs while the app is open. Closing this window stops recording.\nNew recordings are encrypted with a local key; preserve memory/.vault.key. Camera takes one snapshot every 30 seconds.\nSystem metrics do not establish sleep, meals or attention.'))
    choices = [QCheckBox(label) for label in ('Camera snapshots', 'Microphone recording', 'System activity metrics')]
    for box in choices:
        layout.addWidget(box)
    continuous = QCheckBox('Continuous recording until stopped (stops if disk space is low)')
    layout.addWidget(continuous)
    status = QLabel('Stopped')
    status.setWordWrap(True)
    layout.addWidget(status)
    recorder = Recorder()
    dialog.recorder = recorder
    start = QPushButton('Start selected recording')
    stop = QPushButton('STOP RECORDING')
    layout.addWidget(start)
    layout.addWidget(stop)
    def begin():
        try:
            recorder.start(*(box.isChecked() for box in choices), continuous=continuous.isChecked())
        except Exception as exc:
            status.setText(str(exc))
    start.clicked.connect(begin)
    stop.clicked.connect(recorder.stop)
    dialog.finished.connect(lambda _: recorder.stop())
    timer = QTimer(dialog)
    def refresh():
        status.setText(recorder.status)
        active = bool(recorder.thread and recorder.thread.is_alive())
        start.setEnabled(not active)
        continuous.setEnabled(not active)
        for box in choices:
            box.setEnabled(not active)
    timer.timeout.connect(refresh)
    timer.start(250)
    dialog.resize(620, 300)
    dialog.show()
