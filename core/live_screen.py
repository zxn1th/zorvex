"""Session-bound live screen input and optional work-session history.

Capture and provider delivery are separate adapters. One frame is in flight at
a time; permission loss, logout, Stop and connection closure discard pending
work. A socket send is transport evidence, not proof the model understood it.
"""
import asyncio
import io
import math
import platform
import time
from uuid import uuid4


def require_screen_permission():
    from core.macos_permissions import desktop_permission_guidance
    from core.native_desktop import permissions
    observed = permissions()
    if not isinstance(observed, dict) or observed.get('screen_recording') is not True:
        label = 'Screen Recording permission is required. ' if platform.system() == 'Darwin' else ''
        raise PermissionError(label + desktop_permission_guidance('screen_recording'))


def capture_frame(display=1):
    """Capture the selected physical display directly, without archived frames."""
    import mss
    from PIL import Image
    if type(display) is not int or display < 1:
        raise ValueError('Choose a physical display, starting at 1')
    require_screen_permission()
    with mss.mss() as source:
        if display >= len(source.monitors):
            raise ValueError('Selected display is unavailable')
        shot = source.grab(source.monitors[display])
        with Image.frombytes('RGB', shot.size, shot.rgb) as frame:
            frame.thumbnail((1280, 720))
            output = io.BytesIO()
            frame.save(output, format='JPEG', quality=70)
            return output.getvalue()


async def send_video(session, frame):
    """Gemini-compatible realtime video input; does not trigger a new text turn."""
    await session.send_realtime_input(video={'data': frame, 'mime_type': 'image/jpeg'})


def work_idle_seconds():
    """Read elapsed physical input time without collecting input events."""
    if platform.system() == 'Windows':
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [('cbSize', wintypes.UINT), ('dwTime', wintypes.DWORD)]

        user32 = ctypes.WinDLL('user32', use_last_error=True)
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
        user32.GetLastInputInfo.restype = wintypes.BOOL
        kernel32.GetTickCount.restype = wintypes.DWORD
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            raise RuntimeError('Windows activity state is unavailable')
        elapsed = ((int(kernel32.GetTickCount()) - int(info.dwTime)) & 0xFFFFFFFF) / 1000.0
        if not math.isfinite(elapsed) or elapsed < 0:
            raise RuntimeError('Windows activity state is unavailable')
        return elapsed
    if platform.system() != 'Darwin':
        raise RuntimeError(f'{platform.system() or "Unknown OS"} activity state is unavailable')
    from Quartz import (
        CGEventSourceSecondsSinceLastEventType, kCGAnyInputEventType, kCGEventSourceStateHIDSystemState,
    )
    seconds = float(CGEventSourceSecondsSinceLastEventType(
        kCGEventSourceStateHIDSystemState, kCGAnyInputEventType))
    if not math.isfinite(seconds) or seconds < 0:
        raise RuntimeError('macOS activity state is unavailable')
    return seconds


