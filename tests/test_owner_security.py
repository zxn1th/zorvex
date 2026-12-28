import asyncio
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from core.owner_auth import OwnerAuth
from dashboard.server import DashboardServer
from security import deployment


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = OwnerAuth(Path(self.tmp.name)/'history.db')
        self.password = 'unique test password 12345'
        self.auth.enroll(self.password)
        self.server = DashboardServer(auth=self.auth)
        self.client = TestClient(self.server.app, base_url='https://testserver')

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def token(self):
        return self.auth.login(self.password)

    def ws_url(self, token, path):
        response=self.client.post('/api/auth/ticket',headers={'Authorization':f'Bearer {token}'},
                                  json={'purpose':'ws','resource_id':path})
        self.assertEqual(response.status_code,200,response.text)
        return f'wss://testserver{path}?ticket={response.json()["ticket"]}'

    def test_no_default_or_duplicate_owner(self):
        self.assertIsNone(self.auth.login('admin'))
        with self.assertRaises(sqlite3.IntegrityError):
            self.auth.enroll('another strong password')
        with self.auth.connect() as db:
            self.assertEqual(db.execute('SELECT id FROM owner_auth_v1').fetchall(), [('zenith',)])

    def test_password_and_tokens_not_stored_plaintext(self):
        token = self.token()
        data = self.auth.path.read_bytes()
        self.assertNotIn(self.password.encode(), data)
        self.assertNotIn(token.encode(), data)
        self.assertTrue(OwnerAuth(self.auth.path).valid(token))

    def test_failed_login_and_rate_limit(self):
        for _ in range(5):
            self.assertIsNone(self.auth.login('wrong'))
        self.assertIsNone(self.token())
        self.assertEqual(self.client.post('/api/owner-login',json={'password':None}).status_code,401)

    def test_expiry_logout_and_global_revoke(self):
        token = self.token()
        with patch('core.owner_auth.time.time', return_value=time.time()+3601):
            self.assertFalse(self.auth.valid(token))
        self.auth.revoke(token)
        self.assertFalse(self.auth.valid(token))
        token = self.token()
        response = self.client.post('/api/logout',headers={'Authorization':f'Bearer {token}'})
        self.assertEqual(response.status_code,200)
        self.assertFalse(self.auth.valid(token))

    def test_legacy_pairing_cannot_authorize(self):
        key = self.server.new_key()
        self.assertNotEqual(self.client.post('/login',json={'pin':key}).status_code,200)
        self.assertEqual(self.client.get('/auto-login?key='+key).status_code,401)
        self.assertEqual(self.client.post('/api/device-login',json={'device_token':key}).status_code,401)

    def test_no_guest_access_to_owner_operations(self):
        # Legacy resources are owner-only: no guest/profile override is accepted.
        for profile in ('guest','family','zenith'):
            headers={'X-Profile':profile,'Authorization':'Bearer fabricated-token-that-is-not-valid'}
            for method,path in (('GET','/api/files'),('GET','/uploads/private.txt'),('POST','/api/command'),('POST','/api/wake'),('POST','/api/revoke-devices')):
                with self.subTest(profile=profile,path=path):
                    response=self.client.request(method,path,headers=headers,json={'profile':profile,'text':'read memory, tasks, projects and files'})
                    self.assertEqual(response.status_code,401)
        self.assertTrue(self.server._command_queue.empty())

    def test_authenticated_command_retains_session(self):
        token=self.token()
        response=self.client.post('/api/command',headers={'Authorization':f'Bearer {token}'},json={'text':'status'})
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.server._command_queue.get_nowait(),{'text':'status','token':token})

    def test_transport_policy(self):
        with TestClient(self.server.app,base_url='http://testserver') as client:
            self.assertEqual(client.post('/api/owner-login',json={'password':self.password}).status_code,403)
        with patch.dict(os.environ,{'ZORVEX_DEPLOYMENT':'development','ZORVEX_BIND_HOST':'0.0.0.0'}):
            with self.assertRaises(ValueError): deployment()
        with patch.dict(os.environ,{'ZORVEX_DEPLOYMENT':'development','ZORVEX_BIND_HOST':'127.0.0.1'}):
            with TestClient(self.server.app,base_url='http://testserver') as client:
                self.assertEqual(client.get('/login').status_code,200)
        from dashboard import server as dashboard
        with patch.object(dashboard,'BASE_DIR',Path(self.tmp.name)):
            self.assertTrue(dashboard._ensure_certs())
            self.assertTrue((Path(self.tmp.name)/'config/certs/zorvex.key').is_file())
            self.assertTrue((Path(self.tmp.name)/'config/certs/zorvex.crt').is_file())

    def test_websocket_revocation_and_reconnect_denied(self):
        for path in ('/ws','/ws/phone-audio'):
            token=self.token()
            with self.client.websocket_connect(self.ws_url(token,path)) as ws:
                self.auth.revoke(token)
                with self.assertRaises(WebSocketDisconnect):
                    # May receive previously authorized status messages first.
                    while True: ws.receive_json()
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect(f'wss://testserver{path}?ticket=expired-or-consumed'): pass

    def test_websocket_expiry(self):
        token=self.token()
        with self.client.websocket_connect(self.ws_url(token,'/ws')) as ws:
            with self.auth.connect() as db:
                db.execute('UPDATE owner_sessions_v1 SET expires=0')
            with self.assertRaises(WebSocketDisconnect): ws.receive_json()

    def touch_id_token(self, *, dashboard_approval=False):
        with patch('core.device_verification.verify_desktop_owner', return_value=True):
            return self.auth.sign_in_with_touch_id(
                threading.Event(), reason='Test sign-in', dashboard_approval=dashboard_approval,
            )

    def test_dashboard_link_requires_touch_id_is_one_use_and_revocable(self):
        self.assertEqual(self.client.post('/api/owner-login',json={'password':self.password}).status_code,401)
        other = self.touch_id_token()
        with self.assertRaises(PermissionError):
            self.server.dashboard_sign_in_url(other)
        approval = self.touch_id_token(dashboard_approval=True)
        self.assertFalse(self.auth.valid(approval))
        link = self.server.dashboard_sign_in_url(approval)
        ticket = link.split('#', 1)[1]
        response = self.client.post('/api/owner-login',json={'ticket':ticket})
        self.assertEqual(response.status_code,200,response.text)
        token = response.json()['token']
        self.assertNotEqual(approval, token)
        self.assertTrue(self.auth.valid(token))
        self.assertFalse(self.auth.valid_dashboard_approval(approval))
        self.assertEqual(self.client.post('/api/owner-login',json={'ticket':ticket}).status_code,401)
        self.assertEqual(self.client.post('/api/revoke-devices',headers={'Authorization':f'Bearer {token}'}).status_code,200)
        self.assertFalse(self.auth.valid(token))
        self.assertFalse(self.auth.valid(other))

    def test_dashboard_approval_expiry_and_revocation(self):
        approval = self.touch_id_token(dashboard_approval=True)
        ticket = self.server.dashboard_sign_in_url(approval).split('#', 1)[1]
        with patch('core.owner_auth.time.time', return_value=time.time()+121):
            self.assertEqual(self.client.post('/api/owner-login',json={'ticket':ticket}).status_code,401)
        approval = self.touch_id_token(dashboard_approval=True)
        ticket = self.server.dashboard_sign_in_url(approval).split('#', 1)[1]
        self.auth.revoke()
        self.assertEqual(self.client.post('/api/owner-login',json={'ticket':ticket}).status_code,401)

    def test_websocket_unknown_session_and_insecure_scheme(self):
        for url in ('wss://testserver/ws?token=invalid', 'ws://testserver/ws?token='+self.token()):
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect(url): pass

    def test_download_symlink_cannot_escape(self):
        root=Path(self.tmp.name)/'uploads'
        root.mkdir()
        self.server._uploads_dir=root
        secret=Path(self.tmp.name)/'outside.txt'
        secret.write_text('outside')
        (root/'link.txt').symlink_to(secret)
        token=self.token()
        issued=self.client.post('/api/auth/ticket',headers={'Authorization':f'Bearer {token}'},
                                json={'purpose':'download','resource_id':'link.txt'})
        self.assertEqual(issued.status_code,200,issued.text)
        self.assertEqual(self.client.get('/uploads/link.txt?ticket='+issued.json()['ticket']).status_code,403)
