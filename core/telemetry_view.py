"""Animated desktop telemetry drawn from the existing psutil sample history."""
from __future__ import annotations

from functools import lru_cache
import math
import time

from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QFontDatabase, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF,
)
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from core.side_instruments import InstrumentBank
from core.interface_motion import reduce_motion as _reduce_motion


_HISTORY_SECONDS = 120.0
_STALE_SECONDS = 8.0
_MAX_CONTIGUOUS_GAP = 5.0
_WHITE = QColor("#f1f1f1")
_LABEL = QColor("#c2c2c2")
_SECONDARY = QColor("#a0a0a0")
_SIGNAL = QColor("#c7c7c7")


@lru_cache(maxsize=12)
def _font(size: int, bold: bool = False, mono: bool = False) -> QFont:
    font = (QFont("Menlo") if mono else
            QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont))
    font.setPixelSize(size)
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    return font


def _surface(painter: QPainter, width: int, height: int) -> None:
    bounds = QRectF(.5, .5, width - 1.0, height - 1.0)
    fill = QLinearGradient(bounds.topLeft(), bounds.bottomLeft())
    fill.setColorAt(0.0, QColor("#1b1b1b"))
    fill.setColorAt(0.35, QColor("#141414"))
    fill.setColorAt(1.0, QColor("#101010"))
    painter.setBrush(QBrush(fill))
    painter.setPen(QPen(QColor("#303030"), 1.0))
    painter.drawRoundedRect(bounds, 11, 11)
    bevel = QLinearGradient(12, 0, width - 12, 0)
    for offset, tone in ((0.0, "#414141"), (.29, "#626262"), (1.0, "#292929")):
        bevel.setColorAt(offset, QColor(tone))
    painter.setPen(QPen(QBrush(bevel), 1.0))
    painter.drawLine(QPointF(12, 1.0), QPointF(width - 12, 1.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)


class TelemetryBank(InstrumentBank):
    """One clock for the visible System instruments."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._clock = QTimer(self)
        self._clock.setInterval(40)
        self._clock.timeout.connect(self._advance)
        self._views = []
        self._watched_window = None
        self._phase = 0.0
        self._last_tick = 0.0

    def watch(self, *views):
        self._views.extend(views)

    def _sync_clock(self):
        if self.isVisible() and not self.window().isMinimized() and not _reduce_motion():
            if not self._clock.isActive():
                self._last_tick = time.monotonic()
                self._clock.start()
        else:
            self._clock.stop()

    def showEvent(self, event):
        super().showEvent(event)
        window = self.window()
        if self._watched_window is not window:
            if self._watched_window is not None:
                self._watched_window.removeEventFilter(self)
            window.installEventFilter(self)
            self._watched_window = window
        self._sync_clock()

    def hideEvent(self, event):
        self._clock.stop()
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if watched is self._watched_window and event.type() == QEvent.Type.WindowStateChange:
            self._sync_clock()
        return super().eventFilter(watched, event)

    def _advance(self):
        now = time.monotonic()
        self._phase += min(.25, now - self._last_tick)
        self._last_tick = now
        for view in self._views:
            if view.isVisible() and not view.visibleRegion().isEmpty():
                view.advance(self._phase, now)


class TelemetryFrame(QWidget):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.title = title
        self.setAccessibleName(title)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 34, 12, 10)
        self.body.setSpacing(6)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        _surface(painter, self.width(), self.height())
        painter.setPen(_WHITE)
        painter.setFont(_font(12, bold=True))
        painter.drawText(QPointF(12, 21), self.title)
        painter.setPen(QColor("#282828"))
        painter.drawLine(QPointF(12, 30.5), QPointF(self.width() - 12, 30.5))


class TelemetryChart(QWidget):
    """An isometric two-minute history with a readable, unprojected value."""

    def __init__(self, title: str, column: int, unit: str, ceiling: float | None = None):
        super().__init__()
        self.title, self.column, self.unit, self.ceiling = title, column, unit, ceiling
        self._samples: tuple[tuple[float, float], ...] = ()
        self.setMinimumHeight(102)
        self.setMaximumHeight(120)
        self.setAccessibleName(title)
        self.setToolTip("Local telemetry from the last 120 seconds. Gaps indicate missing samples.")

    def sizeHint(self):
        return QSize(226, 112)

    def set_samples(self, rows) -> None:
        samples = tuple((row[0], row[self.column]) for row in rows
                        if math.isfinite(row[0]) and math.isfinite(row[self.column]))
        changed = samples != self._samples
        self._samples = samples
        _, _, current = self._reading_at(time.monotonic())
        description = (self._format_value(current, include_unit=True)
                       if current is not None else "Telemetry unavailable")
        if changed or description != self.accessibleDescription():
            self.setAccessibleDescription(description)
            self.update()

    def _reading_at(self, now: float):
        rows = [(stamp, value) for stamp, value in self._samples
                if 0 <= now - stamp <= _HISTORY_SECONDS]
        ceiling = self.ceiling or max((value for _, value in rows), default=.01)
        if self.ceiling is None:
            ceiling = max(.01, ceiling) * 1.15
        current = rows[-1][1] if rows and now - rows[-1][0] < _STALE_SECONDS else None
        return rows, ceiling, current

    def _format_value(self, value: float | None, *, include_unit: bool = False) -> str:
        if value is None:
            return "—"
        if self.ceiling is not None:
            return f"{value:.0f}{self.unit}"
        suffix = f" {self.unit}" if include_unit else ""
        return f"{value:.2f}{suffix}"

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height = self.width(), self.height()
        _surface(painter, width, height)
        now = time.monotonic()
        rows, ceiling, current = self._reading_at(now)

        painter.setFont(_font(12, bold=True))
        painter.setPen(_WHITE)
        painter.drawText(QPointF(12, 21), self.title)
        painter.setFont(_font(17, bold=True, mono=True))
        painter.drawText(QRectF(width * .58, 7, width * .42 - 12, 21),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                         self._format_value(current))
        painter.setFont(_font(9, mono=True))
        painter.setPen(_SECONDARY)
        scale = f"0–{ceiling:.2f} {self.unit}" if self.ceiling is None else "0–100%"
        painter.drawText(QPointF(12, 36), scale)

        bottom = height - 20
        rise = bottom - 44
        span = width - 43
        sway = math.sin(self.column * .9)
        depth_x, depth_y = 12 + 3 * sway, 7 + 1.5 * sway

        def project(x, level, depth=0.0):
            return QPointF(15 + x * span + depth_x * depth,
                           bottom - level * rise - depth_y * depth + (x - .5) * 2 * sway)

        painter.setPen(QPen(QColor("#353535"), .7))
        painter.setBrush(QColor("#131313"))
        painter.drawPolygon(QPolygonF([project(0, 0), project(1, 0),
                                       project(1, 0, 1), project(0, 0, 1)]))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#242424"), .7))
        for mark in range(0, 13):
            x = mark / 12
            painter.drawLine(project(x, 0), project(x, 0, 1))
            if mark % 3 == 0:
                painter.drawLine(project(x, 0, 1), project(x, .85, 1))
        for level in (.33, .66, 1):
            painter.drawLine(project(0, level, 1), project(1, level, 1))

        coordinates = [(stamp, 1 - (now - stamp) / _HISTORY_SECONDS,
                        min(1.0, max(0.0, value / ceiling))) for stamp, value in rows]
        if self.column == 1:
            self._paint_columns(painter, coordinates, project)
        else:
            self._paint_trace(painter, coordinates, project)

        if current is not None:
            _, x, level = coordinates[-1]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_WHITE)
            painter.drawEllipse(project(x, level, .22), 2.1, 2.1)
        elif not rows:
            painter.setFont(_font(10))
            painter.setPen(_SECONDARY)
            painter.drawText(QRectF(12, 42, width - 24, bottom - 42),
                             Qt.AlignmentFlag.AlignCenter, "Waiting for samples")

        painter.setFont(_font(9, mono=True))
        painter.setPen(_SECONDARY)
        painter.drawText(QPointF(12, height - 7), "−120 s")
        status = "Now" if current is not None else "No signal"
        painter.drawText(QRectF(12, height - 19, width - 24, 15),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom, status)

    @staticmethod
    def _paint_columns(painter, coordinates, project):
        width = 1 / 88
        painter.setPen(Qt.PenStyle.NoPen)
        for _, x, level in coordinates:
            left, right = max(0.0, x - width), x
            front_left, front_right = project(left, level, .22), project(right, level, .22)
            rear_left, rear_right = project(left, level, .60), project(right, level, .60)
            painter.setBrush(QColor("#5d5d5d"))
            painter.drawPolygon(QPolygonF([front_right, rear_right,
                                           project(right, 0, .60), project(right, 0, .22)]))
            painter.setBrush(QColor("#a3a3a3"))
            painter.drawPolygon(QPolygonF([front_left, front_right,
                                           project(right, 0, .22), project(left, 0, .22)]))
            painter.setBrush(QColor("#dfdfdf"))
            painter.drawPolygon(QPolygonF([front_left, rear_left, rear_right, front_right]))

    def _paint_trace(self, painter, coordinates, project):
        if not coordinates:
            return
        crest = QPainterPath()
        stamp, x, level = coordinates[0]
        crest.moveTo(project(x, level, .22))
        for next_stamp, next_x, next_level in coordinates[1:]:
            point = project(next_x, next_level, .22)
            if next_stamp - stamp < _MAX_CONTIGUOUS_GAP:
                start = project(x, level, .22)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#2d2d2d"))
                painter.drawPolygon(QPolygonF([start, point,
                                               project(next_x, 0, .22), project(x, 0, .22)]))
                painter.setBrush(QColor("#7f7f7f"))
                painter.drawPolygon(QPolygonF([start, point, project(next_x, next_level, .65),
                                               project(x, level, .65)]))
                crest.lineTo(point)
            else:
                crest.moveTo(point)
            stamp, x, level = next_stamp, next_x, next_level
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#e2e2e2"), 1.1))
        painter.drawPath(crest)


class ResourceDial(QWidget):
    """A moving three-dimensional bezel around a separate CPU utilization arc."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.phase = 0.0
        self._reading = (None, "—", "Waiting for telemetry")
        self.setMinimumHeight(126)
        self.setMaximumHeight(187)
        self.setAccessibleName("CPU utilization")

    def sizeHint(self):
        return QSize(190, 166)

    def advance(self, phase: float, now: float):
        self.phase = phase
        self.update()

    def set_reading(self, value: float | None, text: str, detail: str = ""):
        if value is not None:
            value = max(0.0, min(100.0, value)) if math.isfinite(value) else None
        reading = (value, text, detail)
        if reading != self._reading:
            self._reading = reading
            self.setAccessibleDescription(text if value is not None else detail)
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height = self.width(), self.height()
        cx, cy = width * .5, height * .5
        radius = min(width * .43, height * .435)
        value, text, detail = self._reading

        def ring(scale, drop=0):
            r = radius * scale
            return QRectF(cx - r, cy - r + drop, r * 2, r * 2)

        shadow = QLinearGradient(0, cy - radius, 0, cy + radius)
        shadow.setColorAt(0.0, QColor("#303030"))
        shadow.setColorAt(1.0, QColor("#101010"))
        painter.setBrush(QBrush(shadow))
        painter.setPen(QPen(QColor("#3a3a3a"), .9))
        painter.drawEllipse(ring(1, 4))
        painter.setBrush(QColor("#111111"))
        painter.drawEllipse(ring(1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for size, tone in ((.925, "#4b4b4b"), (.83, "#2e2e2e"), (.59, "#2a2a2a")):
            painter.setPen(QPen(QColor(tone), .75))
            painter.drawEllipse(ring(size))

        for major, color in ((False, "#393939"), (True, "#8c8c8c")):
            painter.setPen(QPen(QColor(color), .75))
            for i in range(48):
                if (i % 4 == 0) != major:
                    continue
                theta = math.tau * i / 48
                dx, dy = radius * math.cos(theta), radius * math.sin(theta)
                start = .91 if major else .955
                painter.drawLine(QPointF(cx + dx * start, cy + dy * start),
                                 QPointF(cx + dx, cy + dy))

        self._paint_bezel(painter, cx, cy, radius)
        painter.setPen(QPen(QColor("#353535"), 2.4))
        painter.drawEllipse(ring(.73))
        if value is not None and value > 0:
            sweep = value * 3.6
            painter.setPen(QPen(_SIGNAL, 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(ring(.73), 90 * 16, -round(sweep * 16))

        painter.setFont(_font(9, mono=True))
        painter.setPen(_LABEL)
        painter.drawText(QRectF(0, cy - 25, width, 14), Qt.AlignmentFlag.AlignCenter, "CPU LOAD")
        painter.setFont(_font(27, bold=True, mono=True))
        painter.setPen(_WHITE)
        painter.drawText(QRectF(0, cy - 11, width, 31), Qt.AlignmentFlag.AlignCenter, text)
        if value is None and detail:
            painter.setFont(_font(9))
            painter.setPen(_SECONDARY)
            painter.drawText(QRectF(0, cy + 18, width, 12), Qt.AlignmentFlag.AlignCenter, detail)

    def _paint_bezel(self, painter, cx, cy, radius):
        pitch = .40 + math.sin(self.phase * .60) * .13
        yaw = math.sin(self.phase * .43) * .30
        roll = self.phase * .76
        sin_pitch, cos_pitch = math.sin(pitch), math.cos(pitch)
        sin_yaw, cos_yaw = math.sin(yaw), math.cos(yaw)
        for depth, scale, tone in ((0.0, .88, "#505050"), (.065, .90, "#aaaaaa")):
            painter.setPen(QPen(QColor(tone), 1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for arc in range(3):
                start = roll + arc * math.tau / 3
                path = QPainterPath()
                for step in range(15):
                    theta = start + step * .075
                    x, y = scale * math.cos(theta), scale * math.sin(theta)
                    # Pitch and yaw put both bands in a true depth plane. The
                    # near side scales up slightly as the assembly rotates.
                    z = y * sin_pitch + depth * cos_pitch
                    distance = 1 / (1 - .18 * (z * cos_yaw - x * sin_yaw))
                    point = QPointF(cx + radius * (x * cos_yaw + z * sin_yaw) * distance,
                                    cy + radius * (y * cos_pitch - depth * sin_pitch) * distance)
                    if step:
                        path.lineTo(point)
                    else:
                        path.moveTo(point)
                painter.drawPath(path)


class SensorBar(QWidget):
    """A beveled bar that eases between measured sensor readings."""

    def __init__(self, label: str):
        super().__init__()
        self.label = label
        self._value = self._prior = self._sampled_at = 0.0
        self._text = "—"
        self.setFixedHeight(30)
        self.setAccessibleName(label)

    def _displayed_at(self, now: float) -> float:
        progress = max(0.0, min(1.0, (now - self._sampled_at) / .25))
        return self._value + (self._prior - self._value) * (1 - progress) ** 2

    def advance(self, phase: float, now: float):
        if self._prior != self._value:
            if now >= self._sampled_at + .25:
                self._prior = self._value
            self.update()

    def set_value(self, pct: float, text: str):
        pct = max(0.0, min(100.0, pct)) if math.isfinite(pct) else 0.0
        if pct == self._value and text == self._text:
            return
        now = time.monotonic()
        self._prior = pct if _reduce_motion() else self._displayed_at(now)
        self._value, self._sampled_at, self._text = pct, now, text
        self.setAccessibleDescription(text)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(_font(9, mono=True))
        painter.setPen(_LABEL)
        painter.drawText(QPointF(1, 10), self.label)
        painter.drawText(QRectF(1, 0, self.width() - 3, 12),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._text)
        span = self.width() - 8
        painter.setPen(Qt.PenStyle.NoPen)
        painter.fillRect(QRectF(1, 21, span, 5), QColor("#292929"))
        painter.setBrush(QColor("#393939"))
        painter.drawPolygon(QPolygonF([QPointF(1, 21), QPointF(5, 18),
                                       QPointF(span + 5, 18), QPointF(span + 1, 21)]))
        fill = span * self._displayed_at(time.monotonic()) / 100
        if fill > 0:
            painter.fillRect(QRectF(1, 21, fill, 5), QColor("#989898"))
            painter.setBrush(_SIGNAL)
            painter.drawPolygon(QPolygonF([QPointF(1, 21), QPointF(5, 18),
                                           QPointF(fill + 5, 18), QPointF(fill + 1, 21)]))
