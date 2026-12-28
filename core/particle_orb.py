"""Raster projection of the center HUD's animated 3D particle shell."""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QRadialGradient

_SHELL_SIZE = 384
_INTENSITY = np.linspace(0.0, 1.0, 256)


_PALETTE = {
    "idle": (127, 227),
    "listening": (155, 241),
    "thinking": (134, 234),
    "processing": (117, 222),
    "speaking": (179, 255),
    "sleeping": (72, 157),
    "offline": (90, 171),
    "muted": (104, 190),
}


def _tone_lut(low: int, high: int) -> np.ndarray:
    """Map luminance to premultiplied silver and leave room for the halo behind it."""
    opacity = np.sqrt(_INTENSITY)
    highlight = _INTENSITY ** .72
    silver = np.rint((low + (high - low) * highlight) * opacity).astype(np.uint32)
    alpha = np.rint(opacity * 255).astype(np.uint32)
    return (alpha << 24) | (silver * 0x010101)


_TONE_LUTS = {tone: _tone_lut(*colors) for tone, colors in _PALETTE.items()}


@lru_cache(maxsize=128)
def _voice_palette(tone: str, microphone: int, playback: int) -> np.ndarray:
    neutral = _TONE_LUTS[tone]
    if not microphone and not playback:
        return neutral
    # Tint the body of the shell while keeping the brightest glints silver.
    # Matching the mint input and amber output meters makes turn-taking visible.
    midtones = 1.0 - .55 * _INTENSITY
    silver = neutral & 255
    mic, speaker = microphone / 16, playback / 16
    red = np.rint(silver * (1 - .44 * mic * midtones)).astype(np.uint32)
    green = np.rint(silver * (1 - .24 * speaker * midtones)).astype(np.uint32)
    blue = np.rint(silver * (1 - (.15 * mic + .53 * speaker) * midtones)).astype(np.uint32)
    return (neutral & 0xff000000) | (red << 16) | (green << 8) | blue


@lru_cache(maxsize=1)
def orb_halo() -> QImage:
    """Share one small neutral halo texture across the main and compact orbs."""
    size = 64
    center = size / 2
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    gradient = QRadialGradient(center, center, center, center * .82, center * .79)
    for position, opacity in ((0., 30), (.57, 12), (.80, 4), (1., 0)):
        gradient.setColorAt(position, QColor(255, 255, 255, opacity))
    with QPainter(image) as painter:
        painter.fillRect(image.rect(), gradient)
    return image


