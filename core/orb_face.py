"""Expressions for the center orb, driven by the existing HUD and audio levels."""
from __future__ import annotations

import math
from dataclasses import dataclass

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient


_PEARL = QColor("#e7f0fa")
_ICE = QColor("#c6dcf1")
_GOLD = QColor("#ffdba2")
_SLATE = QColor("#94a4b7")
_AMBER = QColor("#dbaf8c")
_INK = QColor("#101721")
_BLINK = (4.7, 2.25, .19)
_WINK = (11.3, 9.8, .43)


@dataclass(frozen=True)
class _Pose:
    ink: QColor
    eyes: tuple[float, float] = (.17, .17)
    brows: tuple[float, float] = (.008, .008)
    gaze: tuple[float, float] = (0., 0.)
    nod: float = 0.
    tilt: float = 0.
    smile: float = .082
    opening: float = 0.
    width: float = .148
    lids: float = .035
    cheeks: float = .28
    indicator: str = ""


def _gesture(beat: float, period: float, center: float, span: float) -> float:
    position = abs(beat % period - center) / span
    return .5 + .5 * math.cos(math.pi * position) if position < 1 else 0.


def face_is_gesturing(phase: float) -> bool:
    """Use the existing idle timer's full cadence around brief eyelid gestures."""
    beat = phase * 3.
    # Include the approach and recovery so the throttled idle frames don't
    # skip the gesture or leave the face stuck halfway through it.
    return any(abs(beat % period - center) < span + .22 for period, center, span in (_BLINK, _WINK))


def _pose(state: str, beat: float, microphone: float, playback: float,
          muted: bool, speaking: bool, still: bool) -> _Pose:
    sway = math.sin(beat * .86)
    blink = 0. if still else _gesture(beat, *_BLINK)

    if speaking:
        # Playback level opens the mouth. The small changes in width give
        # voiced syllables shape without guessing phonemes from loudness.
        articulation = math.sqrt(playback)
        rounded = .5 + .5 * math.sin(beat * 6.2)
        return _Pose(
            _GOLD, eyes=(.125 * (1 - blink), .14 * (1 - blink)),
            brows=(.019, .025 + .029 * playback), gaze=(.013 * sway, 0.),
            nod=.026 * playback, tilt=2.5 * playback * sway, smile=.073,
            opening=.155 * articulation, width=.151 - .066 * rounded * articulation,
            cheeks=.48 + .34 * playback,
        )
    if state == "SLEEPING":
        return _Pose(
            _SLATE, eyes=(0., 0.), brows=(0., 0.),
            nod=.055 + .021 * math.sin(beat * 1.2), tilt=-7.,
            smile=.042, width=.092, lids=.052, cheeks=0.,
        )
    if state in {"THINKING", "PROCESSING"}:
        thinking = state == "THINKING"
        return _Pose(
            _ICE, eyes=(.115 * (1 - blink), (.191 if thinking else .135) * (1 - blink)),
            brows=(.006, .072 if thinking else .025),
            gaze=(.041 + .017 * sway, -.032) if thinking else (.038 * sway, .012),
            tilt=-8. if thinking else 3., smile=.037 if thinking else .016,
            width=.105 if thinking else .123, cheeks=.16, indicator=state,
        )
    if state in {"OFFLINE", "MIC BLOCKED", "MIC PERMISSION", "MIC RETRYING"}:
        return _Pose(
            _AMBER, eyes=(.106 * (1 - blink), .106 * (1 - blink)),
            brows=(.035, .035), gaze=(0., .018), smile=-.027, width=.096, cheeks=0.,
        )
    if muted:
        return _Pose(
            _SLATE, eyes=(.118 * (1 - blink), .118 * (1 - blink)),
            brows=(.015, .015), nod=.018, smile=.033, width=.109, cheeks=0.,
        )

    if state != "LISTENING":
        return _Pose(
            _ICE, eyes=(.131 * (1 - blink), .131 * (1 - blink)),
            gaze=(.02 * sway, .01), smile=.044, width=.11, cheeks=.14,
        )

    wink = 0. if still else _gesture(beat, *_WINK) * (1. - microphone)
    attention = math.sqrt(microphone)
    eyes = (.165 + .078 * attention) * (1. - blink)
    return _Pose(
        _PEARL, eyes=(eyes, eyes * (1. - wink)),
        brows=(.012 + .041 * attention, .012 + .033 * attention + .039 * wink),
        gaze=(.018 * sway, -.017 * attention), nod=.031 * attention,
        tilt=-5.5 * wink + 4. * attention * math.sin(beat * 2.2),
        smile=.077 + .033 * wink, opening=.047 * attention + .032 * wink,
        width=.144 + .022 * wink, lids=-.034 if wink > .4 else .022,
        cheeks=.33 + .33 * wink + .16 * attention,
    )


