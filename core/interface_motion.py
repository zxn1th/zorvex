"""Native HUD surfaces and time-based interaction feedback."""
import math
import os
import sys
import time
from functools import lru_cache
from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen, QLinearGradient
from PyQt6.QtWidgets import QWidget, QPushButton


@lru_cache(maxsize=1)
def reduce_motion() -> bool:
    if os.getenv("ZORVEX_REDUCE_MOTION", "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    if sys.platform == "darwin":
        try:
            from AppKit import NSWorkspace

            return bool(NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion())
        except (ImportError, AttributeError):
            pass
    return False


def visible(widget):
    return widget.isVisible() and not widget.window().isMinimized()


class MotionPanel(QWidget):
    """A softly lit desktop surface with a quiet edge reflection."""
    def __init__(self, parent=None, *, animate: bool = True):
        super().__init__(parent)
        self._animate_edge = animate
        self._light_timer = QTimer(self)
        self._light_timer.timeout.connect(self._advance)
        self._light_timer.setInterval(80)
        self._animation_window = None
        self._phase = 0.0
        self._last_tick = 0.0

    def _sync_motion_timer(self):
        # Hidden overlays can live for the whole app session. Skipping their
        # paint still woke Python fifteen times a second per panel; stop the
        # timer itself until there is an actual surface to animate.
        if self._animate_edge and visible(self) and not reduce_motion():
            if not self._light_timer.isActive():
                self._last_tick = time.monotonic()
                self._light_timer.start()
        else:
            self._light_timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        window = self.window()
        if window is not self._animation_window:
            if self._animation_window is not None:
                self._animation_window.removeEventFilter(self)
            self._animation_window = window
            if window is not self:
                window.installEventFilter(self)
        self._sync_motion_timer()

    def hideEvent(self, event):
        self._light_timer.stop()
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if watched is self._animation_window and event.type() in (
                QEvent.Type.WindowStateChange, QEvent.Type.Show, QEvent.Type.Hide):
            self._sync_motion_timer()
        return super().eventFilter(watched, event)

    def _advance(self):
        if visible(self):
            now = time.monotonic()
            self._phase += min(.16, now - self._last_tick)
            self._last_tick = now
            if not self.visibleRegion().isEmpty():
                self.update()
        else:
            self._light_timer.stop()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        box = QRectF(.5, .5, max(1, w - 1), max(1, h - 1))
        surface = QLinearGradient(0, 0, w * .27, max(1, h))
        surface.setColorAt(0, QColor("#202020"))
        surface.setColorAt(.48, QColor("#151515"))
        surface.setColorAt(1, QColor("#0e0e0e"))
        p.setBrush(surface)
        p.setPen(QPen(QColor(201, 201, 201, 60), 1))
        p.drawRoundedRect(box, 10, 10)

        # The feathered reflection moves slowly enough to stay peripheral.
        if w > 120:
            x = w * (.5 + .31 * math.sin(self._phase * .24 - .9))
            half = min(w * .12, 44)
            reflection = QLinearGradient(x - half, 0, x + half, 0)
            reflection.setColorAt(0, QColor(231, 231, 231, 0))
            reflection.setColorAt(.48, QColor(231, 231, 231, 126))
            reflection.setColorAt(1, QColor(231, 231, 231, 0))
            pen = QPen()
            pen.setBrush(reflection)
            pen.setWidthF(1.2)
            p.setPen(pen)
            p.drawLine(QPointF(x - half, 1.0), QPointF(x + half, 1.0))
        p.end()


class MotionButton(QPushButton):
    """Native button interaction with a short soft highlight."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._shine = 0.0
        self._target = 0.0
        self._last_tick = 0.0
        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(16)
        self._hover_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._hover_timer.timeout.connect(self._animate)

    def enterEvent(self, event):
        self._set_target(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._set_target(0.0)
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._hover_timer.stop()
        self._shine = self._target = 0.0
        super().hideEvent(event)

    def _set_target(self, target: float):
        self._target = target
        if reduce_motion() or not visible(self):
            self._hover_timer.stop()
            self._shine = target
            self.update()
        elif not self._hover_timer.isActive():
            self._last_tick = time.monotonic()
            self._hover_timer.start()

    def _animate(self):
        now = time.monotonic()
        dt = min(.12, now - self._last_tick)
        self._last_tick = now
        self._shine += (self._target - self._shine) * -math.expm1(-dt / .045)
        if not visible(self) or abs(self._target - self._shine) < .015:
            self._shine = self._target
            self._hover_timer.stop()
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._shine < .01 or not self.isEnabled() or self.width() < 6 or self.height() < 6:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        strength = self._shine * (.52 if self.isDown() else 1.0)
        g = QLinearGradient(0, 1, self.width() * .68, self.height())
        g.setColorAt(0, QColor(236, 236, 236, round(26 * strength)))
        g.setColorAt(1, QColor(215, 215, 215, 0))
        p.setBrush(g)
        p.setPen(QPen(QColor(229, 229, 229, round(123 * strength)), 1))
        p.drawRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 6, 6)
        p.end()