class ParticleOrb:
    """A lit, audio-reactive 3D particle shell."""

    def __init__(self):
        # Keep the samples on continuous rows so the individual dots form a
        # fine mesh even as the folds travel across the surface.
        angles, depths = [], []
        for depth in np.linspace(-.997, .997, 70, dtype=np.float32):
            count = max(8, round(144 * math.sqrt(1.0 - depth ** 2)))
            angles.append(np.arange(count, dtype=np.float32) * (math.tau / count) + .60 * depth)
            depths.append(np.full(count, depth, dtype=np.float32))
        angle = np.concatenate(angles)
        self._z = np.concatenate(depths)
        self._ring = np.sqrt(1.0 - self._z ** 2)
        self._fold = 6.0 * angle + 10.0 * self._z
        self._ripple = 4.0 * angle - 8.0 * self._z
        self._swirl = angle + .48 * self._z
        self._twist = 2.0 * angle + 3.5 * self._z
        interior = np.random.default_rng(9).random(self._z.size, dtype=np.float32) < .12
        self._ambient = interior.astype(np.float32) * .05
        self._shell_key = None
        self._shell_frame = None
        self._shell_pixels = None

    def clear_frame(self) -> None:
        self._shell_key = None
        self._shell_frame = None
        self._shell_pixels = None

    def paint(self, painter: QPainter, cx: float, cy: float, radius: float,
              phase: float, microphone: float, playback: float, *, state: str = "INITIALISING",
              muted: bool = False, speaking: bool = False, reduced_motion: bool = False) -> None:
        if radius <= 0:
            return
        microphone = 0.0 if muted else microphone
        tone = state.lower()
        if speaking:
            tone = "speaking"
        elif muted and tone in {"idle", "listening", "connecting"}:
            tone = "muted"
        if tone not in _PALETTE:
            tone = "idle"
        if reduced_motion:
            phase = microphone = playback = 0.0
        diameter = radius * 2.16 * (1.0 + .018 * microphone + .031 * playback)
        density = painter.device().devicePixelRatioF()
        side = max(16, min(_SHELL_SIZE, math.ceil(radius * 2.16 * density)))
        # Scanlines in a QImage need four-byte alignment.
        side = (side + 3) & ~3
        shell_key = (side, phase, microphone, playback, tone)
        if self._shell_key != shell_key:
            palette = _voice_palette(tone, round(16 * microphone), round(16 * playback))
            pixels = palette[self._render(side, phase, microphone, playback)]
            self._shell_frame = QImage(
                pixels.data, side, side, side * 4, QImage.Format.Format_ARGB32_Premultiplied,
            )
            # The raster engine reads the NumPy buffer directly during paint.
            self._shell_pixels = pixels
            self._shell_key = shell_key
        low, _ = _PALETTE[tone]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        opacity = painter.opacity()
        glow = radius * 1.38
        pulse = 1.0 + .08 * math.sin(phase * 1.3) + .10 * microphone + .17 * playback
        painter.setOpacity(opacity * low / 255 * pulse)
        painter.drawImage(QRectF(cx - glow, cy - glow, glow * 2, glow * 2), orb_halo())
        painter.setOpacity(opacity)
        painter.drawImage(QRectF(cx - diameter / 2, cy - diameter / 2, diameter, diameter),
                          self._shell_frame)
        painter.restore()

    def _render(self, side: int, phase: float, microphone: float, playback: float) -> np.ndarray:
        energy = .38 * microphone + .62 * playback
        fold = np.sin(self._fold + phase * 3.15)
        swell = np.sin(self._ripple - phase * 1.52)
        twist = np.sin(self._twist + phase * 1.18)
        swirl = self._swirl + .23 * twist + .075 * fold
        radius = 1.0 + (.027 + .026 * energy) * fold + .018 * swell + .016 * fold * twist
        ring = radius * self._ring
        x, y, depth = ring * np.cos(swirl), ring * np.sin(swirl), radius * self._z

        # Tilt around two real 3D axes. The nearly circular silhouette remains
        # in place while its near and far folds move through one another.
        pitch = .36 + .27 * math.sin(phase * .61)
        cp, sp = math.cos(pitch), math.sin(pitch)
        y, depth = y * cp - depth * sp, y * sp + depth * cp
        yaw = -.26 + .23 * math.sin(phase * .48)
        cy, sy = math.cos(yaw), math.sin(yaw)
        x, depth = x * cy + depth * sy, depth * cy - x * sy

        distance = np.abs(depth)
        rim = np.exp(-14.0 * distance * np.sqrt(distance))
        near = np.clip(.46 + .61 * depth, 0.0, 1.0)
        # Lift the front-facing wave crests with two unequal soft lights.
        # Light follows the surface deformation, so it rolls with the mesh.
        crest = .5 + .5 * fold
        crest = crest * crest * crest * (.74 + .26 * swell)
        light_shift = .14 * math.sin(phase * .76)
        key_light = np.clip((-.42 + light_shift) * x - .56 * y + .71 * depth, 0.0, 1.0)
        fill_light = np.clip(.60 * x + .26 * y + .42 * depth, 0.0, 1.0)
        sweep_center = .32 * math.sin(phase * .91)
        sweep = np.maximum(0., 1. - 1.7 * np.abs(y + .41 * x + .18 * twist + sweep_center))
        crest_light = .57 + 1.04 * key_light + .32 * fill_light + (.64 + .52 * energy) * sweep
        fill_glint = .42 * fill_light * fill_light * fill_light
        brightness = (self._ambient + rim * (.90 + .97 * key_light + .22 * crest)
                      + near * near * (.19 + .54 * key_light)
                      + near * (crest * crest_light + fill_glint))

        # The perspective lens enlarges points on the lit side. Bounds keep
        # all four pixels of the splat inside the buffer at small HUD sizes.
        scale = (side - 1) * .442 / (1 - .14 * depth)
        px = np.clip((side - 1) / 2 + x * scale, 0, side - 2)
        py = np.clip((side - 1) / 2 + y * scale, 0, side - 2)
        ix, iy = px.astype(np.intp), py.astype(np.intp)
        dx = px - ix.astype(np.float32)
        dy = py - iy.astype(np.float32)
        index = iy * side + ix
        # Bilinear splats retain the fine mesh as it crosses pixel boundaries.
        # Accumulating samples also makes the compressed edge light up naturally.
        indices = np.concatenate((index, index + 1, index + side, index + side + 1))
        left, right = brightness * (1 - dx), brightness * dx
        weights = np.concatenate((left * (1 - dy), right * (1 - dy), left * dy, right * dy))
        light = np.bincount(indices, weights, minlength=side * side)
        gain = 228.0 * min(1.0, (side / _SHELL_SIZE) ** 1.28) * (1 + .20 * energy)
        light *= gain
        return np.minimum(light, 255.0, out=light).astype(np.uint8)
