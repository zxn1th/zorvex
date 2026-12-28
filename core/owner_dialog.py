"""Local owner sign-in before the assistant runtime loads."""
from __future__ import annotations

import threading
import sys

from PyQt6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QFontDatabase, QLinearGradient, QPainter, QPainterPath, QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from core.interface_motion import reduce_motion

_UNLOCK_REASON = "Unlock Zenith's private Zorvex workspace"


def _device_name():
    if sys.platform == "win32":
        return "Windows Hello"
    if sys.platform == "darwin":
        return "Touch ID"
    return "device authentication"


def _fingerprint_paths():
    strokes = (
        ((-23, 0), ((-24, -14, -14, -24, 0, -24), (13, -24, 24, -15, 24, -1))),
        ((-25, 12), ((-18, 9, -16, 4, -16, -2), (-16, -11, -9, -17, 0, -17),
                     (11, -17, 17, -10, 17, 0), (17, 5, 16, 9, 19, 12))),
        ((-20, 21), ((-11, 16, -8, 8, -8, 0), (-8, -5, -6, -10, 0, -10),
                     (6, -10, 10, -5, 10, 2), (10, 11, 8, 18, 14, 23))),
        ((-10, 25), ((-4, 20, 0, 11, 0, 1),)),
        ((-1, 27), ((3, 23, 5, 19, 6, 15),)),
    )
    paths = []
    for start, curves in strokes:
        path = QPainterPath(QPointF(*start))
        for curve in curves:
            path.cubicTo(*curve)
        paths.append(path)
    return tuple(paths)


