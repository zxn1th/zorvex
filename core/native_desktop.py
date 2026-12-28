"""Native desktop services, routed to the active operating-system adapter."""
from collections import deque
import platform
import threading
import time
import uuid

INPUT_LOCK = threading.RLock()
_SNAPSHOTS = {}
TTL = 90
_microphone_request_lock = threading.Lock()
_microphone_request = None


def frameworks():
    if platform.system() != 'Darwin':
        raise RuntimeError('Native accessibility control is currently available on macOS only')
    try:
        import ApplicationServices as ax
        import AppKit
        import Quartz
    except ImportError:
        raise RuntimeError('Install the macOS PyObjC ApplicationServices, Cocoa and Quartz frameworks') from None
    return ax, AppKit, Quartz


def accessibility_allowed():
    if platform.system() == 'Windows':
        from core.windows_desktop import permissions as windows_permissions
        return windows_permissions()['accessibility']
    ax, _, _ = frameworks()
    return bool(ax.AXIsProcessTrusted())


def screen_recording_allowed():
    if platform.system() == 'Windows':
        from core.windows_desktop import permissions as windows_permissions
        return windows_permissions()['screen_recording']
    _, _, quartz = frameworks()
    return bool(quartz.CGPreflightScreenCaptureAccess())


def permissions():
    if platform.system() == 'Windows':
        from core.windows_desktop import permissions as windows_permissions
        return windows_permissions()
    return {'accessibility': accessibility_allowed(),
            'screen_recording': screen_recording_allowed()}


def microphone_permission(request=False, timeout=15.0):
    """Check macOS microphone TCC state and optionally trigger its native prompt.

    Returns a small status string so callers can present actionable guidance
    without opening or recording from the microphone as part of the check.
    """
    global _microphone_request
    if platform.system() != 'Darwin':
        if platform.system() == 'Windows':
            from core.windows_desktop import microphone_permission as windows_microphone_permission
            return windows_microphone_permission(request=request, timeout=timeout)
        return 'unknown'
    try:
        import AVFoundation
        media = getattr(AVFoundation, 'AVMediaTypeAudio', 'soun')
        authorized = getattr(AVFoundation, 'AVAuthorizationStatusAuthorized', 3)
        denied = getattr(AVFoundation, 'AVAuthorizationStatusDenied', 2)
        restricted = getattr(AVFoundation, 'AVAuthorizationStatusRestricted', 1)
        undetermined = getattr(AVFoundation, 'AVAuthorizationStatusNotDetermined', 0)
        status = int(AVFoundation.AVCaptureDevice.authorizationStatusForMediaType_(media))
        terminal = {authorized: 'authorized', denied: 'denied', restricted: 'restricted'}
        if status in terminal:
            # Always re-read TCC: access can be revoked in System Settings.
            with _microphone_request_lock:
                _microphone_request = None
            return terminal[status]
        if status != undetermined:
            return 'unknown'
        with _microphone_request_lock:
            pending = _microphone_request
            start_request = request and pending is None
            if start_request:
                pending = {'completed': threading.Event(), 'granted': False}
                _microphone_request = pending
        if pending is None:
            return 'not_determined'
        if start_request:
            def permission_completed(granted):
                # Objective-C declares this block as void. A tuple-returning
                # lambda aborts the native process when PyObjC delivers it.
                pending['granted'] = bool(granted)
                pending['completed'].set()

            try:
                AVFoundation.AVCaptureDevice.requestAccessForMediaType_completionHandler_(
                    media, permission_completed)
            except Exception:
                with _microphone_request_lock:
                    if _microphone_request is pending:
                        _microphone_request = None
                raise
        # Read-only polling must preserve a prompt's pending state. Repeated
        # requests reuse the same callback instead of creating native prompts.
        if request:
            pending['completed'].wait(max(0.0, float(timeout)))
        if not pending['completed'].is_set():
            return 'pending'
        return 'authorized' if pending['granted'] else 'denied'
    except Exception:
        return 'unknown'


