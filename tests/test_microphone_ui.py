"""Exercise microphone controls on Qt's event loop without capture or settings."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def _run_qt(script):
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_microphone_status_signals_and_mute_keep_capture_state_truthful():
    _run_qt(r'''
import threading
from types import SimpleNamespace
from PyQt6.QtWidgets import QApplication, QMainWindow, QPushButton, QLabel
from PyQt6.QtTest import QTest
import ui

app = QApplication([])
# Use the actual MainWindow slots/signals and Qt button, while avoiding the
# unrelated full workspace constructor, storage, media players and providers.
class MicrophoneControls(ui.MainWindow):
    def __init__(self):
        QMainWindow.__init__(self)
        self._state_lock = threading.Lock()
        self._requested_state = None
        self._muted = False
        self._capture_muted = False
        self._video_auto_muted = False
        self._microphone_status = "waiting"
        self._mute_btn = QPushButton(self)
        self.hud = ui.HudCanvas(self)
        self.hud.state = "SLEEPING"
        self._conversation_state = QLabel(self)
        self.logs = []
        self._log = SimpleNamespace(append_log=self.logs.append)
        self._microphone_sig.connect(self._apply_microphone_status)
        self._mute_sig.connect(self._apply_mute)
        self._state_sig.connect(self._apply_state)
        self._style_mute_btn()

window = MicrophoneControls()
facade = ui.ZorvexUI.__new__(ui.ZorvexUI)
facade._win = window
assert window._mute_btn.text() == "[ MIC ]  WAITING"
window._request_state("LISTENING")
assert window.hud.state != "LISTENING"
assert "Text available" in window._conversation_state.text()

def status(value):
    worker = threading.Thread(target=facade.set_microphone_status, args=(value,))
    worker.start(); worker.join(timeout=1)
    assert not worker.is_alive()
    QTest.qWait(20)
    assert window._microphone_status == value

for value in ("permission", "blocked", "connecting", "active", "retrying"):
    status(value)
    assert window._mute_btn.text() == "[ MIC ]  " + value.upper()
    assert not window._muted
    if value == "active":
        assert window.hud.state == "LISTENING"
    else:
        assert window.hud.state != "LISTENING"
        assert "Text available" in window._conversation_state.text()

for state in ("THINKING", "SPEAKING", "SLEEPING"):
    window._request_state(state)
    status("blocked")
    assert window.hud.state == state
    assert window.hud.speaking == (state == "SPEAKING")
window._request_state("PROCESSING")
window._toggle_mute()
assert window.hud.muted and window.hud.state == "PROCESSING"
window._toggle_mute()
assert not window.hud.muted and window.hud.state == "PROCESSING"
window._request_state("LISTENING")

status("blocked")
window._toggle_mute()
assert window._mute_btn.text() == "[ MIC ]  MUTED"
assert window.hud.muted and window.hud.state == "MUTED"
window._toggle_mute()
assert window._mute_btn.text() == "[ MIC ]  BLOCKED"
assert not window.hud.muted and window.hud.state != "LISTENING"
assert "Waiting for microphone" in window.logs[-1]
assert "System Settings" in window._mute_btn.toolTip()

window._toggle_mute()
status("active")
assert window._mute_btn.text() == "[ MIC ]  MUTED"
window._toggle_mute()
assert window._mute_btn.text() == "[ MIC ]  ACTIVE"
assert window.hud.state == "LISTENING"

# Capture gates change immediately on a worker; widgets follow on Qt's thread.
# Queued older mute/unmute requests must not undo the latest privacy choice.
def mute_requests():
    facade.muted = True
    assert facade.muted
    facade.muted = False
    assert not facade.muted
    facade.muted = True
    assert facade.muted

prior_logs = len(window.logs)
worker = threading.Thread(target=mute_requests)
worker.start(); worker.join(timeout=1)
assert facade.muted and not window._muted
QTest.qWait(20)
assert facade.muted and window._muted and window.hud.muted
assert window._mute_btn.text() == "[ MIC ]  MUTED"
assert len(window.logs) == prior_logs + 1
assert "muted." in window.logs[-1]
''')


def test_audio_device_tests_serialize_results_and_survive_panel_deletion():
    _run_qt(r'''
import threading
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication, QLabel
from PyQt6.QtTest import QTest
from core import audio_devices
from memory import config_manager
import ui

app = QApplication([])
audio_devices.list_devices = lambda kind: ["Test " + kind]
audio_devices.get_output_volume = lambda *args: None
config_manager.get_input_device = lambda: ""
config_manager.get_output_device = lambda: ""

started = threading.Event()
release = threading.Event()
calls = []
background_errors = []
threading.excepthook = lambda args: background_errors.append(args.exc_value)

def measure_input(name, on_level):
    calls.append("input")
    started.set()
    assert release.wait(timeout=3)
    on_level(0.75)
    return {"peak": 2500, "verdict": "Microphone works", "ok": True}

def play_tone(name):
    calls.append("output")
    return {"verdict": "Tone played", "ok": True}

audio_devices.measure_input = measure_input
audio_devices.play_tone = play_tone
panel = ui.AudioDeviceOverlay()
input_button, output_button = panel._test_buttons
input_button.click()
assert started.wait(timeout=1)
active = panel._active
assert active[0] is input_button
assert all(not button.isEnabled() for button in panel._test_buttons)
# Even a direct reentry cannot overwrite the input's result destination.
unused_label = QLabel(panel)
panel._run_test("output", panel._out_box, output_button, unused_label)
assert panel._active is active and calls == ["input"]
release.set()
for _ in range(100):
    QTest.qWait(10)
    if panel._active is None:
        break
assert panel._active is None
assert all(button.isEnabled() for button in panel._test_buttons)
assert "Microphone works" in active[1].text()
assert unused_label.text() == ""
assert active[2].value() == 0 and active[2].isHidden()

output_button.click()
output_active = panel._active
for _ in range(100):
    QTest.qWait(10)
    if panel._active is None:
        break
assert panel._active is None and calls == ["input", "output"]
assert output_active[1].text() == "Tone played"

# A closed/deleted overlay must not turn a late worker level or result into
# an unhandled PyQt exception, which aborts the entire desktop application.
started.clear(); release.clear()
other = ui.AudioDeviceOverlay()
other._test_buttons[0].click()
assert started.wait(timeout=1)
workers = [thread for thread in threading.enumerate()
           if thread.name == "audio-test-input"]
assert workers
sip.delete(other)
release.set()
for worker in workers:
    worker.join(timeout=2)
    assert not worker.is_alive()
QTest.qWait(20)
assert not background_errors, background_errors
''')


def test_window_talk_key_tracks_real_release_and_focus_and_opens_keyboard_help():
    _run_qt(r'''
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel
from core.hotkey import chord_label, shortcut_groups
from memory import config_manager
import ui

app = QApplication([])
config_manager.load_api_keys = lambda: {"providers": {"mode": "pipeline", "pipeline": {"llm": "offline"}}}
ui.MainWindow._warm_wake_state = lambda self: None
ui.MainWindow._check_autostart = lambda self: False
win = ui.MainWindow()
win.show()
app.processEvents()
facade = ui.ZorvexUI.__new__(ui.ZorvexUI)
facade._win = win
got = []
def on_hold(held):
    got.append(held)
    facade.set_talk_key_held(held)
win.ptt_hold = on_hold
facade.set_microphone_status("active")
win._request_state("LISTENING")
facade.set_push_to_talk_scope("window")
facade.set_push_to_talk_scope("window")
assert win._mute_btn.text() == "[ MIC ]  PUSH-TO-TALK"
assert win.hud.state == "Hold " + chord_label()
assert chord_label() in win.hud.accessibleDescription()
mod = win._window_talk.chord.keyboardModifiers()
def send(kind, key, repeat=False):
    QApplication.sendEvent(win.hud, QKeyEvent(kind, key, mod, "", repeat))
win.hud.setFocus()
was_muted = win._muted
send(QEvent.Type.KeyPress, Qt.Key.Key_Space)
assert win._mute_btn.text() == "[ MIC ]  LISTENING" and win.hud.state == "LISTENING"
QTest.qWait(460)
send(QEvent.Type.KeyRelease, Qt.Key.Key_Space, True)
send(QEvent.Type.KeyPress, Qt.Key.Key_Space, True)
assert got == [True] and was_muted == win._muted
send(QEvent.Type.KeyRelease, win._window_talk.control_key)
assert got == [True, False]
assert win.hud.state == "Hold " + chord_label()
facade.set_microphone_status("blocked")
assert win._mute_btn.text() == "[ MIC ]  BLOCKED" and win.hud.state == "MIC BLOCKED"
facade.set_microphone_status("active")
send(QEvent.Type.KeyPress, Qt.Key.Key_Space)
QApplication.sendEvent(win, QEvent(QEvent.Type.WindowDeactivate))
assert got == [True, False, True, False]
facade.set_push_to_talk_scope("off")
assert win.hud.state == "LISTENING" and win._mute_btn.text() == "[ MIC ]  ACTIVE"
send(QEvent.Type.KeyPress, Qt.Key.Key_Space)
assert len(got) == 4 and was_muted == win._muted
win.activateWindow()
QTest.keyClick(win.hud, Qt.Key.Key_F6)
assert win._chrome_visible and win._input.hasFocus()
QTest.keyClick(win._input, Qt.Key.Key_F1)
assert win._keyboard_guide.isVisible()
labels = {label.text() for label in win._keyboard_guide.findChildren(QLabel)}
assert set(shortcut_groups()["Zorvex"].values()) <= labels
QTest.keyClick(win._keyboard_guide, Qt.Key.Key_Escape)
assert not win._keyboard_guide.isVisible()
win.close()
''')
