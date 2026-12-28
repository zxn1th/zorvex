import asyncio
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, AsyncMock, patch

from core.authorization import Authorization
from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.live_screen import LiveScreen, require_screen_permission, send_video, NativeLiveScreen


class LiveScreenTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = OwnerAuth(Path(self.tmp.name) / 'owner.db')
        self.auth.enroll('live screen test password')
        self.token = self.auth.login('live screen test password')
        self.profiles = Profiles(self.auth)
        self.authority = Authorization(self.auth, self.profiles).bind(self.token)
        self.sent = []
        self.events = []

    def tearDown(self):
        self.tmp.cleanup()

    def stream(self, **kwargs):
        async def send(frame): self.sent.append((time.monotonic(), frame))
        config = {'supported': True, 'capture': lambda display: b'unit-frame',
                  'permission': lambda: None, 'notify': self.events.append}
        config.update(kwargs)
        return LiveScreen(self.authority, config.pop('send', send), **config)

    async def until(self, predicate, seconds=3):
        async with asyncio.timeout(seconds):
            while not predicate(): await asyncio.sleep(.02)

    async def finish(self, stream, task):
        stream.close()
        await asyncio.wait_for(task, 2)

    async def test_no_capture_until_explicit_start(self):
        capture = Mock(return_value=b'unit-frame')
        stream = self.stream(capture=capture)
        task = asyncio.create_task(stream.run())
        await asyncio.sleep(.15)
        capture.assert_not_called()
        self.assertFalse(stream.enabled)
        await self.finish(stream, task)

    async def test_multiple_fresh_frames_are_paced_and_not_user_turns(self):
        counter = iter(range(10))
        stream = self.stream(capture=lambda display: str(next(counter)).encode())
        stream.start()
        task = asyncio.create_task(stream.run())
        try:
            await self.until(lambda: len(self.sent) >= 3, 5)
            self.assertEqual([frame for _, frame in self.sent], [b'0', b'1', b'2'])
            self.assertTrue(all(b[0]-a[0]>=1 for a,b in zip(self.sent,self.sent[1:])))
            self.assertEqual(stream.status()['state'], 'sharing')
            self.assertEqual(stream.status()['frames_sent'], 3)
        finally: await self.finish(stream, task)

    async def test_unsupported_or_malformed_capability_never_starts(self):
        for support in (False, None, 'true', 1):
            stream = self.stream(supported=support)
            with self.assertRaises(RuntimeError): stream.start()
            self.assertFalse(stream.enabled)

    async def test_missing_revoked_expired_and_profile_authority_denied(self):
        profile = self.profiles.create(self.token, 'Guest')
        guest = self.profiles.delegate(self.token, profile, True)
        stream = self.stream()
        stream.authority = Authorization(self.auth, self.profiles).bind(guest)
        with self.assertRaises(PermissionError): stream.start()
        stream.authority = None
        with self.assertRaises(PermissionError): stream.start()
        stream.authority = self.authority
        self.auth.revoke(self.token)
        with self.assertRaises(PermissionError): stream.start()
        token = self.auth.login('live screen test password', ttl=1)
        stream.authority = Authorization(self.auth, self.profiles).bind(token)
        with self.auth.connect() as db: db.execute('UPDATE owner_sessions_v1 SET expires=0')
        with self.assertRaises(PermissionError): stream.start()

    async def test_stop_discards_late_native_capture_and_prevents_overlap(self):
        entered, release = threading.Event(), threading.Event()
        def capture(display): entered.set(); release.wait(3); return b'late'
        stream = self.stream(capture=capture)
        stream.start(); task=asyncio.create_task(stream.run())
        try:
            await self.until(entered.is_set)
            stream.stop()
            with self.assertRaises(RuntimeError): stream.start()
            release.set()
            await asyncio.sleep(.2)
            self.assertEqual(self.sent, [])
        finally:
            release.set()
            await self.finish(stream, task)

    async def test_revocation_cancels_inflight_send(self):
        entered, cancelled = asyncio.Event(), asyncio.Event()
        async def send(frame):
            entered.set()
            try: await asyncio.Event().wait()
            finally: cancelled.set()
        stream=self.stream(send=send)
        stream.start(); task=asyncio.create_task(stream.run())
        try:
            await self.until(entered.is_set)
            self.auth.revoke(self.token)
            await self.until(cancelled.is_set)
            await self.until(lambda: not stream.enabled)
            self.assertEqual(stream.frames, 0)
        finally: await self.finish(stream, task)

    async def test_expiration_while_capture_is_pending_never_delivers(self):
        entered, release = threading.Event(), threading.Event()
        def capture(display): entered.set(); release.wait(3); return b'late'
        stream = self.stream(capture=capture)
        stream.start(); task=asyncio.create_task(stream.run())
        try:
            await self.until(entered.is_set)
            with self.auth.connect() as db: db.execute('UPDATE owner_sessions_v1 SET expires=0')
            await self.until(lambda: not stream.enabled)
            release.set(); await asyncio.sleep(.15)
            self.assertEqual(self.sent, [])
        finally:
            release.set(); await self.finish(stream, task)

    async def test_permission_loss_after_capture_prevents_delivery(self):
        permitted = True
        def permission():
            if not permitted: raise PermissionError('denied')
        def capture(display):
            nonlocal permitted
            permitted=False
            return b'frame'
        stream=self.stream(permission=permission,capture=capture)
        stream.start(); task=asyncio.create_task(stream.run())
        try:
            await self.until(lambda: not stream.enabled)
            self.assertEqual(self.sent, [])
        finally: await self.finish(stream, task)

    async def test_malformed_frame_and_provider_failure_stop_without_retry(self):
        for content in (b'', b'x'*(1024**2+1), 'not-bytes'):
            stream=self.stream(capture=lambda display: content)
            stream.start(); task=asyncio.create_task(stream.run())
            try:
                await self.until(lambda: not stream.enabled)
                self.assertEqual(stream.frames,0)
            finally: await self.finish(stream,task)
        sender=AsyncMock(side_effect=RuntimeError('private request body must not be logged'))
        stream=self.stream(send=sender)
        stream.start(); task=asyncio.create_task(stream.run())
        try:
            await self.until(lambda:not stream.enabled)
            sender.assert_awaited_once()
            self.assertNotIn('private request body',repr(self.events))
        finally: await self.finish(stream,task)

    async def test_close_requires_new_opt_in_and_display_cannot_switch_live(self):
        stream=self.stream(); stream.start(1)
        with self.assertRaises(RuntimeError):stream.start(2)
        stream.close()
        with self.assertRaises(RuntimeError):stream.start()
        new=self.stream()
        self.assertFalse(new.enabled)
        self.assertEqual(new.frames,0)

    async def test_sleep_stops_sharing(self):
        awake = True
        stream=self.stream(active=lambda: awake); stream.start()
        awake = False
        task=asyncio.create_task(stream.run())
        try:
            await self.until(lambda:not stream.enabled)
            self.assertEqual(self.sent,[])
        finally:await self.finish(stream,task)

    async def test_work_recording_reuses_the_shared_frame_and_stops_at_idle(self):
        idle = 0
        recording = Mock()
        recording.save.return_value = True
        archive = Mock()
        archive.begin.return_value = recording
        capture = Mock(return_value=b'work-frame')
        stream = self.stream(archive=archive, idle_seconds=lambda: idle, capture=capture)
        stream.start(2, retention_days=1)
        task = asyncio.create_task(stream.run())
        try:
            await self.until(lambda: stream.saved_frames == 1)
            archive.begin.assert_called_once_with(1)
            capture.assert_called_once_with(2)
            recording.save.assert_called_once_with(self.sent[0][1])
            assert stream.status()['recording']
            idle = 121
            await self.until(lambda: not stream.enabled)
            self.assertEqual(stream.status()['state'], 'stopped — Mac idle')
            self.assertEqual(stream.status()['saved_frames'], 1)
            recording.stop.assert_called_once()
            idle = 0
            await asyncio.sleep(.15)
            capture.assert_called_once()
        finally:
            await self.finish(stream, task)

    async def test_sharing_only_does_not_use_the_recording_archive_or_idle_probe(self):
        archive = Mock()
        idle = Mock(side_effect=RuntimeError('probe should not run'))
        stream = self.stream(archive=archive, idle_seconds=idle)
        stream.start()
        task = asyncio.create_task(stream.run())
        try:
            await self.until(lambda: stream.frames == 1)
            archive.begin.assert_not_called()
            idle.assert_not_called()
            self.assertFalse(stream.status()['recording'])
        finally:
            await self.finish(stream, task)

    async def test_sdk_adapter_uses_video_without_generating_turn(self):
        session=Mock();session.send_realtime_input=AsyncMock()
        await send_video(session,b'unit-frame')
        session.send_realtime_input.assert_awaited_once_with(video={'data':b'unit-frame','mime_type':'image/jpeg'})
        session.send_client_content.assert_not_called()

    async def test_native_consent_cannot_transfer_across_connections(self):
        bridge=NativeLiveScreen();bridge.ui=Mock();bridge._loop=asyncio.get_running_loop()
        old=self.stream();current=self.stream()
        bridge._live_screen=old
        bridge._live_screen_request(True)
        bridge._live_screen=current
        await asyncio.sleep(0)
        self.assertFalse(old.enabled);self.assertFalse(current.enabled)
        bridge._live_screen_request(True, connection_id=old.connection_id)
        await asyncio.sleep(0)
        self.assertFalse(current.enabled)
        bridge._live_screen_request(True);await asyncio.sleep(0)
        self.assertTrue(current.enabled)
        bridge._live_screen_request(False, connection_id=old.connection_id)
        await asyncio.sleep(0)
        self.assertTrue(current.enabled)
        bridge._live_screen_request(False);await asyncio.sleep(0)
        self.assertFalse(current.enabled)

    async def test_native_tool_routes_controls_status_and_stop_without_model_start(self):
        import json
        from types import SimpleNamespace
        from main import ZorvexLive
        assistant=ZorvexLive.__new__(ZorvexLive)
        assistant._authority=self.authority
        assistant._live_screen=self.stream()
        assistant.ui=Mock(muted=True)
        assistant.speak_error=Mock()
        assistant._action_registry=Mock();assistant._plugin_registry=Mock()
        assistant._action_registry.scheduling.return_value=None
        assistant._plugin_registry.scheduling.return_value=None
        async def call(action):
            return await assistant._execute_tool(SimpleNamespace(name='live_screen',id='test',args={'action':action}))
        with patch('main.record_history'):
            await call('controls')
            assistant.ui.show_live_screen_controls.assert_called_once()
            self.assertFalse(assistant._live_screen.enabled)
            denied=await call('start')
            self.assertIn('failed',denied.response['result'])
            self.assertFalse(assistant._live_screen.enabled)
            assistant._live_screen.start()
            state=await call('status')
            self.assertTrue(json.loads(state.response['result'])['enabled'])
            await call('stop')
            self.assertFalse(assistant._live_screen.enabled)
            self.auth.revoke(self.token)
            with self.assertRaises(PermissionError):await call('controls')


class LivePermissionTests(unittest.TestCase):
    def test_native_permission_is_strict_and_failed_checks_deny(self):
        for value in (None,{},False,{'screen_recording':False},{'screen_recording':'true'}, {'screen_recording':1}):
            with patch('core.native_desktop.permissions',return_value=value):
                with self.assertRaises(PermissionError):require_screen_permission()
        with patch('core.native_desktop.permissions',side_effect=RuntimeError('probe failed')):
            with self.assertRaises(RuntimeError):require_screen_permission()


if __name__=='__main__':unittest.main()
