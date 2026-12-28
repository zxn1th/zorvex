import unittest
from unittest.mock import patch
from core.platform_support import Support, detect


class PlatformSupportTests(unittest.TestCase):
    def test_defaults_deny_capabilities(self):
        self.assertFalse(Support('unknown').fully_capable)

    @patch('core.platform_support.platform.system', return_value='Darwin')
    def test_probe_failure_denies_all(self, _):
        with patch('core.native_desktop.permissions', side_effect=RuntimeError('unavailable')):
            result = detect()
        self.assertFalse(result.can_control_input)
        self.assertFalse(result.can_capture_screen)
        self.assertFalse(result.can_focus_windows)
        self.assertTrue(result.notes)

    @patch('core.platform_support.platform.system', return_value='Darwin')
    def test_partial_or_malformed_probe_denies_all(self, _):
        for snapshot in (None, {}, {'accessibility': True}, {'accessibility': 'yes', 'screen_recording': True}, {'accessibility': True, 'screen_recording': 1}, {'accessibility': False, 'screen_recording': False}):
            with self.subTest(snapshot=snapshot), patch('core.native_desktop.permissions', return_value=snapshot):
                result = detect()
                self.assertFalse(result.can_control_input)
                self.assertFalse(result.can_capture_screen)
                self.assertFalse(result.can_focus_windows)

    @patch('core.platform_support.platform.system', return_value='Darwin')
    def test_verified_permissions_are_preserved(self, _):
        with patch('core.native_desktop.permissions', return_value={'accessibility': True, 'screen_recording': False}):
            result = detect()
        self.assertTrue(result.can_control_input)
        self.assertTrue(result.can_focus_windows)
        self.assertFalse(result.can_capture_screen)

    @patch('core.platform_support.platform.system', return_value='Windows')
    def test_windows_capabilities_use_the_native_adapter(self, _):
        with patch('core.native_desktop.permissions', return_value={
            'accessibility': True, 'screen_recording': True,
        }):
            result = detect()
        self.assertTrue(result.fully_capable)
        self.assertEqual(result.os_name, 'Windows')
        self.assertTrue(any('unlocked interactive session' in note for note in result.notes))

    @patch('core.platform_support.platform.system', return_value='Linux')
    def test_unsupported_host_denied(self, _):
        self.assertFalse(detect().fully_capable)

    @patch('core.platform_support.platform.system', return_value='Darwin')
    def test_missing_framework_denies_all(self, _):
        with patch('core.native_desktop.permissions', side_effect=ImportError('missing framework')):
            result = detect()
        self.assertFalse(result.fully_capable)
        self.assertFalse(result.can_control_input)
        self.assertFalse(result.can_capture_screen)

    def test_input_dispatch_rejects_malformed_or_failed_permission(self):
        from actions import computer_control as control
        for action, key in (('click', 'accessibility'), ('screenshot', 'screen_recording')):
            for value in (False, None, 'false', 'yes', 1, [], {}):
                with self.subTest(action=action, value=value), patch.object(control, '_get_os', return_value='mac'), patch('core.native_desktop.permissions', return_value={key: value}), patch.object(control, '_computer_control') as dispatch:
                    result = control.computer_control({'action': action})
                    self.assertIn('status=failed', result)
                    dispatch.assert_not_called()
            for error in (RuntimeError('probe failed'), ImportError('unavailable'), KeyError(key)):
                with self.subTest(action=action, error=error), patch.object(control, '_get_os', return_value='mac'), patch('core.native_desktop.permissions', side_effect=error), patch.object(control, '_computer_control') as dispatch:
                    self.assertIn('status=failed', control.computer_control({'action': action}))
                    dispatch.assert_not_called()
