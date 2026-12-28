"""Targeted macOS consent requests. Status reads never capture or prompt."""
from __future__ import annotations

import platform
import subprocess
import threading
import time

from core import native_desktop
from core.launcher import native_host_bundle

AUTOMATION_TARGETS = {
    'automation_music': ('Music', 'com.apple.Music'),
    'automation_messages': ('Messages', 'com.apple.MobileSMS'),
}
SETTINGS = {
    'accessibility': 'Privacy_Accessibility',
    'screen_recording': 'Privacy_ScreenCapture',
    'microphone': 'Privacy_Microphone',
    'camera': 'Privacy_Camera',
    'automation': 'Privacy_Automation',
    'files': 'Privacy_FilesAndFolders',
    **dict.fromkeys(AUTOMATION_TARGETS, 'Privacy_Automation'),
}
_camera_lock = threading.Lock()
_camera_request = None
DESKTOP_PANES = {
    'accessibility': 'Accessibility',
    'screen_recording': 'Screen & System Audio Recording',
}


def settings_url(kind: str) -> str:
    """Only fixed privacy destinations are accepted, never arbitrary URLs."""
    return 'x-apple.systempreferences:com.apple.preference.security?' + SETTINGS[kind]


def desktop_permission_guidance(kind: str) -> str:
    if platform.system() == 'Windows':
        if kind == 'accessibility':
            return ('Windows UI Automation is unavailable. Run the Windows setup to install '
                    'the native desktop dependencies, then restart Zorvex.')
        if kind == 'screen_recording':
            return ('Windows screen capture is unavailable. Run the Windows setup to install '
                    'the screen capture dependency, then restart Zorvex.')
        raise KeyError(kind)
    pane = DESKTOP_PANES[kind]
    bundle = native_host_bundle()
    if bundle:
        return (f'Open System Settings → Privacy & Security → {pane} and turn on Zorvex ({bundle}). '
                'Use + to add the app if it is missing. If the switch is already on and access '
                'still fails, remove the Zorvex entry and add the app again. Quit and reopen Zorvex.')
    return (f'Open Zorvex.app from Finder, then use macOS access to grant {pane} '
            'to Zorvex. Quit and reopen the app after changing access.')


def _camera_status(request=False):
    global _camera_request
    import AVFoundation
    media = getattr(AVFoundation, 'AVMediaTypeVideo', 'vide')
    status = int(AVFoundation.AVCaptureDevice.authorizationStatusForMediaType_(media))
    terminal = {3: 'authorized', 2: 'denied', 1: 'restricted'}
    if status in terminal:
        with _camera_lock:
            _camera_request = None
        return terminal[status]
    if status != 0:
        return 'unknown'
    with _camera_lock:
        pending = _camera_request
        start = request and pending is None
        if start:
            pending = {'done': threading.Event(), 'granted': False}
            _camera_request = pending
    if pending is None:
        return 'not_determined'
    if start:
        def completed(granted):
            pending['granted'] = bool(granted)
            pending['done'].set()
        try:
            AVFoundation.AVCaptureDevice.requestAccessForMediaType_completionHandler_(media, completed)
        except Exception:
            with _camera_lock:
                if _camera_request is pending:
                    _camera_request = None
            raise
    if pending['done'].is_set():
        return 'authorized' if pending['granted'] else 'denied'
    return 'pending'


def _apple_event_access(bundle_id: str, *, ask: bool) -> str:
    """Check a local target with Apple's Apple Event Manager without sending an event."""
    import ctypes

    class AEDesc(ctypes.Structure):
        _fields_ = [('descriptorType', ctypes.c_uint32), ('dataHandle', ctypes.c_void_p)]

    library = ctypes.CDLL('/System/Library/Frameworks/CoreServices.framework/CoreServices')
    create = library.AECreateDesc
    create.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.c_long, ctypes.POINTER(AEDesc)]
    create.restype = ctypes.c_int16
    determine = library.AEDeterminePermissionToAutomateTarget
    determine.argtypes = [ctypes.POINTER(AEDesc), ctypes.c_uint32, ctypes.c_uint32, ctypes.c_bool]
    determine.restype = ctypes.c_int32
    dispose = library.AEDisposeDesc
    dispose.argtypes = [ctypes.POINTER(AEDesc)]
    dispose.restype = ctypes.c_int16
    target = AEDesc()
    address = bundle_id.encode('ascii')
    if create(int.from_bytes(b'bund', 'big'), address, len(address), ctypes.byref(target)) != 0:
        return 'unknown'
    try:
        wildcard = int.from_bytes(b'****', 'big')
        status = determine(ctypes.byref(target), wildcard, wildcard, ask)
    finally:
        dispose(ctypes.byref(target))
    return {0: 'authorized', -600: 'app_closed', -1743: 'denied',
            -1744: 'not_determined'}.get(status, 'unknown')