def _stroke(ink: QColor, width: float) -> QPen:
    pen = QPen(ink)
    pen.setWidthF(width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _eye(painter: QPainter, x: float, height: float, brow: float, pose: _Pose) -> None:
    y = -.15
    gaze_x, gaze_y = pose.gaze
    if height < .035:
        lid = QPainterPath(QPointF(x - .058, y))
        lid.quadTo(x, y + pose.lids, x + .058, y)
        painter.setPen(_stroke(pose.ink, .024))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(lid)
    else:
        width = .116
        eye = QRectF(x - width / 2, y - height / 2, width, height)
        lens = QLinearGradient(eye.topLeft(), eye.bottomLeft())
        lens.setColorAt(0, pose.ink.lighter(109))
        lens.setColorAt(1, pose.ink.darker(129))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(lens)
        painter.drawRoundedRect(eye, .048, .048)

        pupil = QPointF(x + gaze_x * .57, y + gaze_y * .67)
        pupil_height = min(.045, height * .32)
        painter.setBrush(_INK)
        painter.drawEllipse(pupil, .028, pupil_height)
        painter.setBrush(pose.ink.lighter(122))
        painter.drawEllipse(pupil + QPointF(-.009, -pupil_height * .38), .009, pupil_height * .23)

    if brow > 0.:
        brow_ink = QColor(pose.ink)
        brow_ink.setAlpha(184)
        y = -.285 - brow * .38
        arch = QPainterPath(QPointF(x - .054, y))
        arch.quadTo(x - .008, y - .018 - brow, x + .054, y - brow * .22)
        painter.setPen(_stroke(brow_ink, .016))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(arch)


def _mouth(painter: QPainter, pose: _Pose) -> None:
    width, opening = pose.width, pose.opening
    y = .078
    mouth = QPainterPath(QPointF(-width, y))
    painter.setPen(_stroke(pose.ink, .022))
    if opening > .015:
        mouth.cubicTo(-width * .62, y + pose.smile * .68 - opening * .51,
                      width * .61, y + pose.smile * .68 - opening * .51, width, y)
        mouth.cubicTo(width * .61, y + pose.smile + opening,
                      -width * .62, y + pose.smile + opening, -width, y)
        mouth.closeSubpath()
        painter.setBrush(_INK)
    else:
        mouth.cubicTo(-width * .56, y + pose.smile,
                      width * .53, y + pose.smile, width, y - .008)
        painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(mouth)


def paint_face(painter: QPainter, state: str, phase: float, microphone: float,
               playback: float, muted: bool, speaking: bool, still: bool) -> None:
    beat = phase * 3.
    pose = _pose(state, beat, microphone, playback, muted, speaking, still)
    painter.save()
    painter.translate(pose.gaze[0], .016 + pose.nod)
    painter.rotate(pose.tilt)
    for x, height, brow in zip((-.206, .206), pose.eyes, pose.brows):
        if pose.cheeks > 0.:
            cheek = QPointF(x * 1.47, .034)
            blush = QColor(pose.ink)
            blush.setAlphaF(pose.cheeks * .52)
            halo = QRadialGradient(cheek, .098)
            halo.setColorAt(0, blush)
            blush.setAlpha(0)
            halo.setColorAt(1, blush)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(cheek, .098, .054)
        _eye(painter, x, height, brow, pose)
    _mouth(painter, pose)
    painter.restore()

    if pose.indicator:
        thinking = pose.indicator == "THINKING"
        points = ((.37, -.23), (.44, -.32), (.53, -.39)) if thinking else (
            (-.077, .332), (0., .332), (.077, .332))
        painter.setPen(Qt.PenStyle.NoPen)
        for index, (x, y) in enumerate(points):
            light = QColor(pose.ink)
            light.setAlphaF(.62 if still else .55 + .34 * math.sin(beat * 5. - index * 1.55))
            painter.setBrush(light)
            size = .014 + .004 * index if thinking else .016
            painter.drawEllipse(QPointF(x, y), size, size)
