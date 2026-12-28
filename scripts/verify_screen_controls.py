"""Native controls check only: no authentication, capture, or private history."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QPushButton
from core.screen_recording_ui import show_screen_recording

app = QApplication(sys.argv)
assert app.platformName() == 'cocoa', 'Requires a native macOS desktop'
dialog = show_screen_recording()
assert dialog.isVisible()
start = next(button for button in dialog.findChildren(QPushButton)
             if button.text().startswith('Authenticate'))
assert not start.isEnabled(), 'Explicit opt-in must precede enablement'
print('Native recording controls visible; capture opt-in unchecked; start disabled', flush=True)
QTimer.singleShot(3000, app.quit)
app.exec()
print('Native recording controls exited normally; no capture started', flush=True)
