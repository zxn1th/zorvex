import concurrent.futures
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from core.owner_auth import OwnerAuth
from core.profiles import Profiles, KINDS
from dashboard.server import DashboardServer


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.auth=OwnerAuth(Path(self.tmp.name)/'db')
        self.auth.enroll('profile test strong password')
        self.owner=self.auth.login('profile test strong password')
        self.server=DashboardServer(auth=self.auth)
        self.profiles=self.server.profiles
        self.a=self.profiles.create(self.owner,'Family A')
        self.b=self.profiles.create(self.owner,'Family B')
        self.ta=self.profiles.delegate(self.owner,self.a,True)
        self.tb=self.profiles.delegate(self.owner,self.b,True)
        self.client=TestClient(self.server.app,base_url='https://testserver')

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def headers(self,token): return {'Authorization':'Bearer '+token}

    def ws_url(self,token,path):
        response=self.client.post('/api/auth/ticket',headers=self.headers(token),
                                  json={'purpose':'ws','resource_id':path})
        if response.status_code != 200:
            raise AssertionError(response.text)
        return 'wss://testserver'+path+'?ticket='+response.json()['ticket']

    def test_all_resource_kinds_are_isolated(self):
        for kind in KINDS:
            created=self.profiles.resource(self.ta,kind,payload={'secret':'A data'})
            identifier=created['id']
            self.assertEqual(self.profiles.resource(self.tb,kind),[])
            for kwargs in ({},{'payload':{'secret':'overwrite'},'revision':1},{'delete':True,'revision':1}):
                with self.subTest(kind=kind,kwargs=kwargs),self.assertRaises(PermissionError):
                    self.profiles.resource(self.tb,kind,identifier,**kwargs)
            self.assertEqual(self.profiles.resource(self.ta,kind,identifier)['payload'],{'secret':'A data'})
        self.assertNotIn(b'A data',self.auth.path.read_bytes())

    def test_api_profile_override_does_not_change_scope(self):
        result=self.client.post('/api/profile/resources/memory',headers={**self.headers(self.ta),'X-Profile':self.b},json={'profile':self.b,'payload':{'note':'private'}})
        self.assertEqual(result.status_code,200)
        identifier=result.json()['id']
        self.assertEqual(self.client.get('/api/profile/resources/memory/'+identifier,headers=self.headers(self.tb)).status_code,403)
        self.assertEqual(len(self.profiles.resource(self.ta,'memory')),1)

    def test_profile_has_no_admin_or_legacy_execution_authority(self):
        for path,body in (('/api/profiles',{'name':'escalation'}),('/api/profiles/'+self.b+'/sessions',{}),('/api/revoke-devices',{}),('/api/command',{'text':'read owner memory'}),('/api/wake',{})):
            self.assertEqual(self.client.post(path,headers=self.headers(self.ta),json=body).status_code,401)
        for path in ('/api/files','/uploads/private.txt'):
            self.assertEqual(self.client.get(path,headers=self.headers(self.ta)).status_code,401)
        self.assertTrue(self.server._command_queue.empty())
        with self.assertRaises(PermissionError): self.profiles.create(self.ta,'admin')
        for path in ('/ws','/ws/phone-audio'):
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect('wss://testserver'+path+'?token='+self.ta): pass

    def test_read_only_and_revision_control(self):
        created=self.profiles.resource(self.ta,'project',payload={'plan':'one'})
        read=self.profiles.delegate(self.owner,self.a)
        self.assertEqual(self.profiles.resource(read,'project',created['id'])['revision'],1)
        with self.assertRaises(PermissionError): self.profiles.resource(read,'project',payload={})
        with self.assertRaises(ValueError): self.profiles.resource(self.ta,'project',created['id'],payload={},revision=0)
        self.assertEqual(self.profiles.resource(self.ta,'project',created['id'],payload={'plan':'two'},revision=1)['revision'],2)

    def test_concurrent_profile_sessions(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            rows=list(pool.map(lambda token:self.profiles.resource(token,'task',payload={'status':'planned'}),(self.ta,self.tb)))
        self.assertNotEqual(rows[0]['id'],rows[1]['id'])
        self.assertEqual(len(self.profiles.resource(self.ta,'task')),1)
        self.assertEqual(len(self.profiles.resource(self.tb,'task')),1)

    def test_socket_cannot_switch_profiles_and_revocation_closes_idle(self):
        with self.client.websocket_connect(self.ws_url(self.ta,'/ws/profile')) as ws:
            ws.send_json({'kind':'memory','profile':self.b})
            with self.assertRaises(WebSocketDisconnect): ws.receive_json()
        with self.client.websocket_connect(self.ws_url(self.ta,'/ws/profile')) as ws:
            self.profiles.disable(self.owner,self.a)
            with self.assertRaises(WebSocketDisconnect): ws.receive_json()
        self.assertTrue(self.profiles.valid(self.tb))
        self.assertFalse(self.profiles.valid(self.ta))

    def test_parent_revocation_expiry_and_individual_logout(self):
        self.profiles.revoke(self.ta)
        self.assertFalse(self.profiles.valid(self.ta))
        self.assertTrue(self.profiles.valid(self.tb))
        self.auth.revoke(self.owner)
        self.assertFalse(self.profiles.valid(self.tb))

    def test_expiry_ends_active_profile_socket(self):
        with self.client.websocket_connect(self.ws_url(self.ta,'/ws/profile')) as ws:
            with self.auth.connect() as db: db.execute('UPDATE profile_sessions_v1 SET expires=0')
            with self.assertRaises(WebSocketDisconnect): ws.receive_json()

    def test_owner_audio_authorization_and_revoke(self):
        with self.client.websocket_connect(self.ws_url(self.owner,'/ws/phone-audio')) as ws:
            ws.send_bytes(b'\0\0'*160)
            # A status message is not evidence of synthesis; inspect actual queued audio.
            import time
            deadline=time.monotonic()+2
            while self.server._phone_audio_queue.empty() and time.monotonic()<deadline: time.sleep(.01)
            frame=self.server._phone_audio_queue.get_nowait()
            self.assertEqual(frame['token'],self.owner)
            self.assertEqual(frame['data'],b'\0\0'*160)
            self.auth.revoke(self.owner)
            with self.assertRaises(WebSocketDisconnect):
                while True: ws.receive_json()

    def test_binary_upload_and_ownership(self):
        uploaded=self.client.post('/api/profile/files',headers=self.headers(self.ta),content=b'private file bytes')
        self.assertEqual(uploaded.status_code,200)
        path='/api/profile/files/'+uploaded.json()['id']
        self.assertEqual(self.client.get(path,headers=self.headers(self.ta)).content,b'private file bytes')
        self.assertEqual(self.client.get(path,headers=self.headers(self.tb)).status_code,403)
        self.assertEqual(self.client.post('/api/profile/files',headers=self.headers(self.ta),content=b'x'*700001).status_code,413)

    def test_artifact_verification_rejects_missing_id_and_nonbinary_resource(self):
        import hashlib

        headers = self.headers(self.ta)
        url = '/api/profile/intelligence/verify-artifact'
        checksum = hashlib.sha256(b'').hexdigest()
        self.assertEqual(self.client.post(url, headers=headers, json={'sha256': checksum}).status_code, 400)
        resource = self.profiles.resource(self.ta, 'file', payload={'note': 'metadata only'})
        response = self.client.post(url, headers=headers, json={'id': resource['id'], 'sha256': checksum})
        self.assertEqual(response.status_code, 400)

    def test_phone_audio_rejects_non_pcm_and_large_frames(self):
        for frame, code in (('text', 1003), (b'x', 1007), (b'x' * 65538, 1009)):
            with self.subTest(code=code), self.client.websocket_connect(self.ws_url(self.owner, '/ws/phone-audio')) as ws:
                if isinstance(frame, str):
                    ws.send_text(frame)
                else:
                    ws.send_bytes(frame)
                with self.assertRaises(WebSocketDisconnect) as raised:
                    ws.receive_bytes()
                self.assertEqual(raised.exception.code, code)
        self.assertTrue(self.server._phone_audio_queue.empty())

    def test_missing_vault_key_does_not_replace_it(self):
        self.profiles.resource(self.ta,'memory',payload={'private':'retained'})
        key=self.auth.path.parent/'.vault.key'
        key.unlink()
        with self.assertRaises(RuntimeError): self.profiles.resource(self.ta,'memory',payload={})
        self.assertFalse(key.exists())
