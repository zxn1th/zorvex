"""Voice Matrix visualization and bounded audio telemetry for the native HUD."""
from __future__ import annotations

import math
import time
from collections import deque
from threading import Lock

import numpy as np
from PyQt6.QtCore import QEvent, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QImage, QPainter
from PyQt6.QtWidgets import QSizePolicy, QWidget

from core.interface_motion import reduce_motion
from core.particle_orb import orb_halo


MICROPHONE_INK = QColor("#9fe5cf")
PLAYBACK_INK = QColor("#f6d6a2")
_IDLE_INK = QColor("#ababab")
_TRACK_INK = QColor("#262626")
_MAX_MOTION_STEP = .12


def _unit_level(level: float) -> float | None:
    try:
        value = float(level)
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0.0, min(1.0, value)) if math.isfinite(value) else None


def _ease_level(previous: float, target: float, dt: float) -> float:
    tau = .027 if target > previous else .145
    level = previous + (target - previous) * -math.expm1(-min(_MAX_MOTION_STEP, max(0., dt)) / tau)
    return level if level > .001 else 0.0


class VoiceSignal:
    """Share audio levels with the UI without enqueuing Qt events or copying PCM."""

    def __init__(self):
        self.capturing = False
        self._input = (0.0, 0.0)
        self._output = (0, deque(maxlen=64))
        self._reset_lock = Lock()

    def set_capture(self, enabled: bool) -> None:
        if self.capturing != enabled:
            self._input = (0.0, 0.0)
            self.capturing = enabled

    def set_microphone(self, level: float) -> None:
        value = _unit_level(level)
        if value is not None:
            self._input = (value, time.monotonic())

    def set_playback(self, level: float, at: float, duration: float, generation: int) -> None:
        value = _unit_level(level)
        current, blocks = self._output
        if generation == current and value is not None and math.isfinite(at) and 0 < duration < 1:
            blocks.append((at, at + duration, value))

    def reset_playback(self, generation: int | None = None) -> None:
        # Replace the whole mailbox so an in-flight append cannot revive the
        # canceled timeline, even if it was already holding its deque.
        with self._reset_lock:
            if generation is None:
                self._output = (self._output[0], deque(maxlen=64))
            elif generation > self._output[0]:
                self._output = (generation, deque(maxlen=64))

    def levels(self, now: float, playback_time: float) -> tuple[float, float]:
        level, stamp = self._input
        microphone = level if self.capturing and 0 <= now - stamp < .17 else 0.0
        # The audio worker may append while Qt is painting. Snapshot only the
        # small schedule, then choose the newest block at the speaker cursor.
        for start, end, value in reversed(self._output[1].copy()):
            if start <= playback_time:
                return microphone, value if playback_time < end else 0.0
        return microphone, 0.0


class VoiceMotion:
    """Time-based easing shared by the large and compact views."""

    def __init__(self):
        self.phase = 0.0
        self.microphone = 0.0
        self.playback = 0.0

    def advance(self, dt: float, levels: tuple[float, float], *, animate: bool = True) -> None:
        microphone, playback = levels
        self.microphone = _ease_level(self.microphone, microphone, dt)
        self.playback = _ease_level(self.playback, playback, dt)
        if animate:
            speed = .33 + .38 * self.microphone + .59 * self.playback
            self.phase += min(_MAX_MOTION_STEP, max(0., dt)) * speed

    def clear_levels(self) -> None:
        self.microphone = self.playback = 0.0


_MATRIX_LIGHT = np.linspace(0.0, 1.0, 256)
_MATRIX_ALPHA = np.rint(255 * _MATRIX_LIGHT ** .73).astype(np.uint32)
_MATRIX_SILVER = np.rint((128 + 119 * _MATRIX_LIGHT ** .66) * (_MATRIX_ALPHA / 255)).astype(np.uint32)
_MATRIX_COLORS = (_MATRIX_ALPHA << 24) | (_MATRIX_SILVER * 0x010101)