class LiveScreen:
    def __init__(self, authority, send, *, supported=False, capture=capture_frame,
                 permission=require_screen_permission, notify=None, active=lambda: True,
                 archive=None, idle_seconds=work_idle_seconds, idle_timeout=120):
        self.authority, self.send = authority, send
        self.supported = supported is True
        self.capture, self.permission = capture, permission
        self.notify, self.active = notify, active
        self.archive, self.idle_seconds, self.idle_timeout = archive, idle_seconds, idle_timeout
        self.enabled = False
        self.connection_id = uuid4().hex
        self.display = 1
        self.frames = 0
        self.last_sent = None
        self.state = 'off'
        self._generation = 0
        self._operation = None
        self._capture_task = None
        self._closed = False
        self._next_frame = 0
        self._changed = asyncio.Event()
        self._recording = None
        self.retention_days = None
        self.saved_frames = 0

    def _check(self):
        if self.authority is None:
            raise PermissionError('Authenticated owner required')
        self.authority.check(admin=True)

    @property
    def recording(self):
        return self._recording is not None

    def status(self):
        return {'state': self.state, 'enabled': self.enabled, 'display': self.display,
                'connection_id': self.connection_id,
                'frames_sent': self.frames, 'last_sent': self.last_sent,
                'latest_frame_age_seconds': None if self.last_sent is None else max(0, time.time()-self.last_sent),
                'recording': self.recording, 'saved_frames': self.saved_frames,
                'retention_days': self.retention_days,
                'supported': self.supported, 'maximum_fps': 1}

    def _publish(self, state):
        self.state = state
        if self.notify:
            self.notify(self.status())

    def start(self, display=1, *, retention_days=None):
        """Called from the local UI, never from model-supplied approval flags."""
        self._check()
        if self._closed:
            raise RuntimeError('This connection has closed; use the current session')
        if not self.supported:
            raise RuntimeError('This provider does not support continuous video input')
        if not self.active():
            raise RuntimeError('Wake Zorvex before starting screen sharing')
        if type(display) is not int or display < 1:
            raise ValueError('Choose a physical display, starting at 1')
        if self._capture_task is not None and not self._capture_task.done():
            raise RuntimeError('Previous native capture is still finishing; wait before restarting')
        if self.enabled:
            if self.display != display or self.retention_days != retention_days:
                raise RuntimeError('Stop live sharing before changing its display or recording mode')
            return
        self.permission()
        if retention_days is not None:
            if self.archive is None:
                raise RuntimeError('Local work recording is unavailable')
            if self.idle_seconds() >= self.idle_timeout:
                raise RuntimeError('Resume Mac activity before starting a work session')
            self._recording = self.archive.begin(retention_days)
        self._generation += 1
        self.display, self.enabled = display, True
        self.frames, self.last_sent = 0, None
        self.retention_days, self.saved_frames = retention_days, 0
        self._publish('starting')
        self._changed.set()

    def stop(self, state='off'):
        self.enabled = False
        self._generation += 1
        recording, self._recording = self._recording, None
        if recording is not None:
            recording.stop()
        if self._capture_task is not None and self._capture_task.done():
            self._capture_task = None
        if self._operation is not None and not self._operation.done():
            self._operation.cancel()
        self._publish(state)
        self._changed.set()

    def close(self):
        self._closed = True
        self.stop('disconnected')

    async def _frame(self, generation):
        self._check()
        self.permission()
        self._capture_task = asyncio.create_task(asyncio.to_thread(self.capture, self.display))
        # Cancelling a Python await cannot interrupt a native capture thread.
        # Keep its future until it finishes and never reuse its late pixels.
        def complete_capture(task):
            if not task.cancelled():
                task.exception()
            if task is self._capture_task:
                self._capture_task = None
        self._capture_task.add_done_callback(complete_capture)
        frame = await asyncio.shield(self._capture_task)
        if not self.enabled or generation != self._generation or not self.active():
            return
        if self._recording is not None and self.idle_seconds() >= self.idle_timeout:
            return
        self._check()
        self.permission()
        if not isinstance(frame, bytes) or not 0 < len(frame) <= 1024**2:
            raise ValueError('Screen frame is empty or too large')
        await self.send(frame)
        self._check()
        if self.enabled and generation == self._generation:
            self.frames += 1
            self.last_sent = time.time()
            recording = self._recording
            if recording is not None and self.active() and self.idle_seconds() < self.idle_timeout:
                self.permission()
                if await asyncio.to_thread(recording.save, frame):
                    if self.enabled and generation == self._generation:
                        self.saved_frames += 1
            if not self.enabled or generation != self._generation:
                return
            self._publish('sharing')

    async def run(self):
        try:
            while not self._closed:
                if not self.enabled:
                    await self._changed.wait()
                    self._changed.clear()
                    continue
                if not self.active():
                    self.stop('paused — assistant asleep')
                    continue
                delay = self._next_frame - time.monotonic()
                if delay > 0:
                    try:
                        await asyncio.wait_for(self._changed.wait(), timeout=delay)
                    except asyncio.TimeoutError:
                        pass
                    self._changed.clear()
                    continue
                if self._recording is not None:
                    try:
                        idle = self.idle_seconds()
                    except Exception:
                        self.stop('stopped — Mac activity unavailable')
                        continue
                    if idle >= self.idle_timeout:
                        self.stop('stopped — Mac idle')
                        continue
                generation = self._generation
                self._operation = asyncio.create_task(self.authority.run(
                    lambda: self._frame(generation), admin=True))
                try:
                    await asyncio.wait_for(self._operation, timeout=5)
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                except Exception as exc:
                    # SDK exceptions can include request bodies; do not log pixels/keys.
                    self.stop('stopped — ' + type(exc).__name__ + '; check permission, connection or storage')
                finally:
                    self._operation = None
                    # No bursts after a slow send. Gemini permits at most 1 FPS.
                    self._next_frame = time.monotonic() + 1
        finally:
            self.close()


class NativeLiveScreen:
    """Small bridge from the native UI callback to its current async session."""
    def _live_screen_request(self, enabled, display=1, retention_days=None, *, connection_id=None):
        loop = getattr(self, '_loop', None)
        if loop is None or loop.is_closed():
            self.ui.set_live_screen_status({'state': 'disconnected', 'enabled': False})
            return
        origin = getattr(self, '_live_screen', None)
        def apply():
            stream = getattr(self, '_live_screen', None)
            try:
                if stream is None or stream is not origin:
                    raise RuntimeError('Connection changed; enable sharing on the current session')
                if connection_id is not None and connection_id != stream.connection_id:
                    raise RuntimeError('Connection changed; use the current screen-sharing controls')
                if enabled is True:
                    stream.start(display, retention_days=retention_days)
                else:
                    stream.stop()
            except Exception as exc:
                status = stream.status() if stream else {'enabled': False, 'supported': False}
                self.ui.set_live_screen_status({**status, 'state': str(exc)})
        loop.call_soon_threadsafe(apply)
