"""Quiet, paint-only instrument surfaces for the desktop's side banks.

These widgets have no timers, workers, or dependency on the application UI.
"""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget


def _font(size: float, bold: bool = False) -> QFont:
    font = QFont("Menlo")
    font.setPointSizeF(size)
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return font


class InstrumentBank(QWidget):
    """Let a scrollable bank shrink its flexible instruments before scrolling.

    Wrapped status labels activate Qt's height-for-width negotiation. Its
    preferred height would otherwise keep a QTextEdit at its 192px size hint,
    pushing command controls below the viewport even when they could fit.
    """

    def heightForWidth(self, width: int) -> int:
        layout = self.layout()
        if layout is not None:
            height = layout.minimumHeightForWidth(width)
            if height >= 0:
                return height
        return super().heightForWidth(width)


class InstrumentFrame(QWidget):
    """A notched instrument enclosure with a layout below its etched header."""

    def __init__(self, title: str, index: str = "", parent=None):
        super().__init__(parent)
        self.title = title
        self.index = index
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 35, 12, 12)
        self.body.setSpacing(7)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        if w < 24 or h < 32:
            return

        outline = QPainterPath()
        outline.moveTo(0.5, 8.5)
        outline.lineTo(8.5, 0.5)
        outline.lineTo(w - 21.5, 0.5)
        outline.lineTo(w - 0.5, 21.5)
        outline.lineTo(w - 0.5, h - 8.5)
        outline.lineTo(w - 8.5, h - 0.5)
        outline.lineTo(0.5, h - 0.5)
        outline.closeSubpath()
        surface = QLinearGradient(0, 0, w * .5, h)
        surface.setColorAt(0, QColor("#1a1a1a"))
        surface.setColorAt(.46, QColor("#111111"))
        surface.setColorAt(1, QColor("#0d0d0d"))
        painter.setBrush(surface)
        painter.setPen(QPen(QColor("#363636"), 0.9))
        painter.drawPath(outline)

        painter.setPen(QPen(QColor("#797979"), 1.0))
        painter.drawLine(QPointF(9, 0.5), QPointF(36, 0.5))
        painter.drawLine(QPointF(0.5, h - 19), QPointF(0.5, h - 0.5))
        painter.drawLine(QPointF(0.5, h - 0.5), QPointF(22, h - 0.5))
        painter.drawLine(QPointF(w - 0.5, h - 26), QPointF(w - 0.5, h - 8.5))

        # Header datum line and diagonal etched corner marks.
        painter.setPen(QPen(QColor("#303030"), 0.8))
        painter.drawLine(QPointF(12, 28.5), QPointF(w - 12, 28.5))
        painter.setPen(QPen(QColor("#5d5d5d"), 0.8))
        painter.drawLine(QPointF(12, 28.5), QPointF(33, 28.5))
        for offset in (0, 4, 8):
            painter.drawLine(QPointF(w - 18 - offset, 5), QPointF(w - 6 - offset, 17))

        painter.setFont(_font(7.2, True))
        painter.setPen(QColor("#ededed"))
        title_width = max(1, w - (56 if self.index else 30))
        title = QFontMetrics(painter.font()).elidedText(
            self.title, Qt.TextElideMode.ElideRight, int(title_width))
        painter.drawText(QRectF(12, 6, title_width, 18),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        if self.index:
            painter.setFont(_font(6.2))
            painter.setPen(QColor("#a8a8a8"))
            painter.drawText(QRectF(w - 49, 7, 25, 16),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             self.index)

        # Small registration marks, outside the child content area.
        painter.setPen(QPen(QColor("#363636"), 0.65))
        for y in range(41, int(h) - 13, 8):
            length = 4 if (y - 41) % 32 == 0 else 2
            painter.drawLine(QPointF(w - 5 - length, y), QPointF(w - 5, y))
        painter.end()
