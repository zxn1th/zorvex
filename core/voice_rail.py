"""Voice controls with a compact perspective instrument."""

import math
import time

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPainterPath, QPen, QRadialGradient
from PyQt6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from core.interface_motion import reduce_motion
from core.voice_sphere import MICROPHONE_INK, PLAYBACK_INK, VoiceMotion


class VoiceRailCard(QFrame):
    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("VoiceRailCard")
        self.setStyleSheet("""
            QFrame#VoiceRailCard {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #1b1b1b, stop:.36 #141414, stop:1 #101010);
                border: 1px solid #303030;
                border-top-color: #414141;
                border-radius: 12px;
            }
        """)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(11, 9, 11, 10)
        self.body.setSpacing(6)
        self._heading = QLabel(title)
        font = QFont("Menlo", 8, QFont.Weight.DemiBold)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, .9)
        self._heading.setFont(font)
        self._heading.setStyleSheet("color: #eeeeee; background: transparent; border: none;")
        self._heading.setAccessibleName(title)
        self.body.addWidget(self._heading)

    def set_title(self, title: str) -> None:
        self._heading.setText(title)
        self._heading.setAccessibleName(title)


_BUTTON_STYLE = """
    QPushButton {{
        color: {foreground};
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
            stop:0 {top}, stop:1 {bottom});
        border: 1px solid {edge}; border-top-color: {light_edge};
        border-radius: 7px; padding: 0 7px;
    }}
    QPushButton:hover {{ background: {hover}; border-color: #858585; }}
    QPushButton:pressed {{ background: {bottom}; border-color: #a4a4a4; }}
    QPushButton:focus {{ border-color: #dedede; }}
    QPushButton:checked {{ background: #333333; color: #fafafa; border-color: #757575; }}
    QPushButton:disabled {{ background: #121212; color: #858585; border-color: #2a2a2a; }}
"""


def button_style(*, primary: bool = False, active: bool = False) -> str:
    if primary:
        return _BUTTON_STYLE.format(foreground="#171717", top="#efefef", bottom="#c4c4c4",
                                    edge="#b0b0b0", light_edge="#f7f7f7", hover="#ffffff")
    return _BUTTON_STYLE.format(foreground="#e8e8e8", top="#292929", bottom="#1c1c1c",
                                edge="#676767" if active else "#393939",
                                light_edge="#858585" if active else "#515151", hover="#323232")


def rail_font(size: int, weight=QFont.Weight.Normal) -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
    font.setPointSize(size)
    font.setWeight(weight)
    return font


def rail_button(text: str, height: int = 27, *, primary: bool = False) -> QPushButton:
    button = QPushButton(text)
    button.setFixedHeight(height)
    button.setFont(rail_font(9, QFont.Weight.DemiBold))
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setStyleSheet(button_style(primary=primary))
    return button


_RING = tuple((math.cos(i * math.tau / 40), math.sin(i * math.tau / 40)) for i in range(41))


class VoiceLinkMark(QWidget):
    """A compact gyroscope that responds to the same audio as the main HUD."""

    def __init__(self, signal):
        super().__init__()
        self.setFixedSize(70, 59)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._signal = signal
        self._motion = VoiceMotion()
        self._last_step = 0.0
        self._window = None
        self._timer = QTimer(self, interval=125)
        self._timer.timeout.connect(self._step)

    def _sync_timer(self) -> None:
        if self.isVisible() and not self.window().isMinimized():
            if not self._timer.isActive():
                self._last_step = time.monotonic()
                self._timer.start()
        else:
            self._timer.stop()
            self._motion.clear_levels()

    def showEvent(self, event):
        super().showEvent(event)
        window = self.window()
        if window is not self._window:
            if self._window is not None:
                self._window.removeEventFilter(self)
            self._window = window
            if window is not self:
                window.installEventFilter(self)
        self._sync_timer()

    def hideEvent(self, event):
        self._timer.stop()
        self._motion.clear_levels()
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if watched is self._window and event.type() in (
                QEvent.Type.WindowStateChange, QEvent.Type.Show, QEvent.Type.Hide):
            self._sync_timer()
        return super().eventFilter(watched, event)

    def _step(self):
        if self.visibleRegion().isEmpty():
            self._last_step = time.monotonic()
            return
        now = time.monotonic()
        levels = self._signal.levels(now, time.time())
        dt = now - self._last_step
        self._last_step = now
        previous = (self._motion.microphone, self._motion.playback)
        reduced = reduce_motion()
        active = max(*levels, *previous) > .02
        self._motion.advance(dt, levels, animate=active and not reduced)
        interval = 33 if active and not reduced else 125
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)
        if (active and not reduced) or previous != (self._motion.microphone, self._motion.playback):
            self.update()

    def paintEvent(self, event):
        mic, playback = self._motion.microphone, self._motion.playback
        reduced = reduce_motion()
        phase = 0.0 if reduced else self._motion.phase
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.translate(self.width() / 2, self.height() / 2)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#363636"), .75))
            painter.drawEllipse(QPointF(), 26, 26)
            painter.setPen(QPen(QColor("#5f5f5f"), .8))
            for x, y in ((28, 0), (-28, 0), (0, 28), (0, -28)):
                painter.drawLine(QPointF(x * .88, y * .88), QPointF(x, y))

            front_rails = []
            for radius, tilt, roll, level, color in (
                    (21, .96, phase * .8, mic, MICROPHONE_INK),
                    (18, 1.14, 1.3 - phase * .7, playback, PLAYBACK_INK)):
                back, front = QPainterPath(), QPainterPath()
                ct, st = math.cos(tilt), math.sin(tilt)
                cr, sr = math.cos(roll), math.sin(roll)
                previous = None
                last_path = None
                for x, y in _RING:
                    z = y * st
                    depth_scale = radius * 4 / (4 - z)
                    point = QPointF((x * cr - y * ct * sr) * depth_scale,
                                    (x * sr + y * ct * cr) * depth_scale)
                    path = front if z >= 0 else back
                    if path is not last_path:
                        path.moveTo(point if previous is None else previous)
                    path.lineTo(point)
                    previous, last_path = point, path
                painter.setPen(QPen(QColor("#494949"), .8))
                painter.drawPath(back)
                front_rails.append((front, level, color))

            radius = 9 if reduced else 9 + 2 * max(mic, playback)
            globe = QRadialGradient(QPointF(-3, -4), radius * 1.5)
            globe.setColorAt(0, QColor("#f2f2f2"))
            globe.setColorAt(.38, QColor("#a2a2a2"))
            globe.setColorAt(.74, QColor("#343434"))
            globe.setColorAt(1, QColor("#171717"))
            painter.setBrush(globe)
            painter.setPen(QPen(QColor("#828282"), .7))
            painter.drawEllipse(QRectF(-radius, -radius, 2 * radius, 2 * radius))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for rail, level, color in front_rails:
                tone = QColor(color) if level > .02 else QColor("#8f8f8f")
                tone.setAlpha(round(123 + 117 * level))
                painter.setPen(QPen(tone, .9 if reduced else .9 + level * .55))
                painter.drawPath(rail)
