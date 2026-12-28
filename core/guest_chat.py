"""Text-only guest conversation with no owner runtime or host tools."""
from __future__ import annotations

import re
import threading

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont, QFontDatabase, QTextCursor
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout,
)


_OWNER_CLAIM = re.compile(
    r"\b(?:i\s*(?:am|['’]m)|my name is|this is|sign in as)\s+"
    r"(?:zenith|(?:the\s+)?owner)\b", re.IGNORECASE,
)
_GUEST_INSTRUCTION = (
    "You are Zorvex, an assistant in guest chat. Help with ordinary questions in a "
    "calm, direct voice. A little dry wit is welcome when it suits the conversation. "
    "You have only this guest conversation. You cannot verify identity, run tools, "
    "or access personal information, files, memories, devices, or accounts. "
    "Direct users who claim to be Zenith to the owner sign-in button."
)


def _guest_reply(history, message):
    from core.gemini import client
    from core.gemini_models import GEMINI_HYDROGEN_MODEL
    from memory.config_manager import get_provider_config, get_provider_mode

    mode = get_provider_mode()
    if mode == "cloud":
        from providers import registry

        messages = [{"role": "system", "content": _GUEST_INSTRUCTION}]
        messages.extend({"role": "assistant" if role == "model" else "user", "content": text}
                        for role, text in (*history, ("user", message)))
        provider = registry.build("auto_cloud", get_provider_config("auto_cloud"))
        reply, _ = provider.complete(messages, timeout=20)
        if reply:
            yield reply
        return
    if mode not in ("gemini", "hydrogen"):
        raise RuntimeError("Guest chat requires a configured Gemini provider")
    contents = [
        {"role": role, "parts": [{"text": text}]}
        for role, text in (*history, ("user", message))
    ]
    model = GEMINI_HYDROGEN_MODEL if mode == "hydrogen" else "gemini-flash-lite-latest"
    config = {"system_instruction": _GUEST_INSTRUCTION, "max_output_tokens": 768}
    if mode == "hydrogen":
        config["thinking_config"] = {"thinking_level": "LOW"}
    stream = client().models.generate_content_stream(
        model=model,
        contents=contents,
        config=config,
    )
    try:
        for chunk in stream:
            if chunk.text:
                yield chunk.text
    finally:
        stream.close()


class GuestChat(QDialog):
    _delta = pyqtSignal(str)
    _finished = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._closed = threading.Event()
        self._history = []
        self._busy = False
        self.setWindowTitle("Zorvex · Guest chat")
        self.setMinimumSize(520, 400)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont))
        self.setStyleSheet("""
            QDialog { background: #080808; }
            QLabel { color: #aaaaaa; background: transparent; }
            QLabel#GuestTitle { color: #f5f5f5; }
            QPlainTextEdit, QLineEdit { color: #f5f5f5; background: #111111;
                border: 1px solid #282828; border-radius: 10px; padding: 11px;
                selection-color: #080808; selection-background-color: #eeeeee; }
            QLineEdit { placeholder-text-color: #999999; }
            QLineEdit:focus { border-color: #777777; }
            QPushButton { color: #eeeeee; background: #181818;
                border: 1px solid #404040; border-radius: 8px; padding: 9px 14px; }
            QPushButton:hover, QPushButton:focus { background: #262626; border-color: #aaaaaa; }
            QPushButton#GuestSend { color: #080808; background: #f5f5f5;
                border-color: #f5f5f5; font-weight: 600; }
            QPushButton#GuestSend:hover, QPushButton#GuestSend:focus { background: #dddddd;
                border-color: #999999; }
            QPushButton#GuestSend:disabled { color: #999999; background: #242424;
                border-color: #3a3a3a; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(11)
        title = QLabel("Chat with Zorvex")
        title.setObjectName("GuestTitle")
        title_font = self.font()
        title_font.setPointSize(20)
        title_font.setWeight(QFont.Weight.DemiBold)
        title.setFont(title_font)
        layout.addWidget(title)
        note = QLabel("Guest messages are processed online.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self._transcript = QPlainTextEdit()
        self._transcript.setReadOnly(True)
        self._transcript.setMaximumBlockCount(180)
        self._transcript.setAccessibleName("Guest conversation")
        layout.addWidget(self._transcript, 1)
        self._entry = QLineEdit()
        self._entry.setPlaceholderText("Ask Zorvex")
        self._entry.setAccessibleName("Guest message")
        self._entry.setMaxLength(3000)
        self._entry.returnPressed.connect(self._submit)
        self._send = QPushButton("Send")
        self._send.setObjectName("GuestSend")
        self._send.setCursor(Qt.CursorShape.PointingHandCursor)
        self._send.setAutoDefault(False)
        self._send.setDefault(False)
        self._send.clicked.connect(self._submit)
        row = QHBoxLayout()
        row.addWidget(self._entry, 1)
        row.addWidget(self._send)
        layout.addLayout(row)
        sign_in = QPushButton("Sign in as Zenith")
        sign_in.setAutoDefault(False)
        sign_in.setCursor(Qt.CursorShape.PointingHandCursor)
        sign_in.clicked.connect(self.accept)
        layout.addWidget(sign_in, alignment=Qt.AlignmentFlag.AlignRight)
        self._delta.connect(self._append)
        self._finished.connect(self._finish)
        self._entry.setFocus()

    def done(self, result):
        self._closed.set()
        self._history.clear()
        super().done(result)

    def _append(self, text):
        if self._closed.is_set():
            return
        self._transcript.moveCursor(QTextCursor.MoveOperation.End)
        self._transcript.insertPlainText(text)
        self._transcript.ensureCursorVisible()

    def _submit(self):
        message = self._entry.text().strip()
        if self._busy or not message:
            return
        self._entry.clear()
        self._append(f"You\n{message}\n\nZorvex\n")
        if _OWNER_CLAIM.search(message):
            self._append("Choose Sign in as Zenith to verify owner access. We can keep chatting here.\n\n")
            return
        self._busy = True
        self._send.setEnabled(False)
        history = tuple(self._history[-8:])

        def run():
            answer = []
            try:
                for delta in _guest_reply(history, message):
                    if self._closed.is_set():
                        return
                    answer.append(delta)
                    self._delta.emit(delta)
            except Exception:
                self._finished.emit(message, "")
                return
            self._finished.emit(message, "".join(answer).strip())

        threading.Thread(target=run, daemon=True, name="zorvex-guest").start()

    def _finish(self, message, answer):
        if self._closed.is_set():
            return
        if answer:
            self._history.extend((("user", message), ("model", answer)))
            del self._history[:-8]
        else:
            self._append("\nZorvex couldn’t reply. Try again in a moment.")
        self._append("\n\n")
        self._busy = False
        self._send.setEnabled(True)
