"""Run the real native frontend briefly, without microphone or network startup.
Run: .venv/bin/python scripts/verify_native_runtime.py
Requires an authorized macOS desktop session. Does not grant OS permissions.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PyQt6.QtCore import QTimer
from ui import ZorvexUI
from core.platform_support import detect
ui = ZorvexUI()
assert ui._app.platformName() == 'cocoa', 'This check requires the native Cocoa backend'
assert ui._win.isVisible()
assert ui._win._live_screen_button.text() == 'Share live screen'
assert not ui._win._live_screen_button.isEnabled(), 'Screen sharing must wait for an authenticated connection'
assert not ui._win._live_screen_enabled
print('Native live-screen controls present; sharing off and unavailable before connection', flush=True)
print('Native window visible; permissions:', detect(), flush=True)
QTimer.singleShot(3000, ui._app.quit)
ui.root.mainloop()
print('Native event loop exited normally', flush=True)
