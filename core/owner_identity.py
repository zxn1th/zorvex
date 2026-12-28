"""Local-only display and management of Zenith's owner portrait."""
from __future__ import annotations

import io
from pathlib import Path

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)


def normalize_portrait(path: str) -> bytes:
    """Decode and resize a small still image, then discard its metadata."""
    from PIL import Image, ImageOps

    source = Path(path)
    if not source.is_file() or source.stat().st_size > 20 * 1024 * 1024:
        raise ValueError("Choose a still image smaller than 20 MB.")
    with Image.open(source, formats=("JPEG", "PNG", "WEBP")) as image:
        if image.width * image.height > 24_000_000 or getattr(image, "is_animated", False):
            raise ValueError("Choose a still image under 24 megapixels.")
        square = ImageOps.pad(
            ImageOps.exif_transpose(image).convert("RGB"),
            (384, 384), method=Image.Resampling.LANCZOS, color="#101722",
        )
    output = io.BytesIO()
    square.save(output, format="JPEG", quality=88, optimize=True)
    return output.getvalue()


def _round_portrait(image: bytes, side: int) -> QPixmap:
    source = QPixmap()
    if not source.loadFromData(image, "JPEG"):
        return source
    portrait = QPixmap(side, side)
    portrait.fill(Qt.GlobalColor.transparent)
    painter = QPainter(portrait)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing |
                           QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addEllipse(QRectF(0, 0, side, side))
    painter.setClipPath(clip)
    painter.drawPixmap(portrait.rect(), source)
    painter.end()
    return portrait


class OwnerIdentityButton(QPushButton):
    def __init__(self, auth, token, parent=None):
        super().__init__("Owner photo", parent)
        self._auth = auth
        self._token = token
        self.setToolTip("Manage the local owner photo")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self._open)

    def _open(self):
        try:
            image = self._auth.owner_portrait(self._token)
        except Exception:
            return
        dialog = QDialog(self.window())
        dialog.setWindowTitle("Owner photo")
        dialog.setMinimumWidth(360)
        dialog.setStyleSheet("""
            QDialog { background: #080808; }
            QLabel { color: #eeeeee; background: transparent; }
            QPushButton { background: #171717; color: #f5f5f5;
                border: 1px solid #404040; border-radius: 7px; padding: 8px; }
            QPushButton:hover, QPushButton:focus { background: #242424; border-color: #777777; }
            QPushButton:disabled { color: #777777; border-color: #282828; }
        """)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)
        picture = QLabel()
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        picture.setMinimumHeight(96)
        picture.setAccessibleName("Zenith's owner portrait")
        layout.addWidget(picture)
        status = QLabel()
        status.setWordWrap(True)
        status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(status)
        controls = QHBoxLayout()
        upload = QPushButton("Choose photo")
        remove = QPushButton("Remove")
        close = QPushButton("Done")
        close.clicked.connect(dialog.accept)
        for button in (upload, remove, close):
            controls.addWidget(button)
        layout.addLayout(controls)
        def render():
            if image:
                picture.setPixmap(_round_portrait(image, 96))
            else:
                picture.setText("No owner photo")
            remove.setEnabled(bool(image))

        def save(selected):
            nonlocal image
            try:
                new_image = normalize_portrait(selected) if selected else None
                self._auth.set_owner_portrait(self._token, new_image)
            except PermissionError:
                dialog.reject()
                return
            except (OSError, ValueError):
                status.setText("Choose a readable JPG, PNG, or WebP photo under 20 MB.")
                return
            except Exception:
                status.setText("Couldn't save the owner photo. Try again.")
                return
            image = new_image
            render()
            status.setText("Owner photo saved locally." if image else "Owner photo removed.")

        def choose():
            path, _ = QFileDialog.getOpenFileName(
                dialog, "Choose Zenith's photo", "",
                "Photo (*.jpg *.jpeg *.png *.webp)",
            )
            if path:
                save(path)

        upload.clicked.connect(choose)
        remove.clicked.connect(lambda: save(None))
        status.setText("Your portrait stays on this Mac.")
        render()
        dialog.exec()
        dialog.setParent(None)


class OwnerSessionLockButton(QPushButton):
    """Immediately revoke the trusted local session and close Zorvex."""

    def __init__(self, auth, token, parent=None):
        super().__init__("Lock session", parent)
        self._auth = auth
        self._token = token
        self.setToolTip("Revoke Zenith's trusted session and lock Zorvex")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self._lock)

    def _lock(self):
        try:
            self._auth.revoke(self._token)
        except Exception:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self.window(), "Zorvex could not lock",
                                "The owner session could not be revoked. Try again.")
            return
        app = QApplication.instance()
        if app is not None:
            app.quit()
