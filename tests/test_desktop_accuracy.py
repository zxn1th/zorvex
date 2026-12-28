import json
import time
import unittest
from unittest.mock import Mock, patch
from core import native_desktop as native, outcome
from core.action_loader import _validate
from actions import desktop_accessibility as desktop
from actions import computer_control as control


class NativeTests(unittest.TestCase):
    def setUp(self):
        native._SNAPSHOTS.clear()
        self.ax = Mock()
        self.node = object()
        self.window = object()
        self.attrs = {'AXRole': 'AXTextField', 'AXSubrole': '', 'AXTitle': 'Name',
                      'AXDescription': '', 'AXIdentifier': 'name', 'AXEnabled': True,
                      'AXValue': 'old', 'AXFocusedWindow': self.window}
        self.ax.AXUIElementCopyAttributeValue.side_effect = lambda node, key, unused: (0, self.attrs[key]) if key in self.attrs else (-1, None)
        self.ax.AXUIElementCopyActionNames.return_value = (0, ['AXPress'])
        self.ax.AXUIElementIsAttributeSettable.return_value = (0, True)
        self.ax.AXUIElementPerformAction.return_value = 0
        def set_value(node, key, value):
            self.attrs[key] = value
            return 0
        self.ax.AXUIElementSetAttributeValue.side_effect = set_value
        self.app = Mock()
        self.app.isTerminated.return_value = False
        self.snap = {'created': time.monotonic(), 'pid': 42, 'app': self.app, 'root': object(),
                     'focused_window': self.window, 'handles': {'snapshot:0': (self.node, native.identity(self.ax, self.node))}}
        native._SNAPSHOTS['snapshot'] = self.snap
        self.patches = [patch.object(native, 'require_access', return_value=(self.ax, Mock())),
                        patch.object(native, 'front_pid', return_value=42)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        native._SNAPSHOTS.clear()

    def test_unicode_set_readback_consumes_snapshot(self):
        self.assertTrue(native.set_value('snapshot:0', 'नमस्ते दुनिया 🌏'))
        self.assertEqual(self.attrs['AXValue'], 'नमस्ते दुनिया 🌏')
        with self.assertRaisesRegex(ValueError, 'expired or was consumed'):
            native.set_value('snapshot:0', 'repeat')

    def test_wrong_foreground_never_writes(self):
        with patch.object(native, 'front_pid', return_value=99):
            with self.assertRaisesRegex(ValueError, 'not frontmost'):
                native.set_value('snapshot:0', 'oops')
        self.ax.AXUIElementSetAttributeValue.assert_not_called()

    def test_window_change_rejected(self):
        self.attrs['AXFocusedWindow'] = object()
        with self.assertRaisesRegex(ValueError, 'window changed'):
            native.press('snapshot:0')
        self.ax.AXUIElementPerformAction.assert_not_called()

    def test_disabled_and_stale_controls(self):
        self.attrs['AXEnabled'] = False
        with self.assertRaisesRegex(ValueError, 'disabled'):
            native.press('snapshot:0')
        self.attrs['AXEnabled'] = True
        self.attrs['AXTitle'] = 'Different button'
        with self.assertRaisesRegex(ValueError, 'element changed'):
            native.press('snapshot:0')
        self.ax.AXUIElementPerformAction.assert_not_called()

    def test_expired_snapshot(self):
        self.snap['created'] -= 100
        with self.assertRaisesRegex(ValueError, 'expired'):
            native.read('snapshot:0')

    def test_secure_field_never_read(self):
        self.attrs['AXSubrole'] = 'AXSecureTextField'
        self.snap['handles']['snapshot:0'] = (self.node, native.identity(self.ax, self.node))
        with self.assertRaisesRegex(ValueError, 'Secure'):
            native.read('snapshot:0')

    def test_press_is_not_claimed_success_and_cannot_replay(self):
        result = desktop.desktop_accessibility({'action':'press', 'element_id':'snapshot:0'})
        self.assertIn('status=unverified', result)
        again = desktop.desktop_accessibility({'action':'press', 'element_id':'snapshot:0'})
        self.assertIn('status=failed', again)
        self.ax.AXUIElementPerformAction.assert_called_once()

    def test_timeout_does_not_retry_press(self):
        self.ax.AXUIElementPerformAction.return_value = -25204
        result = native.press('snapshot:0')
        self.assertFalse(result['verified'])
        self.assertFalse(result['accepted'])
        self.ax.AXUIElementPerformAction.assert_called_once()
        self.assertFalse(native._SNAPSHOTS)

    def test_failed_write_not_confirmed(self):
        self.ax.AXUIElementSetAttributeValue.side_effect = None
        self.ax.AXUIElementSetAttributeValue.return_value = -1
        self.assertFalse(native.set_value('snapshot:0', 'new'))

    def test_minimize_verified(self):
        self.attrs['AXRole'] = 'AXWindow'
        self.snap['handles']['snapshot:0'] = (self.node, native.identity(self.ax, self.node))
        self.assertTrue(native.window_action('snapshot:0', 'minimize_window'))
        self.assertTrue(self.attrs['AXMinimized'])

    def test_wait_returns_only_exact_match(self):
        with patch.object(native, 'inspect', return_value={'pid':42,'elements':[{'label':'Save as','role':'AXButton'}]}), patch.object(native.time, 'sleep'):
            self.assertFalse(native.wait_for(42, 'Save', timeout=.1)['matched'])
        with patch.object(native, 'inspect', return_value={'pid':42,'elements':[{'label':'Save','role':'AXButton'}]}):
            self.assertTrue(native.wait_for(42, 'Save', 'AXButton')['matched'])

    def test_tool_contract(self):
        record = _validate(desktop, desktop.__file__)
        self.assertTrue(record.valid, record.error)


class InputTests(unittest.TestCase):
    def test_retina_mapping_and_boundaries(self):
        self.assertEqual(control._image_to_screen(2000, 1000, (3360,2100), (1680,1050)), (1000,500))
        self.assertEqual(control._image_to_screen(3359,2099,(3360,2100),(1680,1050)),(1679,1049))
        for coords in ((-1,2), (3360,5), (1,2100)):
            with self.assertRaises(ValueError):
                control._image_to_screen(*coords,(3360,2100),(1680,1050))

    @patch.object(control, '_get_os', return_value='mac')
    @patch('core.native_desktop.permissions', return_value={'accessibility':False,'screen_recording':False})
    @patch.object(control, '_computer_control')
    def test_missing_permission_never_dispatches(self, dispatch, permissions, os):
        result = control.computer_control({'action':'click','x':20,'y':20})
        self.assertIn('status=failed', result)
        dispatch.assert_not_called()

    @patch.object(control, '_get_os', return_value='mac')
    @patch('core.native_desktop.permissions', return_value={'accessibility':True,'screen_recording':True})
    @patch('core.native_desktop.front_pid', return_value=99)
    @patch.object(control, '_computer_control')
    def test_pid_guard(self, dispatch, pid, permissions, os):
        result = control.computer_control({'action':'type','text':'private','expected_pid':42})
        self.assertIn('no input was sent', result)
        dispatch.assert_not_called()

    @patch.object(control, '_user_profile', return_value={})
    @patch.object(control, '_get_os', return_value='linux')
    def test_no_invented_user_data(self, os, profile):
        self.assertIn('status=failed',control.computer_control({'action':'user_data','field':'email'}))

    @patch.object(control, '_require_pyautogui')
    @patch.object(control, '_require_pyperclip', return_value=False)
    @patch.object(control, '_clear_field')
    def test_missing_unicode_support_does_not_clear(self, clear, clip, require):
        with self.assertRaises(RuntimeError):
            control._smart_type('हाय')
        clear.assert_not_called()

    @patch.object(control, '_get_os', return_value='linux')
    @patch.object(control, '_computer_control', return_value='Clicked (10, 10)')
    def test_raw_input_never_claims_completed_task(self, dispatch, os):
        result = control.computer_control({'action':'click','x':10,'y':10})
        self.assertIn('status=unverified',result)


if __name__ == '__main__':
    unittest.main()