def request_permissions():
    """Ask macOS to show its permission prompts; the user still grants access."""
    if platform.system() == 'Windows':
        from core.windows_desktop import request_permissions as windows_request_permissions
        return windows_request_permissions()
    from core.macos_permissions import DESKTOP_PANES, request_permission

    requested = []
    guidance = []
    current = {}
    for kind in DESKTOP_PANES:
        reply = request_permission(kind)
        current[kind] = reply['state'] == 'authorized'
        if reply.get('prompt_requested'):
            requested.append(kind)
        if not current[kind]:
            guidance.append(reply['message'])
    current.update(prompts_requested=requested, guidance=guidance,
                   user_action_required=not all(current.values()))
    return current


def require_access():
    if platform.system() == 'Windows':
        from core.windows_desktop import _uia
        return None, _uia()
    ax, kit, _ = frameworks()
    if not ax.AXIsProcessTrusted():
        from core.macos_permissions import desktop_permission_guidance

        raise PermissionError(desktop_permission_guidance('accessibility'))
    return ax, kit


def apps():
    if platform.system() == 'Windows':
        from core.windows_desktop import apps as windows_apps
        return windows_apps()
    _, kit, _ = frameworks()
    return [{'pid': int(app.processIdentifier()), 'name': str(app.localizedName() or ''),
             'bundle_id': str(app.bundleIdentifier() or ''), 'active': bool(app.isActive())}
            for app in kit.NSWorkspace.sharedWorkspace().runningApplications()
            if app.activationPolicy() == 0 and not app.isTerminated()]


def front_pid():
    if platform.system() == 'Windows':
        from core.windows_desktop import front_pid as windows_front_pid
        return windows_front_pid()
    _, kit, _ = frameworks()
    app = kit.NSWorkspace.sharedWorkspace().frontmostApplication()
    return int(app.processIdentifier()) if app else None


def focus(pid):
    if platform.system() == 'Windows':
        from core.windows_desktop import focus as windows_focus
        return windows_focus(pid)
    _, kit = require_access()
    app = kit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
    if app is None or app.isTerminated():
        raise ValueError('That process is no longer running; list apps again')
    if not app.activateWithOptions_(kit.NSApplicationActivateIgnoringOtherApps):
        return False
    until = time.monotonic()+2
    while time.monotonic() < until:
        if front_pid() == int(pid):
            return True
        time.sleep(.05)
    return False


def attr(ax, element, name, default=None):
    error, value = ax.AXUIElementCopyAttributeValue(element, name, None)
    return value if error == 0 else default


def required_attr(ax, element, name):
    error, value = ax.AXUIElementCopyAttributeValue(element, name, None)
    if error != 0:
        raise RuntimeError(f'Cannot read {name} (accessibility error {error}); inspect the app again')
    return value


def actions(ax, element):
    error, values = ax.AXUIElementCopyActionNames(element, None)
    return list(values or []) if error == 0 else []


def secure(ax, element):
    return attr(ax, element, 'AXSubrole', '') == 'AXSecureTextField'


def identity(ax, element):
    return tuple(str(attr(ax, element, name, '')) for name in ('AXRole', 'AXSubrole', 'AXTitle', 'AXDescription', 'AXIdentifier'))