def _request_automation(kind: str) -> dict:
    app, bundle_id = AUTOMATION_TARGETS[kind]
    reply = {'state': 'unknown', 'open_settings': False, 'url': settings_url(kind)}
    if native_host_bundle() is None:
        return {**reply, 'state': 'launcher_required',
                'message': f'Open Zorvex.app from Finder to request {app} automation.'}
    try:
        state = _apple_event_access(bundle_id, ask=False)
        if state == 'app_closed':
            launch = subprocess.run(['/usr/bin/open', '-g', '-b', bundle_id],
                                    capture_output=True, timeout=5)
            if launch.returncode != 0:
                return {**reply, 'state': 'app_closed',
                        'message': f'Open {app}, then request access again.'}
            deadline = time.monotonic() + 3
            while state == 'app_closed' and time.monotonic() < deadline:
                time.sleep(0.1)
                state = _apple_event_access(bundle_id, ask=False)
        if state == 'not_determined':
            state = _apple_event_access(bundle_id, ask=True)
    except (OSError, subprocess.SubprocessError):
        state = 'unknown'
    if state == 'authorized':
        return {**reply, 'state': state, 'message': f'Zorvex can automate {app}.'}
    if state == 'app_closed':
        return {**reply, 'state': state, 'message': f'Open {app}, then request access again.'}
    return {**reply, 'state': state, 'open_settings': True,
            'message': f'Review Zorvex → {app} in System Settings → Privacy & Security → Automation.'}


def permission_status() -> dict[str, str]:
    """Return observable TCC states; unavailable checks are never called grants."""
    if platform.system() != 'Darwin':
        return {key: 'unsupported' for key in SETTINGS}
    result = {key: 'unknown' for key in SETTINGS}
    for kind, check in (
        ('accessibility', native_desktop.accessibility_allowed),
        ('screen_recording', native_desktop.screen_recording_allowed),
    ):
        try:
            result[kind] = 'authorized' if check() else 'not_granted'
        except Exception:
            pass
    try:
        result['microphone'] = native_desktop.microphone_permission(request=False)
    except Exception:
        pass
    try:
        result['camera'] = _camera_status()
    except Exception:
        pass
    result['automation'] = 'per_app'
    result['files'] = 'on_request'
    if native_host_bundle() is not None:
        for kind, (_, bundle_id) in AUTOMATION_TARGETS.items():
            try:
                result[kind] = _apple_event_access(bundle_id, ask=False)
            except (AttributeError, OSError):
                pass
    else:
        result.update(dict.fromkeys(AUTOMATION_TARGETS, 'launcher_required'))
    return result


def request_permission(kind: str) -> dict:
    """Request one permission after a user click; never retry a denied AV prompt.

    The caller opens the returned settings URL on Qt's main thread. Only macOS
    and the user can grant these permissions. No protected command is retried.
    """
    url = settings_url(kind)  # validate before touching any framework
    if platform.system() != 'Darwin':
        return {'state': 'unsupported', 'open_settings': False, 'url': url,
                'message': 'These controls are available on macOS.'}
    if kind in AUTOMATION_TARGETS:
        return _request_automation(kind)
    states = permission_status()
    state = states[kind]
    if state == 'authorized':
        return {'state': state, 'open_settings': False, 'url': url,
                'message': 'Access is already allowed.'}
    desktop_access = kind in DESKTOP_PANES
    if desktop_access and native_host_bundle() is None:
        return {'state': state, 'open_settings': False, 'url': url,
                'message': desktop_permission_guidance(kind)}
    if kind in ('automation', 'files') or state in ('denied', 'restricted', 'unknown'):
        return {'state': state, 'open_settings': True, 'url': url,
                'message': (desktop_permission_guidance(kind) if desktop_access else
                            'Review access in System Settings. macOS may require reopening Zorvex.')}
    prompt_requested = False
    try:
        if kind == 'microphone':
            state = native_desktop.microphone_permission(request=True, timeout=0)
        elif kind == 'camera':
            state = _camera_status(request=True)
        elif kind == 'accessibility':
            ax, _, _ = native_desktop.frameworks()
            state = ('authorized' if ax.AXIsProcessTrustedWithOptions(
                {ax.kAXTrustedCheckOptionPrompt: True}) else 'not_granted')
            prompt_requested = True
        elif kind == 'screen_recording':
            _, _, quartz = native_desktop.frameworks()
            state = 'authorized' if quartz.CGRequestScreenCaptureAccess() else 'not_granted'
            prompt_requested = True
    except Exception:
        state = 'unknown'
    open_settings = state in ('denied', 'restricted', 'unknown') or (
        kind == 'screen_recording' and state == 'not_granted')
    message = 'Approve the macOS request. If no prompt appears, use Open settings, then retry your command.'
    if state == 'authorized':
        message = 'Access is allowed.'
    elif desktop_access:
        message = desktop_permission_guidance(kind)
    return {'state': state, 'url': url, 'prompt_requested': prompt_requested,
            'open_settings': open_settings, 'message': message}
