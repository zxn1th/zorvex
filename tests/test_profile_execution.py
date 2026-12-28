import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.profile_integrations import ProfileIntegrations
from core.recurring import Recurring
from core.session_reference import SessionReference

class ProfileExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.auth=OwnerAuth(Path(self.tmp.name)/'db')
        self.auth.enroll('profile execution password')
        self.owner=self.auth.login('profile execution password')
        self.profiles=Profiles(self.auth)
        self.a=self.profiles.create(self.owner,'A'); self.b=self.profiles.create(self.owner,'B')
        self.ta=self.profiles.delegate(self.owner,self.a,True); self.tb=self.profiles.delegate(self.owner,self.b,True)
        self.integrations=ProfileIntegrations(self.profiles)
        self.integrations.configure(self.ta,'A secret','text-model','voice-model')
        self.integrations.configure(self.tb,'B secret','text-model','voice-model')
    def tearDown(self): self.tmp.cleanup()
    def test_credential_scope_and_revocation(self):
        for token,secret in ((self.ta,'A secret'),(self.tb,'B secret')):
            self.assertEqual(self.integrations._credential(self.integrations.policy.bind(token))[0],secret)
        self.assertNotIn(b'A secret',self.auth.path.read_bytes())
        read=self.profiles.delegate(self.owner,self.a)
        with self.assertRaises(PermissionError): self.integrations._credential(self.integrations.policy.bind(read))
        bound=self.integrations.policy.bind(self.ta); self.profiles.disable(self.owner,self.a)
        with self.assertRaises(PermissionError): self.integrations._credential(bound)
    def test_durable_job_scope_restart_and_revoke(self):
        jobs=Recurring(self.profiles)
        identifier=jobs.create(self.ta,'check something',60)
        self.assertEqual(jobs.list(self.tb),[])
        with self.assertRaises(PermissionError): jobs.cancel(self.tb,identifier)
        restarted=Recurring(self.profiles)
        self.auth.revoke(self.owner)
        with patch.object(restarted.integrations,'generate',new_callable=AsyncMock) as provider:
            asyncio.run(restarted.tick())
            provider.assert_not_called()
        with self.auth.connect() as db:
            self.assertEqual(db.execute('SELECT status FROM recurring_v1').fetchone()[0],'revoked')
    def test_running_job_cancellation(self):
        async def scenario():
            jobs=Recurring(self.profiles); identifier=jobs.create(self.ta,'check',60)
            started=asyncio.Event(); stopped=asyncio.Event()
            async def generate(reference,prompt):
                self.assertIsInstance(reference,SessionReference)
                self.assertEqual(self.profiles.principal(reference)[0],self.a)
                started.set()
                try: await asyncio.Event().wait()
                finally: stopped.set()
            with patch.object(jobs.integrations,'generate',side_effect=generate):
                task=asyncio.create_task(jobs.tick()); await started.wait()
                jobs.cancel(self.ta,identifier); await task
                self.assertTrue(stopped.is_set())
            self.assertEqual(jobs.list(self.ta)[0]['status'],'cancelled')
        asyncio.run(scenario())
    def test_success_is_saved_and_rescheduled(self):
        jobs=Recurring(self.profiles); jobs.create(self.ta,'check',60)
        with patch.object(jobs.integrations,'generate',new_callable=AsyncMock,return_value='verified mocked response'):
            asyncio.run(jobs.tick())
        self.assertEqual(jobs.list(self.ta)[0]['runs'],1)
        self.assertEqual(jobs.list(self.ta)[0]['status'],'scheduled')

    def test_readonly_jobs_and_cross_profile_result(self):
        jobs=Recurring(self.profiles)
        readonly=self.profiles.delegate(self.owner,self.a,False)
        with self.assertRaises(PermissionError): jobs.create(readonly,'check',60)
        identifier=jobs.create(self.ta,'check',60)
        with self.assertRaises(PermissionError): jobs.result(self.tb,identifier)
        self.assertIsNone(jobs.result(self.ta,identifier)['result'])
