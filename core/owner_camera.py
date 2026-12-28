"""Local one-to-one camera comparison after owner credential verification."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import threading
import time


class OwnerCameraError(RuntimeError):
    """A user-facing camera check failure."""


# OpenCV Zoo Git LFS sizes and SHA-256 values. Only the model files are fetched.
_ZOO = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
_MODELS = (
    ("face_detection_yunet/face_detection_yunet_2023mar.onnx", 232589,
     "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    ("face_recognition_sface/face_recognition_sface_2021dec.onnx", 38696353,
     "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
)
_MATCH_SCORE = 0.42
_MATCH_FRAMES = 3


def _model_paths(cancelled: threading.Event, *, download: bool) -> list[str]:
    if sys.platform == "darwin":
        cache = Path.home() / "Library" / "Caches" / "Zorvex" / "owner-camera"
    else:
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "zorvex" / "owner-camera"
    paths = []
    for relative, size, checksum in _MODELS:
        if cancelled.is_set():
            raise OwnerCameraError("Camera check cancelled.")
        path = cache / Path(relative).name
        if path.is_file() and path.stat().st_size == size:
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == checksum:
                    paths.append(str(path))
                    continue
        if not download:
            raise OwnerCameraError("Camera verification files are missing. Restore them or disable the camera check locally.")

        import httpx

        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = None
        try:
            with NamedTemporaryFile(dir=cache, delete=False) as stream:
                temp = Path(stream.name)
                with httpx.stream("GET", _ZOO + relative, follow_redirects=True, timeout=10) as response:
                    response.raise_for_status()
                    digest = hashlib.sha256()
                    length = 0
                    deadline = time.monotonic() + 35
                    for chunk in response.iter_bytes(chunk_size=65536):
                        length += len(chunk)
                        if cancelled.is_set():
                            raise OwnerCameraError("Camera check cancelled.")
                        if length > size or time.monotonic() > deadline:
                            raise OwnerCameraError("Could not download the camera verification model.")
                        digest.update(chunk)
                        stream.write(chunk)
                if length != size or digest.hexdigest() != checksum:
                    raise OwnerCameraError("The camera verification model failed its integrity check.")
            temp.replace(path)
        except httpx.HTTPError as exc:
            raise OwnerCameraError("Could not download the camera verification model. Try setup again.") from exc
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        paths.append(str(path))
    return paths


def _face_feature(image, detector, recognizer, cv2):
    height, width = image.shape[:2]
    if max(height, width) > 640:
        scale = 640 / max(height, width)
        image = cv2.resize(image, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
        height, width = image.shape[:2]
    detector.setInputSize((width, height))
    _, faces = detector.detect(image)
    if faces is None or len(faces) != 1 or min(faces[0][2:4]) < 60:
        return None
    return recognizer.feature(recognizer.alignCrop(image, faces[0]))


def _open_camera(cv2, cancelled: threading.Event, *, setup: bool):
    if sys.platform == "darwin":
        from core.macos_permissions import _camera_status

        status = _camera_status(request=setup)
        deadline = time.monotonic() + 40
        while setup and status == "pending" and time.monotonic() < deadline and not cancelled.wait(0.15):
            status = _camera_status()
        if status != "authorized" or cancelled.is_set():
            raise OwnerCameraError("Allow Zorvex to use the camera in macOS Privacy & Security, then try again.")
        return cv2.VideoCapture(0, cv2.CAP_AVFOUNDATION)
    return cv2.VideoCapture(0)


def verify_owner_camera(portrait: bytes, cancelled: threading.Event, *, setup: bool = False) -> None:
    """Compare fresh camera frames locally. Only the pass/fail outcome leaves this function."""
    try:
        import cv2
        import numpy as np

        detector_path, recognizer_path = _model_paths(cancelled, download=setup)
        detector = cv2.FaceDetectorYN.create(detector_path, "", (320, 320), 0.85, 0.3, 10)
        recognizer = cv2.FaceRecognizerSF.create(recognizer_path, "")
        image = cv2.imdecode(np.frombuffer(portrait, dtype=np.uint8), cv2.IMREAD_COLOR)
        reference = _face_feature(image, detector, recognizer, cv2) if image is not None else None
        if reference is None:
            raise OwnerCameraError("Choose an owner photo with one clear, forward-facing face.")
        camera = _open_camera(cv2, cancelled, setup=setup)
        try:
            if not camera.isOpened():
                raise OwnerCameraError("Could not open the camera. Close other camera apps and try again.")
            matches = 0
            deadline = time.monotonic() + 7
            while time.monotonic() < deadline and not cancelled.is_set():
                available, frame = camera.read()
                feature = _face_feature(frame, detector, recognizer, cv2) if available and frame is not None else None
                matched = feature is not None and recognizer.match(reference, feature, cv2.FaceRecognizerSF_FR_COSINE) >= _MATCH_SCORE
                matches = matches + 1 if matched else 0
                if matches >= _MATCH_FRAMES and not cancelled.is_set():
                    return
                cancelled.wait(0.10)
        finally:
            camera.release()
    except OwnerCameraError:
        raise
    except Exception as exc:
        raise OwnerCameraError("Camera verification is unavailable. Check your camera and try again.") from exc
    if cancelled.is_set():
        raise OwnerCameraError("Camera check cancelled.")
    raise OwnerCameraError("Camera match failed. Face the camera in good lighting with only one person in frame.")