class _TouchIDArt(QWidget):
    """A small glass medallion whose light increases during verification."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(148, 154)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._print = _fingerprint_paths()
        self._pulse = 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(1700)
        self._animation.setStartValue(0.0)
        self._animation.setKeyValueAt(.5, 1.0)
        self._animation.setEndValue(0.0)
        self._animation.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._animation.setLoopCount(-1)
        self._animation.valueChanged.connect(self._set_pulse)

    def set_busy(self, busy: bool):
        if busy and not reduce_motion():
            self._animation.start()
        else:
            self._animation.stop()
            self._set_pulse(float(busy) * .6)

    def hideEvent(self, event):
        self._animation.stop()
        super().hideEvent(event)

    def _set_pulse(self, strength: float):
        self._pulse = strength
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.translate(self.width() / 2, self.height() / 2)
            painter.setPen(Qt.PenStyle.NoPen)
            glow = QRadialGradient(QPointF(1, 2), 73)
            glow.setColorAt(0, QColor(222, 222, 222, 50 + round(22 * self._pulse)))
            glow.setColorAt(.60, QColor(199, 199, 199, 24 + round(15 * self._pulse)))
            glow.setColorAt(1, QColor(199, 199, 199, 0))
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(), 73, 73)

            bezel = QLinearGradient(-54, -55, 49, 53)
            for position, color in ((0, "#545454"), (.40, "#292929"), (1, "#111111")):
                bezel.setColorAt(position, QColor(color))
            painter.setBrush(bezel)
            painter.setPen(QPen(QColor(228, 228, 228, 74), 1))
            painter.drawEllipse(QPointF(0, 3), 54, 54)

            lens = QRadialGradient(QPointF(-17, -20), 84)
            for position, color in ((0, "#484848"), (.56, "#242424"), (1, "#101010")):
                lens.setColorAt(position, QColor(color))
            painter.setBrush(lens)
            painter.setPen(QPen(QColor(229, 229, 229, 90), 1))
            painter.drawEllipse(QPointF(), 48, 48)

            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(237, 237, 237, 158), 1.1, cap=Qt.PenCapStyle.RoundCap))
            painter.drawArc(QRectF(-48, -48, 96, 96), 77 * 16, 62 * 16)

            ink = QLinearGradient(-22, -27, 22, 27)
            ink.setColorAt(0, QColor("#ffffff"))
            ink.setColorAt(1, QColor("#c7c7c7"))
            for stroke in self._print:
                painter.setPen(QPen(QColor(235, 235, 235, 32 + round(25 * self._pulse)),
                                    6, cap=Qt.PenCapStyle.RoundCap))
                painter.drawPath(stroke)
                painter.setPen(QPen(QBrush(ink), 2.1, cap=Qt.PenCapStyle.RoundCap))
                painter.drawPath(stroke)


class OwnerDialog(QDialog):
    """Ask macOS to verify a fingerprint and hand the caller an owner session."""

    _finished = pyqtSignal(str)

    def __init__(self, auth, parent=None, *,
                 reason=_UNLOCK_REASON, allow_guest=True,
                 ttl=3600, dashboard_approval=False):
        super().__init__(parent)
        self.auth = auth
        self._reason = reason
        self._ttl = ttl
        self._dashboard_approval = dashboard_approval
        unlocking = reason == _UNLOCK_REASON
        self.token = None
        self._busy = False
        self._closed = threading.Event()
        self._token_lock = threading.Lock()
        self._pending_token = None
        device_name = _device_name()
        self.setWindowTitle(f"Zorvex · {device_name}")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.WindowTitleHint
                            | Qt.WindowType.WindowCloseButtonHint)
        self.setModal(True)
        self.setMinimumWidth(480)
        self.setMaximumWidth(520)
        self.setStyleSheet("""
            QLabel { background: transparent; color: #f5f5f5; }
            QLabel#Mark {
                color: #f3f3f3; border-radius: 10px; border: 1px solid #505050;
                background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #353535,stop:1 #141414);
                font-size: 19px; font-weight: 700;
            }
            QLabel#Heading { font-size: 32px; font-weight: 700; }
            QLabel#Subtitle { color: #b4b4b4; font-size: 13px; }
            QLabel#Status { color: #d1d1d1; font-size: 12px; }
            QLabel#Status[error="true"] { color: #ffc3c4; }
            QPushButton { min-height: 19px; border-radius: 9px; border: 1px solid #353535;
                font-size: 13px; font-weight: 600; padding: 9px 15px; }
            QPushButton#Unlock {
                color: #111111; border-color: #e1e1e1; min-height: 24px;
                background: qlineargradient(x1:0,y1:0,x2:1,y2:1,
                    stop:0 #f2f2f2,stop:.51 #dcdcdc,stop:1 #b9b9b9);
            }
            QPushButton#Unlock:hover { background: #f5f5f5; }
            QPushButton#Unlock:pressed { background: #bcbcbc; }
            QPushButton#Unlock:focus { border: 2px solid #ffffff; padding: 8px 14px; }
            QPushButton#Unlock:disabled { color: #a9a9a9; background: #242424; border-color: #373737; }
            QPushButton#Secondary { color: #c8c8c8; background: #131313; }
            QPushButton#Secondary:hover { color: #f7f7f7; border-color: #666666; background: #202020; }
            QPushButton#Secondary:pressed { background: #2c2c2c; }
            QPushButton#Secondary:focus { border-color: #b0b0b0; }
            QPushButton#Secondary:disabled { color: #848484; }
            QProgressBar { background: #242424; border: 0; border-radius: 2px; }
            QProgressBar::chunk { background: #dcdcdc; border-radius: 2px; }
        """)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
        font.setPointSize(12)
        self.setFont(font)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 23, 28, 24)
        layout.setSpacing(0)

        top = QHBoxLayout()
        top.setSpacing(11)
        mark = QLabel("Z")
        mark.setObjectName("Mark")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(34, 34)
        mark.setAccessibleName("")
        top.addWidget(mark)
        brand = QLabel("ZORVEX")
        brand_font = QFont(font)
        brand_font.setPointSize(11)
        brand_font.setWeight(QFont.Weight.Bold)
        brand_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.1)
        brand.setFont(brand_font)
        top.addWidget(brand)
        top.addStretch()
        layout.addLayout(top)
        layout.addSpacing(14)
        hero = QHBoxLayout()
        hero.setSpacing(10)
        intro = QVBoxLayout()
        intro.setSpacing(9)
        intro.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        title, accent = ("Welcome back,", "Zenith.") if unlocking else ("Confirm with", f"{device_name}.")
        heading = f"{title}<br><span style='color:#d6d6d6'>{accent}</span>"
        self.heading = QLabel(heading)
        self.heading.setObjectName("Heading")
        intro.addWidget(self.heading)
        summary = "Unlock your private workspace." if unlocking else f"{reason.rstrip('.')}."
        self.subtitle = QLabel(summary)
        self.subtitle.setObjectName("Subtitle")
        self.subtitle.setTextFormat(Qt.TextFormat.PlainText)
        self.subtitle.setWordWrap(True)
        intro.addWidget(self.subtitle)
        hero.addLayout(intro, 1)
        self._art = _TouchIDArt()
        hero.addWidget(self._art)
        layout.addLayout(hero)

        self.status = QLabel()
        self.status.setObjectName("Status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(31)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setAccessibleName(f"{device_name} verification")
        self.progress.setRange(0, 100 if reduce_motion() else 0)
        self.progress.setValue(self.progress.maximum())
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        layout.addWidget(self.progress)
        layout.addSpacing(10)
        self.submit_button = QPushButton(
            f"Unlock with {device_name}" if unlocking else f"Confirm with {device_name}"
        )
        self.submit_button.setObjectName("Unlock")
        self.submit_button.setDefault(True)
        self.submit_button.clicked.connect(self._submit)
        layout.addWidget(self.submit_button)
        layout.addSpacing(8)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.cancel_button = QPushButton("Not now")
        self.cancel_button.setObjectName("Secondary")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        self.guest_button = QPushButton("Guest chat")
        self.guest_button.setObjectName("Secondary")
        self.guest_button.setAutoDefault(False)
        self.guest_button.clicked.connect(self._open_guest)
        buttons.addWidget(self.guest_button, 1)
        buttons.addWidget(self.cancel_button, 1)
        layout.addLayout(buttons)
        self.setTabOrder(self.submit_button, self.guest_button)
        self.setTabOrder(self.guest_button, self.cancel_button)
        self.submit_button.setFocus()
        self.guest_button.setVisible(allow_guest)
        self.progress.hide()
        self._finished.connect(self._on_finished)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.fillRect(event.rect(), QColor("#070707"))
            glow = QRadialGradient(QPointF(self.width() * .81, self.height() * .35), self.width() * .67)
            glow.setColorAt(0, QColor("#202020"))
            glow.setColorAt(.48, QColor("#101010"))
            glow.setColorAt(1, QColor("#070707"))
            painter.fillRect(event.rect(), glow)

    def _set_status(self, text, *, error=False):
        self.status.setText(text)
        self.status.setProperty("error", error)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def _set_busy(self, busy):
        self._busy = busy
        self.submit_button.setEnabled(not busy)
        self.guest_button.setEnabled(not busy)
        self.progress.setVisible(busy)
        self._art.set_busy(busy)

    def _open_guest(self):
        from core.guest_chat import GuestChat

        guest = GuestChat(self)
        guest.exec()
        guest.setParent(None)
        self.submit_button.setFocus()

    def _submit(self):
        if self._busy or self._closed.is_set():
            return
        self._set_busy(True)
        device_name = _device_name()
        self._set_status(
            "Place your finger on the Touch ID sensor…" if device_name == "Touch ID"
            else "Confirm this request with Windows Hello…" if device_name == "Windows Hello"
            else "Confirm with your device…"
        )
        window_handle = int(self.winId()) if sys.platform == "win32" else None

        def run():
            token = None
            try:
                token = self.auth.sign_in_with_device_auth(
                    self._closed, reason=self._reason, ttl=self._ttl,
                    dashboard_approval=self._dashboard_approval,
                    window_handle=window_handle,
                )
                if token:
                    error = ""
                else:
                    if device_name == "Touch ID":
                        error = ("Touch ID did not complete. Make sure a fingerprint is set up "
                                 "in System Settings → Touch ID & Password, then try again.")
                    elif device_name == "Windows Hello":
                        error = ("Windows Hello did not complete. Check that Hello is configured "
                                 "for this Windows account, then try again.")
                    else:
                        error = "Device verification did not complete; no owner session was created."
            except Exception:
                error = "Zorvex couldn't open your local session. Close the app and try again."
            with self._token_lock:
                if not self._closed.is_set():
                    self._pending_token = token
                    self._finished.emit(error)
                    return
            if token:
                self._revoke(token)

        threading.Thread(target=run, name="zorvex-owner-check", daemon=True).start()

    def _on_finished(self, error):
        if self._closed.is_set():
            return
        self._set_busy(False)
        with self._token_lock:
            self.token, self._pending_token = self._pending_token, None
        if self.token:
            self._closed.set()
            super().accept()
        else:
            self._set_status(error, error=True)
            self.submit_button.setFocus()

    def _revoke(self, token):
        try:
            self.auth.revoke(token)
        except Exception:
            pass  # A cancelled sign-in never exposes its token to a caller.

    def reject(self):
        self._closed.set()
        with self._token_lock:
            token, self._pending_token = self._pending_token, None
        if token:
            threading.Thread(target=self._revoke, args=(token,),
                             name="zorvex-owner-revoke", daemon=True).start()
        super().reject()


def authenticate_owner(auth, parent=None, **options):
    """Return an authenticated local session token, or None on cancellation."""
    dialog = OwnerDialog(auth, parent, **options)
    accepted = False
    try:
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        if not accepted:
            dialog.reject()
    return dialog.token if accepted else None
