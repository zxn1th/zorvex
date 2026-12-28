"""Permission controls without native prompts, settings changes, or capture."""
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from core import macos_permissions as permissions


@pytest.fixture
def native(monkeypatch):
    calls = []
    status = {'ax': False, 'screen': False, 'mic': 'not_determined', 'camera': 0}
    ax = SimpleNamespace(
        AXIsProcessTrusted=lambda: status['ax'],
        kAXTrustedCheckOptionPrompt='prompt',
        AXIsProcessTrustedWithOptions=lambda options: calls.append(('ax', options)) or False)
    quartz = SimpleNamespace(
        CGPreflightScreenCaptureAccess=lambda: status['screen'],
        CGRequestScreenCaptureAccess=lambda: calls.append(('screen',)) or False)
    callbacks = []
    av = SimpleNamespace(AVMediaTypeVideo='vide', AVCaptureDevice=SimpleNamespace(
        authorizationStatusForMediaType_=lambda _: status['camera'],
        requestAccessForMediaType_completionHandler_=lambda media, callback: callbacks.append(callback)))
    monkeypatch.setattr(permissions.platform, 'system', lambda: 'Darwin')
    monkeypatch.setattr(permissions, 'native_host_bundle', lambda: Path('/Applications/Zorvex.app'))
    monkeypatch.setattr(permissions, '_apple_event_access', lambda *_args, **_kw: 'app_closed')
    monkeypatch.setattr(permissions.native_desktop, 'frameworks', lambda: (ax, None, quartz))
    def mic(request=False, timeout=15):
        if request:
            calls.append(('mic', timeout))
            return 'pending'
        return status['mic']
    monkeypatch.setattr(permissions.native_desktop, 'microphone_permission', mic)
    monkeypatch.setattr(permissions, '_camera_request', None)
    monkeypatch.setitem(sys.modules, 'AVFoundation', av)
    return status, calls, callbacks


def test_status_never_prompts_or_claims_global_app_and_file_access(native):
    states = permissions.permission_status()
    assert states['accessibility'] == 'not_granted'
    assert states['screen_recording'] == 'not_granted'
    assert states['microphone'] == states['camera'] == 'not_determined'
    assert states['automation'] == 'per_app' and states['files'] == 'on_request'
    assert native[1] == [] and native[2] == []


def test_each_request_only_touches_selected_permission(native):
    reply = permissions.request_permission('accessibility')
    assert native[1] == [('ax', {'prompt': True})]
    assert not reply['open_settings']
    native[1].clear()
    reply = permissions.request_permission('screen_recording')
    assert native[1] == [('screen',)]
    assert reply['open_settings']
    assert 'remove the Zorvex entry' in reply['message']
    native[1].clear()
    permissions.request_permission('microphone')
    assert native[1] == [('mic', 0)]


def test_terminal_launch_does_not_request_broader_desktop_access(native, monkeypatch):
    monkeypatch.setattr(permissions, 'native_host_bundle', lambda: None)
    for key in permissions.DESKTOP_PANES:
        reply = permissions.request_permission(key)
        assert reply['state'] == 'not_granted'
        assert not reply['open_settings']
        assert 'Open Zorvex.app from Finder' in reply['message']
    assert native[1] == []


def test_automation_only_opens_selected_app_and_checks_consent(native, monkeypatch):
    from unittest.mock import Mock, call

    access = Mock(side_effect=['app_closed', 'not_determined', 'authorized'])
    launch = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(permissions, '_apple_event_access', access)
    monkeypatch.setattr(permissions.subprocess, 'run', launch)
    reply = permissions.request_permission('automation_music')
    assert reply['state'] == 'authorized'
    launch.assert_called_once_with(['/usr/bin/open', '-g', '-b', 'com.apple.Music'],
                                   capture_output=True, timeout=5)
    assert access.call_args_list == [call('com.apple.Music', ask=False),
                                    call('com.apple.Music', ask=False),
                                    call('com.apple.Music', ask=True)]