# The control points describe the matrix's initial view. Positive light values
# mark the near, dotted strands and negative values mark defocused far strands.
_MATRIX_TRAILS = (
    ((-.86, -.41, .79), (-.74, -.62, .58), (-.71, -.73, .38), (-.74, -.53, .92),
     (-.60, -.64, .91), (-.35, -.79, .68), (-.12, -.83, .59), (.14, -.77, .65),
     (.34, -.58, .60), (.44, -.34, .65), (.47, -.07, .76), (.43, -.018, .94),
     (.31, -.10, -.38), (.08, -.14, -.25), (-.17, -.07, -.18), (-.33, .16, -.20),
     (-.36, .45, -.14), (-.24, .68, -.15), (.04, .78, -.16), (.33, .69, -.18),
     (.60, .54, -.22), (.79, .30, .82)),
    ((-.88, -.46, .48), (-.90, -.22, .53), (-.86, -.07, .58), (-.72, .04, .62),
     (-.57, .015, .77), (-.46, -.10, .91), (-.42, -.27, .94), (-.40, -.43, .92),
     (-.28, -.59, .77), (-.09, -.67, .65), (.10, -.64, .63), (.25, -.50, .60),
     (.33, -.32, .59), (.34, -.07, .60), (.27, .18, .59), (.13, .42, .64),
     (-.09, .61, .62), (-.32, .68, .62), (-.47, .63, .68), (-.55, .48, .91)),
    ((-.92, .01, .30), (-.85, .14, .54), (-.72, .22, .59), (-.52, .27, .63),
     (-.32, .25, .66), (-.13, .15, .67), (.034, -.025, .89), (.08, -.066, .97),
     (.109, -.04, .95), (.107, .13, .89), (.036, .29, .69), (-.043, .38, .79),
     (-.059, .47, -.38), (.019, .57, -.27), (.18, .66, -.19), (.38, .66, -.20),
     (.57, .55, -.20), (.74, .37, .57), (.82, .25, .74)),
    ((.50, -.72, -.13), (.67, -.54, -.12), (.79, -.34, .99)),
    ((.57, -.58, -.10), (.69, -.40, -.21), (.73, -.23, -.21), (.75, -.037, -.23),
     (.74, .095, .93), (.68, -.20, -.26), (.62, -.31, .89), (.59, -.19, .92),
     (.58, .04, .65), (.52, .25, .55), (.37, .42, -.34), (.25, .35, -.37),
     (.22, .12, -.45), (.16, .04, -.32), (.076, .006, -.32), (-.065, .02, -.26),
     (-.20, .18, -.21), (-.24, .40, -.19), (-.16, .60, -.14), (.05, .70, -.14),
     (.27, .67, -.14), (.50, .52, -.18), (.65, .30, .51), (.68, .07, .61),
     (.67, -.14, .54), (.63, -.28, .70)),
    ((-.67, .63, -.13), (-.57, .78, -.18), (-.43, .84, -.18), (-.25, .80, -.16),
     (-.13, .70, -.14), (-.12, .58, -.14), (-.22, .39, -.19), (-.35, .22, .91)),
    ((-.57, .48, .85), (-.52, .65, -.28), (-.40, .78, -.16), (-.19, .89, -.13),
     (.07, .91, -.16), (.36, .82, -.17), (.58, .65, -.19), (.76, .45, -.17)),
)


def _matrix_trail(anchors):
    """Sample a smooth spatial trail from the reference silhouette."""
    controls = np.asarray(anchors, dtype=np.float32)
    padded = np.vstack((controls[0], controls, controls[-1]))
    progress = np.linspace(0, 1, 24, endpoint=False, dtype=np.float32).reshape(-1, 1)
    pieces = []
    for left, start, stop, right in zip(padded, padded[1:], padded[2:], padded[3:]):
        xy = .5 * (2 * start[:2] + (stop[:2] - left[:2]) * progress +
                   (2 * left[:2] - 5 * start[:2] + 4 * stop[:2] - right[:2]) * progress**2 +
                   (-left[:2] + 3 * start[:2] - 3 * stop[:2] + right[:2]) * progress**3)
        light = start[2] + (stop[2] - start[2]) * progress
        pieces.append(np.hstack((xy, light)))
    x, y, light = np.vstack((*pieces, controls[-1])).T
    # Bend the path back through the globe as it moves out of focus.
    depth = np.sqrt(np.maximum(.009, 1 - x * x - y * y)) * np.tanh(light * 4.8) * .94
    perspective = 1 + depth * .105
    points = np.column_stack((x / perspective, y / perspective, depth))
    distance = np.empty(len(x), dtype=np.float32)
    distance[0] = 0
    np.cumsum(np.hypot(np.diff(x), np.diff(y)), out=distance[1:])
    return points, light, distance