def inspect(pid=None):
    if platform.system() == 'Windows':
        from core.windows_desktop import inspect as windows_inspect
        return windows_inspect(pid)
    ax, kit = require_access()
    pid = int(pid or front_pid() or 0)
    if pid <= 0:
        raise ValueError('No foreground application was found')
    app = kit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is None or app.isTerminated():
        raise ValueError('Application has exited; list apps again')
    root = ax.AXUIElementCreateApplication(pid)
    ax.AXUIElementSetMessagingTimeout(root, .25)
    windows = required_attr(ax, root, 'AXWindows') or []
    roots = list(windows)
    menu = attr(ax, root, 'AXMenuBar')
    if menu is not None:
        roots.append(menu)
    now = time.monotonic()
    token = uuid.uuid4().hex[:16]
    nodes, handles = [], {}
    queue = deque((node, 0, None) for node in roots)
    visited = 0
    # Bound both traversal count and wall time; no recursive entire-contents calls.
    while queue and visited < 300 and time.monotonic()-now < 3:
        node, depth, parent_id = queue.popleft()
        visited += 1
        fingerprint = identity(ax, node)
        role, subrole, title, description, identifier = fingerprint
        if not role:
            continue
        key = f'{token}:{len(nodes)}'
        private = subrole == 'AXSecureTextField'
        row = {'element_id': key, 'parent_id': parent_id, 'role': role,
               'label': (title or description)[:180], 'enabled': attr(ax, node, 'AXEnabled', None),
               'actions': actions(ax, node)}
        value = None if private else attr(ax, node, 'AXValue')
        if isinstance(value, (str, int, float, bool)):
            row['value'] = str(value)[:300]
        if private:
            row['value'] = '[secure field]'
        nodes.append(row)
        handles[key] = (node, fingerprint)
        if depth < 12:
            children = attr(ax, node, 'AXChildren', []) or []
            remaining = max(0, 600-len(queue))
            queue.extend((child, depth+1, key) for child in list(children)[:remaining])
    for key, old in list(_SNAPSHOTS.items()):
        if now-old['created'] > TTL:
            _SNAPSHOTS.pop(key, None)
    while len(_SNAPSHOTS) >= 8:
        _SNAPSHOTS.pop(next(iter(_SNAPSHOTS)))
    _SNAPSHOTS[token] = {'created': now, 'pid': pid, 'app': app, 'root': root,
                         'focused_window': attr(ax, root, 'AXFocusedWindow'), 'handles': handles}
    return {'pid': pid, 'app': str(app.localizedName() or ''), 'snapshot': token,
            'expires_in_seconds': TTL, 'truncated': bool(queue), 'elements': nodes}


def target(element_id, mutate=False):
    if platform.system() == 'Windows':
        from core.windows_desktop import target as windows_target
        return windows_target(element_id, mutate=mutate)
    ax, _ = require_access()
    token = str(element_id).split(':', 1)[0]
    snap = _SNAPSHOTS.get(token)
    if snap is None or time.monotonic()-snap['created'] > TTL:
        raise ValueError('Snapshot expired or was consumed; inspect the app again')
    if snap['app'].isTerminated():
        raise ValueError('The inspected app has exited')
    item = snap['handles'].get(element_id)
    if item is None:
        raise ValueError('Unknown element ID; use an ID returned by inspect')
    node, fingerprint = item
    if identity(ax, node) != fingerprint:
        raise ValueError('The element changed; inspect again before acting')
    if secure(ax, node):
        raise ValueError('Secure text fields are not readable or writable through this tool')
    if mutate:
        if front_pid() != snap['pid']:
            raise ValueError('The target app is not frontmost; focus its PID and inspect again')
        current_window = attr(ax, snap['root'], 'AXFocusedWindow')
        if current_window != snap['focused_window']:
            raise ValueError('The focused window changed; inspect the new window before acting')
        if attr(ax, node, 'AXEnabled', True) == False:
            raise ValueError('That control is disabled')
    return ax, node, snap


def read(element_id):
    if platform.system() == 'Windows':
        from core.windows_desktop import read as windows_read
        return windows_read(element_id)
    ax, node, _ = target(element_id)
    value = required_attr(ax, node, 'AXValue')
    if not isinstance(value, (str, int, float, bool)):
        raise ValueError('This element has no readable scalar value')
    return str(value)[:12000]


