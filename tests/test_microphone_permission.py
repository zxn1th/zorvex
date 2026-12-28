"""Native microphone authorization without prompting or opening real hardware."""
import types
import unittest
from unittest.mock import patch

from core import native_desktop


class MicrophonePermissionTests(unittest.TestCase):
    def setUp(self):
        self.status = 0
        self.callbacks = []
        self.framework = types.SimpleNamespace(
            AVMediaTypeAudio='soun',
            AVCaptureDevice=types.SimpleNamespace(
                authorizationStatusForMediaType_=lambda _: self.status,
                requestAccessForMediaType_completionHandler_=self._request))
        self.patches = [
            patch.object(native_desktop.platform, 'system', return_value='Darwin'),
            patch.object(native_desktop, '_microphone_request', None),
            patch.dict('sys.modules', {'AVFoundation': self.framework}),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()

    def _request(self, media, callback):
        self.assertEqual(media, 'soun')
        self.callbacks.append(callback)

    def test_native_completion_returns_none_for_both_decisions(self):
        for granted, expected in ((True, 'authorized'), (False, 'denied')):
            with self.subTest(granted=granted), patch.object(native_desktop, '_microphone_request', None):
                self.assertEqual(native_desktop.microphone_permission(True, timeout=0), 'pending')
                # PyObjC enforces the native void return; the previous tuple
                # callback would terminate the app outside Python's except.
                self.assertIsNone(self.callbacks[-1](granted))
                self.assertEqual(native_desktop.microphone_permission(), expected)

    def test_polling_and_repeat_requests_preserve_one_pending_prompt(self):
        self.assertEqual(native_desktop.microphone_permission(), 'not_determined')
        self.assertEqual(self.callbacks, [])
        self.assertEqual(native_desktop.microphone_permission(True, timeout=0), 'pending')
        self.assertEqual(native_desktop.microphone_permission(), 'pending')
        self.assertEqual(native_desktop.microphone_permission(True, timeout=0), 'pending')
        self.assertEqual(len(self.callbacks), 1)
        self.assertIsNone(self.callbacks[0](False))
        self.assertEqual(native_desktop.microphone_permission(), 'denied')

    def test_system_settings_revocation_overrides_completed_request(self):
        native_desktop.microphone_permission(True, timeout=0)
        self.callbacks[0](True)
        self.status = 2
        self.assertEqual(native_desktop.microphone_permission(), 'denied')
        self.assertIsNone(native_desktop._microphone_request)
        self.status = 3
        self.assertEqual(native_desktop.microphone_permission(), 'authorized')
        self.assertEqual(len(self.callbacks), 1)

    def test_failed_native_request_can_be_retried(self):
        self.framework.AVCaptureDevice.requestAccessForMediaType_completionHandler_ = (
            lambda *_: (_ for _ in ()).throw(RuntimeError('framework unavailable')))
        self.assertEqual(native_desktop.microphone_permission(True, timeout=0), 'unknown')
        self.assertIsNone(native_desktop._microphone_request)
        self.framework.AVCaptureDevice.requestAccessForMediaType_completionHandler_ = self._request
        self.assertEqual(native_desktop.microphone_permission(True, timeout=0), 'pending')
        self.assertEqual(len(self.callbacks), 1)

    def test_restricted_state_does_not_prompt(self):
        self.status = 1
        self.assertEqual(native_desktop.microphone_permission(True), 'restricted')
        self.assertEqual(self.callbacks, [])


if __name__ == '__main__':
    unittest.main()
