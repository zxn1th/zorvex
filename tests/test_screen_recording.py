import json
from datetime import datetime, timezone
from pathlib import Path
import plistlib
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from core import screen_recording as recording
from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.authorization import Authorization


class ScreenRecordingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.auth = OwnerAuth(self.path / 'owner.db')
        self.auth.enroll('screen recording test password')
        self.token = self.auth.login('screen recording test password')
        self.manager = recording.ScreenRecording(self.path / 'recorder', self.auth, self.path / 'agents')

    def tearDown(self):
        self.tmp.cleanup()

    def grant(self):
        value = {'enabled': True, 'owner': 'zenith', 'revision': recording.owner_revision(self.auth),
                 'grant_id': 'test-grant', 'retention_days': 7, 'max_gib': 10}
        self.manager.save(value)
        return value

    def enable(self):
        with patch.object(recording, 'binary', return_value=Path('/recorder')), \
             patch.object(recording.socket, 'socket'), \
             patch.object(recording.subprocess, 'run', return_value=Mock(returncode=0)):
            return self.manager.enable(self.token)

    def test_import_and_status_do_not_start_capture_or_create_grant(self):
        with patch.object(recording.subprocess, 'Popen') as start:
            self.assertEqual(self.manager.status()['state'], 'stopped')
            self.manager.run()
            start.assert_not_called()
        self.assertFalse((self.manager.root / 'grant.enc').exists())

    def test_only_current_owner_can_enable(self):
        profiles = Profiles(self.auth)
        profile = profiles.create(self.token, 'Guest')
        guest = profiles.delegate(self.token, profile, True)
        for token in (None, 'invalid', guest):
            with self.assertRaises(PermissionError): self.manager.enable(token)
        self.auth.revoke(self.token)
        with self.assertRaises(PermissionError): self.manager.enable(self.token)
        self.assertFalse(self.manager.root.exists())

    def test_service_manifest_and_encrypted_narrow_grant(self):
        self.enable()
        config = self.manager.config()
        self.assertTrue(self.manager.authorized(config))
        self.assertNotIn(self.token, json.dumps(config))
        self.assertNotIn(b'zenith', (self.manager.root / 'grant.enc').read_bytes())
        self.assertEqual((self.manager.root / 'grant.enc').stat().st_mode & 0o777, 0o600)
        payload = plistlib.loads(self.manager.plist.read_bytes())
        self.assertTrue(payload['RunAtLoad'])
        self.assertEqual(payload['KeepAlive'], {'SuccessfulExit': False})
        self.assertNotIn(self.token, repr(payload))
        self.manager.stop()
        self.assertFalse(self.manager.config()['enabled'])
        self.assertFalse(self.manager.plist.exists())

    def test_install_failure_rolls_back_capture_permission(self):
        with patch.object(recording, 'binary', return_value=Path('/recorder')), \
             patch.object(recording.socket, 'socket'), \
             patch.object(recording.subprocess, 'run', return_value=Mock(returncode=1)):
            with self.assertRaises(RuntimeError): self.manager.enable(self.token)
        self.assertFalse(self.manager.config()['enabled'])
        self.assertFalse(self.manager.plist.exists())
        self.assertEqual(self.manager.status()['state'], 'failed')

    def test_device_grant_is_not_login_and_recovery_invalidates_it(self):
        config = self.grant()
        self.auth.revoke(self.token)
        self.assertTrue(self.manager.authorized(config))  # explicit persistent device setting
        token = self.auth.login('screen recording test password')
        code = self.auth.issue_recovery('screen recording test password')
        self.auth.recover(code, 'replacement owner password')
        self.assertFalse(self.auth.valid(token))
        self.assertFalse(self.manager.authorized(config))
        with patch.object(recording.subprocess, 'Popen') as start:
            self.manager.run()
            start.assert_not_called()

    def test_corrupt_grant_fails_closed_and_emergency_stop_still_works(self):
        self.grant()
        (self.manager.root / 'grant.enc').write_bytes(b'corrupt')
        with patch.object(recording.subprocess, 'Popen') as start:
            self.manager.run()
            start.assert_not_called()
        self.assertEqual(self.manager.status()['state'], 'failed')
        self.manager.stop()

    def test_screen_only_low_impact_fixed_configuration(self):
        args = recording.record_args(self.path, 7)
        for flag in ('--disable-audio', '--disable-telemetry', '--disable-meeting-detector',
                     '--disable-clipboard-capture=true', '--disable-keyboard-capture=true'):
            self.assertIn(flag, args)
        for flag in ('--enable-sync', '--listen-on-lan', '--keep-computer-awake'):
            self.assertNotIn(flag, args)
        self.assertEqual(args[args.index('--retention-mode') + 1], 'all')
        for invalid in (0, 31, True, '7'):
            with self.assertRaises(ValueError): recording.record_args(self.path, invalid)

    def test_health_requires_fresh_screen_frames_and_disabled_audio(self):
        stamp = datetime.fromtimestamp(1000, timezone.utc).isoformat()
        good = {'frame_status': 'ok', 'audio_status': 'disabled', 'last_frame_timestamp': stamp}
        self.assertEqual(recording.capture_state(good, 1050), 'recording')
        for value in ({}, None, {'status': 'healthy'}, {**good, 'frame_status': 'disabled'},
                      {**good, 'audio_status': 'ok'}, {**good, 'last_frame_timestamp': 'bad'}):
            self.assertNotEqual(recording.capture_state(value, 1050), 'recording')
        self.assertNotEqual(recording.capture_state(good, 999), 'recording')
        self.assertNotEqual(recording.capture_state(good, 1200), 'recording')

    def test_stale_heartbeat_does_not_claim_recording(self):
        self.grant()
        self.manager.report('recording')
        self.assertEqual(self.manager.status()['state'], 'recording')
        with patch.object(recording.time, 'time', return_value=time.time() + 60):
            self.assertEqual(self.manager.status()['state'], 'not_running')

    def test_superseded_owner_grant_can_be_reauthorized_without_deleting_history(self):
        self.grant()
        data = self.manager.root / 'data'
        data.mkdir()
        frame = data / 'frame.jpg'
        frame.write_bytes(b'existing frame')
        self.manager.report('recording')
        with patch.object(recording, 'owner_revision', return_value='updated-owner'):
            state = self.manager.status()
            self.assertFalse(state['enabled'])
            self.assertEqual(state['state'], 'stopped')
            self.assertTrue(self.enable()['enabled'])
        self.assertEqual(frame.read_bytes(), b'existing frame')

    def test_storage_limit_prevents_launch_and_requires_new_opt_in(self):
        self.grant()
        with patch.object(recording.shutil, 'disk_usage', return_value=Mock(free=0)), \
             patch.object(recording.subprocess, 'Popen') as start:
            self.manager.run()
            start.assert_not_called()
        self.assertEqual(self.manager.status()['state'], 'failed')
        self.assertFalse(self.manager.config()['enabled'])

    def test_recorder_crash_retry_is_bounded(self):
        self.grant()
        event = Mock(); event.is_set.return_value = False
        child = Mock(); child.poll.return_value = 1
        with patch.object(recording, 'binary', return_value=Path('/recorder')), \
             patch.object(recording.subprocess, 'Popen', return_value=child) as start:
            self.manager.run(event)
        self.assertEqual(start.call_count, 3)
        self.assertEqual(self.manager.status()['state'], 'failed')
        self.assertFalse(self.manager.config()['enabled'])
        self.assertNotIn('SCREENPIPE_SYNC_TOKEN', start.call_args.kwargs['env'])

    def test_unexpected_audio_terminates_capture_and_revokes_device_grant(self):
        self.grant()
        event = Mock(); event.is_set.return_value = False
        child = Mock(); child.poll.return_value = None
        with patch.object(recording, 'binary', return_value=Path('/recorder')), \
             patch.object(recording.subprocess, 'Popen', return_value=child), \
             patch.object(recording, 'health', return_value={'audio_status': 'ok'}):
            self.manager.run(event)
        child.terminate.assert_called_once()
        child.wait.assert_called_once()
        self.assertFalse(self.manager.config()['enabled'])
        self.assertIn('audio', self.manager.status()['detail'])

    def test_recording_health_never_follows_redirects_or_accepts_unbounded_data(self):
        for status, chunks in ((302, []), (200, [b'x' * 65537]), (200, [b'[]'])):
            response = Mock(status_code=status)
            response.iter_content.return_value = chunks
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=None)
            session = Mock()
            session.get.return_value = response
            session.__enter__ = Mock(return_value=session)
            session.__exit__ = Mock(return_value=None)
            with patch.object(recording.requests, 'Session', return_value=session):
                with self.assertRaises((RuntimeError, ValueError)): recording.health()
            self.assertFalse(session.trust_env)
            self.assertFalse(session.get.call_args.kwargs['allow_redirects'])
            self.assertEqual(session.get.call_args.args[0], 'http://127.0.0.1:3031/health')

    def test_stop_reaps_real_child_process_without_recording(self):
        # Real process lifecycle; the child sleeps and never captures pixels.
        import subprocess
        import sys
        launch = subprocess.Popen
        children = []
        self.grant()
        def child(*args, **kwargs):
            process = launch([sys.executable, '-c', 'import time; time.sleep(60)'])
            children.append(process)
            return process
        with patch.object(recording, 'binary', return_value=Path('/recorder')), \
             patch.object(recording.subprocess, 'Popen', side_effect=child):
            thread = threading.Thread(target=self.manager.run)
            thread.start()
            try:
                deadline = time.monotonic() + 5
                while not children and time.monotonic() < deadline: time.sleep(.01)
                self.assertTrue(children)
                self.manager.stop()
                thread.join(6)
                self.assertFalse(thread.is_alive())
                self.assertIsNotNone(children[0].poll())
                self.assertEqual(self.manager.status()['state'], 'stopped')
            finally:
                self.manager.stop()
                for process in children:
                    if process.poll() is None: process.kill(); process.wait()
                thread.join(6)

    def test_screen_history_rejects_profiles_and_rechecks_revocation(self):
        from actions import macos_integrations as integration
        profiles = Profiles(self.auth)
        guest = profiles.delegate(self.token, profiles.create(self.token, 'Guest'), True)
        policy = Authorization(self.auth, profiles)
        with patch.object(integration, '_require_macos'), patch.object(integration, '_screen_search') as query:
            for authority in (None, policy.bind(guest)):
                with self.assertRaises(PermissionError):
                    integration.macos_integrations({'action': 'screen_search', 'query': 'test'}, authority=authority)
            query.assert_not_called()
            def revoke(_): self.auth.revoke(self.token); return {'results': 'private'}
            query.side_effect = revoke
            with self.assertRaises(PermissionError):
                integration.macos_integrations({'action': 'screen_search', 'query': 'test'}, authority=policy.bind(self.token))


if __name__ == '__main__': unittest.main()