def _blur_particle_layer(layer: np.ndarray, horizontal: np.ndarray, sigma: float) -> None:
    """Apply a small separable Gaussian in place using shared scratch space."""
    center, adjacent = 1.0, math.exp(-.5 / sigma**2)
    outer = adjacent**4 if sigma >= .52 else 0.0
    total = center + 2 * (adjacent + outer)
    center, adjacent, outer = center / total, adjacent / total, outer / total
    np.multiply(layer, center, out=horizontal)
    horizontal[:, 1:] += adjacent * layer[:, :-1]
    horizontal[:, :-1] += adjacent * layer[:, 1:]
    if outer:
        horizontal[:, 2:] += outer * layer[:, :-2]
        horizontal[:, :-2] += outer * layer[:, 2:]
    np.multiply(horizontal, center, out=layer)
    layer[1:, :] += adjacent * horizontal[:-1, :]
    layer[:-1, :] += adjacent * horizontal[1:, :]
    if outer:
        layer[2:, :] += outer * horizontal[:-2, :]
        layer[:-2, :] += outer * horizontal[2:, :]


class _MatrixOrb:
    """A rotating particle sphere with luminous traces that move through it."""

    def __init__(self):
        rng = np.random.default_rng(19)
        # Shift neighboring spherical latitude rings around a common axis. The
        # axial twist gives the projected dots the swept rows of the reference.
        latitude_count, longitude_count = 50, 68
        z = np.repeat(np.linspace(-.98, .98, latitude_count, dtype=np.float32), longitude_count)
        turn = np.tile(
            np.linspace(0., math.tau, longitude_count, endpoint=False, dtype=np.float32),
            latitude_count,
        )
        turn += 2.65 * z + .28 * np.sin(6.0 * z)
        r = np.sqrt(1 - z * z)
        ripple = 1 + .0039 * rng.standard_normal(len(z), dtype=np.float32)
        self._shell = np.column_stack((r * np.cos(turn), r * np.sin(turn), z)) * ripple[:, None]
        self._twinkle = rng.uniform(.67, 1.22, len(z)).astype(np.float32)
        self._trails = tuple(map(_matrix_trail, _MATRIX_TRAILS))
        self._trace_size = 0
        self._trace_samples = ()
        self._image_key = None
        self._image = None

    def clear_frame(self):
        self._image_key = None
        self._image = None
        self._trace_size = 0
        self._trace_samples = ()

    @staticmethod
    def _project(points, yaw: float, pitch: float, roll: float, twist: float):
        x, y, z = points.T
        cy, sy = math.cos(yaw), math.sin(yaw)
        cp, sp = math.cos(pitch), math.sin(pitch)
        rx, depth = x * cy + z * sy, z * cy - x * sy
        ry, depth = y * cp - depth * sp, y * sp + depth * cp
        angle = roll + depth * twist
        cr, sr = np.cos(angle), np.sin(angle)
        magnification = 1 + depth * .105
        return (rx * cr - ry * sr) * magnification, (rx * sr + ry * cr) * magnification, depth

    def paint(self, painter: QPainter, cx: float, cy: float, radius: float,
              motion: VoiceMotion) -> None:
        if radius <= 0.0:
            return
        microphone, playback = motion.microphone, motion.playback
        energy = max(microphone, playback)
        diameter = radius * 2.13
        density = painter.device().devicePixelRatioF()
        side = max(12, min(232, math.ceil(diameter * density)))
        side = (side + 3) & ~3
        image_key = side, motion.phase, microphone, playback
        if self._image_key != image_key:
            if self._image is None or self._image.width() != side:
                self._image = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
            target = self._image.bits()
            target.setsize(self._image.sizeInBytes())
            raster = np.frombuffer(target, dtype=np.uint32).reshape(side, side)
            np.take(_MATRIX_COLORS, self._render(side, motion), out=raster, mode="clip")
            self._image_key = image_key
        diameter *= 1 + energy * .025
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        opacity = painter.opacity()
        glow = radius * 1.05
        painter.setOpacity(opacity * .52)
        painter.drawImage(QRectF(cx - glow, cy - glow, glow * 2, glow * 2), orb_halo())
        painter.setOpacity(opacity)
        painter.drawImage(QRectF(cx - diameter / 2, cy - diameter / 2, diameter, diameter), self._image)

    def _render(self, side: int, motion: VoiceMotion) -> np.ndarray:
        phase = motion.phase
        mic, playback = motion.microphone, motion.playback
        yaw = .34 * math.sin(phase * 1.3)
        pitch = .23 * (math.sin(phase * .87 + .8) - math.sin(.8))
        roll = phase * .22
        twist = math.sin(phase * 1.7) * (.12 + mic * .14 + playback * .18)

        x, y, depth = self._project(self._shell, yaw + .54, pitch - .28, roll + .63,
                                    twist + .39 + .18 * math.sin(phase * .42))
        # The swept rows inside the globe are visible in low light. At the
        # limb the particles bunch up and catch the light in a bright rim.
        limb = np.exp(-((depth - .105) / .25) ** 2)
        near = np.clip((depth + .27) * 1.44, 0, 1)
        shade = .24 + .76 * np.clip((x + y + .56) * .82, 0, 1)
        light = (.026 + .158 * near * shade + .43 * limb + .59 * limb**2) * self._twinkle
        particle_scale = max(.75, side / 420)
        width = (.63 + .27 * limb) * particle_scale
        if self._trace_size != side:
            self._trace_samples = self._sample_trails(side)
            self._trace_size = side
        trace, brightness, trace_width = self._trace_samples
        tx, ty, tz = self._project(trace, yaw, pitch, roll, twist)
        trace_light = brightness * (.93 + .12 * tz + .10 * max(mic, playback))
        return self._rasterize(side, np.concatenate((x, tx)), np.concatenate((y, ty)),
                               np.concatenate((light, trace_light)), np.concatenate((width, trace_width)))

    def _sample_trails(self, side: int):
        pixels_per_unit = side * .465
        dot_width = max(.57, side * .0014)
        positions, brightnesses, widths = [], [], []
        for points, light, distance in self._trails:
            # Keep a dark, soft image of the far portion of each trace.
            # Along the near portion, dots overlap into luminous strokes at
            # the peaks and taper back into individually resolved particles.
            line_step = .87 / pixels_per_unit
            steps = np.arange(0, distance[-1], line_step)
            intensity = np.interp(steps, distance, light)
            soft = np.clip(-intensity * .40, 0., .14)
            sharp = np.clip((intensity - .66) * 2.6, 0., .69)
            dot_steps = np.arange(0, distance[-1], max(.0105, 2.35 / pixels_per_unit))
            dots = np.clip(np.interp(dot_steps, distance, light) * 1.33 - .10, 0, 1)
            for steps, brightness, width in ((steps, soft, dot_width * 1.55),
                                             (steps, sharp, dot_width * .96),
                                             (dot_steps, dots, dot_width)):
                shown = brightness > .006
                locations = steps[shown]
                positions.append(np.column_stack([np.interp(locations, distance, axis) for axis in points.T]))
                brightnesses.append(brightness[shown])
                widths.append(np.full(len(locations), width, dtype=np.float32))
        return (np.vstack(positions).astype(np.float32),
                np.concatenate(brightnesses).astype(np.float32), np.concatenate(widths))

    @staticmethod
    def _rasterize(side: int, x, y, brightness, width) -> np.ndarray:
        # Splat each particle into four neighboring pixels, then blur the
        # brightness layers at different widths. Both passes retain subpixel
        # motion while giving the front and rear particles distinct focus.
        px = (side - 1) / 2 + x * side * .465
        py = (side - 1) / 2 + y * side * .465
        np.clip(px, 0, side - 2, out=px)
        np.clip(py, 0, side - 2, out=py)
        ix, iy = px.astype(np.intp), py.astype(np.intp)
        dx, dy = px - ix.astype(np.float32), py - iy.astype(np.float32)
        index = iy * side + ix
        # The bilinear pass contributes part of the intended spot width.
        area = width**2
        sigma = np.sqrt(np.maximum(.04, area - .17))
        field = np.zeros((side, side), dtype=np.float32)
        horizontal = np.empty_like(field)
        for mask in (sigma < .50, (.50 <= sigma) & (sigma < .75), sigma >= .75):
            if not mask.any():
                continue
            base = index[mask]
            dx_layer, dy_layer = dx[mask], dy[mask]
            flux = brightness[mask] * (math.tau * area[mask])
            left, right = flux * (1 - dx_layer), flux * dx_layer
            indices = np.concatenate((base, base + 1, base + side, base + side + 1))
            weights = np.concatenate((left * (1 - dy_layer), right * (1 - dy_layer),
                                      left * dy_layer, right * dy_layer))
            layer = np.bincount(indices, weights, minlength=side * side).astype(np.float32)
            layer = layer.reshape(side, side)
            blur = float(sigma[mask].mean())
            if blur > .23:
                _blur_particle_layer(layer, horizontal, blur)
            field += layer
        field *= 255.
        return np.minimum(field, 255., out=field).astype(np.uint8)


