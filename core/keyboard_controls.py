"""Keyboard help and window-scoped hold-to-talk for the native application."""

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import QApplication, QDialog, QGridLayout, QLabel, QVBoxLayout, QWidget

from core.hotkey import qt_sequence, shortcut_groups
from core.voice_rail import rail_button, rail_font


class WindowTalkKey(QObject):
    def __init__(self, window, on_hold):
        super().__init__(window)
        self.window = window
        self.on_hold = on_hold
        self.chord = QKeySequence(qt_sequence())[0]
        self.control_key = (Qt.Key.Key_Meta if self.chord.keyboardModifiers() == Qt.KeyboardModifier.MetaModifier
                            else Qt.Key.Key_Control)
        self.held = False

    def set_enabled(self, enabled):
        app = QApplication.instance()
        if enabled:
            app.installEventFilter(self)
        else:
            app.removeEventFilter(self)
            self._set_held(False)

    def _set_held(self, held):
        if held != self.held:
            self.held = held
            self.on_hold(held)

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self.window and kind in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide):
            self._set_held(False)
        if kind not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        if not isinstance(watched, QWidget) or watched.window() is not self.window:
            return False
        if kind == QEvent.Type.KeyRelease:
            if self.held and event.key() in (self.chord.key(), self.control_key):
                if not event.isAutoRepeat():
                    self._set_held(False)
                return event.key() == self.chord.key()
        elif event.keyCombination() == self.chord:
            event.accept()
            if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
                self._set_held(True)
            return True
        return False


class KeyboardGuide(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Keyboard shortcuts")
        self.setMinimumWidth(420)
        self.setStyleSheet("""
            QDialog { background: #151515; }
            QLabel { color: #e9e9e9; }
            QLabel[keycap="true"] { background: #242424; border: 1px solid #444;
                border-bottom: 2px solid #555; border-radius: 5px; padding: 2px 7px; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(10)
        for section, shortcuts in shortcut_groups().items():
            title = QLabel(section)
            title.setFont(rail_font(12))
            layout.addWidget(title)
            grid = QGridLayout()
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(5)
            for row, (keys, action) in enumerate(shortcuts.items()):
                keycap = QLabel(keys)
                keycap.setProperty("keycap", True)
                keycap.setFont(rail_font(9))
                keycap.setAlignment(Qt.AlignmentFlag.AlignCenter)
                description = QLabel(action)
                description.setFont(rail_font(10))
                description.setWordWrap(True)
                grid.addWidget(keycap, row, 0)
                grid.addWidget(description, row, 1)
            grid.setColumnStretch(1, 1)
            layout.addLayout(grid)
        done = rail_button("Done", 30)
        done.setDefault(True)
        done.clicked.connect(self.accept)
        layout.addWidget(done, alignment=Qt.AlignmentFlag.AlignRight)