def consume(snap):
    if platform.system() == 'Windows':
        from core.windows_desktop import consume as windows_consume
        return windows_consume(snap)
    # A click can submit a form or change the whole screen. Never replay its ID.
    for token, record in list(_SNAPSHOTS.items()):
        if record['pid'] == snap['pid']:
            _SNAPSHOTS.pop(token, None)


def press(element_id):
    if platform.system() == 'Windows':
        from core.windows_desktop import press as windows_press
        return windows_press(element_id)
    ax, node, snap = target(element_id, mutate=True)
    if 'AXPress' not in actions(ax, node):
        raise ValueError('This element does not support a native press; inspect its actions')
    consume(snap)
    error = ax.AXUIElementPerformAction(node, 'AXPress')
    # Even timeout may mean the action ran. Never automatically retry a press.
    return {'accepted': error == 0, 'error_code': int(error), 'verified': False,
            'next_step': 'Inspect again to verify the intended result. Do not blindly repeat the press.'}


def set_value(element_id, text):
    if platform.system() == 'Windows':
        from core.windows_desktop import set_value as windows_set_value
        return windows_set_value(element_id, text)
    ax, node, snap = target(element_id, mutate=True)
    if attr(ax, node, 'AXRole') not in ('AXTextField', 'AXTextArea', 'AXComboBox'):
        raise ValueError('set_value only edits text controls, not checkboxes or other control types')
    error, allowed = ax.AXUIElementIsAttributeSettable(node, 'AXValue', None)
    if error != 0 or not allowed:
        raise ValueError('The app does not allow native editing of this field')
    if len(text) > 50000:
        raise ValueError('Text exceeds the 50,000 character field-edit limit')
    consume(snap)
    error = ax.AXUIElementSetAttributeValue(node, 'AXValue', text)
    if error != 0:
        return False
    deadline = time.monotonic()+1.5
    while time.monotonic() < deadline:
        if attr(ax, node, 'AXValue') == text:
            return True
        time.sleep(.1)
    return False


def wait_for(pid, label, role='', timeout=5):
    if platform.system() == 'Windows':
        from core.windows_desktop import wait_for as windows_wait_for
        return windows_wait_for(pid, label, role=role, timeout=timeout)
    if not label.strip():
        raise ValueError('Provide the exact label to wait for')
    deadline = time.monotonic()+max(.1, min(float(timeout), 10))
    while True:
        snapshot = inspect(pid)
        found = [row for row in snapshot['elements'] if row['label'] == label and (not role or row['role'] == role)]
        if found:
            return {'matched': True, 'elements': found, 'pid': snapshot['pid']}
        if time.monotonic() >= deadline:
            return {'matched': False, 'reason': 'No exact matching label observed before timeout'}
        time.sleep(.2)


def window_action(element_id, operation, minimized=True):
    if platform.system() == 'Windows':
        from core.windows_desktop import window_action as windows_window_action
        return windows_window_action(element_id, operation, minimized=minimized)
    ax, node, snap = target(element_id, mutate=True)
    if attr(ax, node, 'AXRole') != 'AXWindow':
        raise ValueError('Choose an AXWindow element from inspect')
    if operation == 'raise_window':
        if 'AXRaise' not in actions(ax, node):
            raise ValueError('This window does not support raising')
        consume(snap)
        error = ax.AXUIElementPerformAction(node, 'AXRaise')
        check = lambda: attr(ax, snap['root'], 'AXFocusedWindow') == node
    else:
        error, allowed = ax.AXUIElementIsAttributeSettable(node, 'AXMinimized', None)
        if error != 0 or not allowed:
            raise ValueError('This window does not support minimizing/restoring')
        consume(snap)
        error = ax.AXUIElementSetAttributeValue(node, 'AXMinimized', bool(minimized))
        check = lambda: attr(ax, node, 'AXMinimized') == bool(minimized)
    if error != 0:
        return False
    deadline = time.monotonic()+1.5
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(.1)
    return False