class VoiceSphere(QWidget):
    """Animated Voice Matrix with separate microphone and speaker meters."""

    def __init__(self, parent=None, *, signal=None):
        super().__init__(parent)
        self.setMinimumSize(0, 96)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setToolTip("The Voice Matrix responds to microphone input and speaker playback.")
        self.setAccessibleName("Voice activity, microphone and speaker levels")
        self._signal = signal if signal is not None else VoiceSignal()
        self._motion = VoiceMotion()
        self._still_motion = VoiceMotion() if reduce_motion() else None
        self._orb = _MatrixOrb()
        self._capture_state = "waiting"
        self._muted = False
        self._last_step = time.monotonic()
        self._animation_window = None
        self._font = QFont("Menlo", 7)
        self._font.setStyleHint(QFont.StyleHint.Monospace)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(66)
        self._timer.timeout.connect(self._step)

    def sizeHint(self):
        return QSize(240, 250)

    def set_audio_level(self, level: float) -> None:
        """Publish an accepted microphone level from the audio worker."""
        self._signal.set_microphone(level)

    def set_capture_state(self, status: str, muted: bool = False) -> None:
        self._capture_state = str(status)
        self._muted = bool(muted)
        active = self._capture_state == "active" and not self._muted
        self._signal.set_capture(active)
        if not active:
            self._motion.microphone = 0.0
        self.update()

    def _visible(self):
        return self.isVisible() and not self.window().isMinimized()

    def _sync_animation(self):
        if self._visible():
            if not self._timer.isActive():
                self._last_step = time.monotonic()
                self._timer.start(33)
        else:
            self._pause()

    def _pause(self):
        self._timer.stop()
        self._orb.clear_frame()
        self._motion.clear_levels()

    def showEvent(self, event):
        super().showEvent(event)
        window = self.window()
        if window is not self._animation_window:
            if self._animation_window is not None:
                self._animation_window.removeEventFilter(self)
            self._animation_window = window
            if window is not self:
                window.installEventFilter(self)
        self._sync_animation()

    def hideEvent(self, event):
        self._pause()
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if watched is self._animation_window and event.type() in (
                QEvent.Type.WindowStateChange, QEvent.Type.Show, QEvent.Type.Hide):
            self._sync_animation()
        return super().eventFilter(watched, event)

    def _step(self):
        if not self._visible():
            self._sync_animation()
            return
        now = time.monotonic()
        levels = self._signal.levels(now, time.time())
        prior_levels = self._motion.microphone, self._motion.playback
        self._motion.advance(now - self._last_step, levels, animate=self._still_motion is None)
        self._last_step = now
        current_levels = self._motion.microphone, self._motion.playback
        active = max(*levels, *current_levels) > .02
        interval = 33 if active and self._still_motion is None else 66
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)
        if not self.visibleRegion().isEmpty():
            if self._still_motion is None:
                self.update()
            elif current_levels != prior_levels:
                self.update(0, self.height() - 29, self.width(), 29)

    def _geometry(self):
        width = self.width()
        height = max(1, self.height() - 28)
        return width / 2, height / 2, min(width * .444, height * .43)

    def paintEvent(self, event):
        if self.window().isMinimized():
            return
        motion = self._still_motion or self._motion
        with QPainter(self) as painter:
            painter.fillRect(event.rect(), Qt.GlobalColor.black)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if event.rect().top() < self.height() - 29:
                self._orb.paint(painter, *self._geometry(), motion)
            if event.rect().bottom() >= self.height() - 29:
                self._paint_meters(painter)

    def _paint_meters(self, painter: QPainter) -> None:
        microphone = self._motion.microphone
        playback = self._motion.playback
        width = max(1, (self.width() - 32) / 2)
        y = self.height() - 29
        capture_active = self._capture_state == "active" and not self._muted
        mic_label = f"MIC  {microphone:.0%}" if capture_active else (
            "MIC MUTED" if self._muted else f"MIC {self._capture_state.upper()}"
        )
        painter.setFont(self._font)
        for x, label, level, color in (
                (10, mic_label, microphone, MICROPHONE_INK),
                (22 + width, f"OUT  {playback:.0%}", playback, PLAYBACK_INK)):
            painter.setPen(color if level > .02 else _IDLE_INK)
            painter.drawText(QRectF(x, y, width, 18), Qt.AlignmentFlag.AlignLeft, label)
            painter.setPen(Qt.PenStyle.NoPen)
            bar = QRectF(x, y + 20, width, 3)
            painter.setBrush(_TRACK_INK)
            painter.drawRoundedRect(bar, 1.5, 1.5)
            if level > 0.0:
                bar.setWidth(width * level)
                painter.setBrush(color)
                painter.drawRoundedRect(bar, 1.5, 1.5)