def test_automation_denial_opens_settings_and_terminal_never_prompts(native, monkeypatch):
    from unittest.mock import Mock

    access = Mock(return_value='denied')
    monkeypatch.setattr(permissions, '_apple_event_access', access)
    reply = permissions.request_permission('automation_messages')
    assert reply['state'] == 'denied' and reply['open_settings']
    access.assert_called_once_with('com.apple.MobileSMS', ask=False)
    access.reset_mock()
    monkeypatch.setattr(permissions, 'native_host_bundle', lambda: None)
    assert permissions.request_permission('automation_messages')['state'] == 'launcher_required'
    access.assert_not_called()


def test_unavailable_screen_check_keeps_valid_accessibility_result(native, monkeypatch):
    native[0]['ax'] = True
    def unavailable():
        raise RuntimeError('Core Graphics is unavailable')
    monkeypatch.setattr(permissions.native_desktop, 'screen_recording_allowed', unavailable)
    states = permissions.permission_status()
    assert states['accessibility'] == 'authorized'
    assert states['screen_recording'] == 'unknown'


def test_denied_restricted_and_per_app_access_open_settings_without_prompt(native):
    status, calls, callbacks = native
    for value in ('denied', 'restricted'):
        status['mic'] = value
        reply = permissions.request_permission('microphone')
        assert reply['open_settings'] and reply['state'] == value
    for key in ('automation', 'files'):
        assert permissions.request_permission(key)['open_settings']
    assert calls == [] and callbacks == []
    with pytest.raises(KeyError):
        permissions.request_permission('https://example.invalid')


def test_camera_requests_share_one_void_completion_and_revocation_wins(native):
    status, calls, callbacks = native
    assert permissions.request_permission('camera')['state'] == 'pending'
    assert permissions.request_permission('camera')['state'] == 'pending'
    assert len(callbacks) == 1
    assert callbacks[0](True) is None
    assert permissions.permission_status()['camera'] == 'authorized'
    status['camera'] = 2
    assert permissions.permission_status()['camera'] == 'denied'
    assert permissions.request_permission('camera')['open_settings']
    assert len(callbacks) == 1


def test_dialog_async_checks_requests_and_close_are_safe():
    script = r'''
import threading
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from core import macos_permissions as permissions
from core.permission_dialog import PermissionDialog
app=QApplication([])
app.setQuitOnLastWindowClosed(False)
calls=[]
permissions.permission_status=lambda: {key: ('per_app' if key=='automation' else 'on_request' if key=='files' else 'not_determined') for key in permissions.SETTINGS}
permissions.request_permission=lambda key: calls.append(key) or {'state':'pending','open_settings':False,'message':'Approve prompt','url':permissions.settings_url(key)}
dialog=PermissionDialog();dialog.show()
for _ in range(50):
    QTest.qWait(10)
    if not dialog._busy: break
assert dialog._buttons['microphone'].isEnabled()
assert calls==[]
dialog._buttons['microphone'].click()
for _ in range(50):
    QTest.qWait(10)
    if not dialog._busy: break
assert calls==['microphone']
assert not dialog._buttons['microphone'].isEnabled()
opened=[]
dialog._open_settings=opened.append
dialog._buttons['files'].click()
assert opened==[permissions.settings_url('files')]
started=threading.Event(); release=threading.Event()
def slow_status():
    started.set();release.wait(2)
    return {key:'authorized' for key in permissions.SETTINGS}
permissions.permission_status=slow_status
dialog.refresh()
assert started.wait(1)
dialog.close();QTest.qWait(50)
release.set();QTest.qWait(100)
print('dialog survived delayed result after close')
'''
    result = subprocess.run([sys.executable, '-c', script],
        cwd=Path(__file__).resolve().parents[1], env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
        capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'survived delayed result' in result.stdout
