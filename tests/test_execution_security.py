import asyncio
import concurrent.futures
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.authorization import Authorization
from memory import history
from actions import project_runner


class ExecutionSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.auth=OwnerAuth(self.root/'db')
        self.password='execution test password 12345'
        self.auth.enroll(self.password)
        self.token=self.auth.login(self.password)
        self.profiles=Profiles(self.auth)
        self.profile=self.profiles.create(self.token,'Guest')
        self.guest=self.profiles.delegate(self.token,self.profile,False)
        self.policy=Authorization(self.auth,self.profiles)
        self._sandbox_patch=patch('core.sandbox._sandbox_argv',
            side_effect=lambda argv,cwd,enabled,allow_network,writable_paths=(),**kwargs:(argv,None))
        self._sandbox_patch.start()
        self._workspace_patch=patch('core.sandbox._approved_workspace_roots', return_value=(self.root,))
        self._workspace_patch.start()
        self._process_count_patch=patch('core.sandbox._process_group_count', return_value=1)
        self._process_count_patch.start()

    def tearDown(self):
        self._sandbox_patch.stop()
        self._workspace_patch.stop()
        self._process_count_patch.stop()
        self.tmp.cleanup()

    def test_immutable_authority_and_permission_denial(self):
        bound=self.policy.bind(self.guest)
        self.assertEqual(bound.check().profile,self.profile)
        with self.assertRaises(PermissionError): bound.check(write=True)
        with self.assertRaises(PermissionError): bound.check(admin=True)
        self.assertNotIn(self.guest,repr(bound))
        self.profiles.revoke(self.guest)
        with self.assertRaises(PermissionError): bound.check()

    def test_revocation_cancels_active_operation(self):
        async def scenario():
            started=asyncio.Event(); stopped=asyncio.Event()
            async def operation():
                started.set()
                try: await asyncio.Event().wait()
                finally: stopped.set()
            task=asyncio.create_task(self.policy.bind(self.token).run(operation,admin=True))
            await started.wait()
            self.auth.revoke(self.token)
            with self.assertRaises(PermissionError): await task
            self.assertTrue(stopped.is_set())
        asyncio.run(scenario())

    def test_expiry_prevents_factory_execution(self):
        with self.auth.connect() as db: db.execute('UPDATE owner_sessions_v1 SET expires=0')
        with self.assertRaises(PermissionError): self.policy.bind(self.token)

    def test_real_subprocess_stops_on_revocation(self):
        with patch.object(history,'DB_PATH',self.auth.path):
            bound=self.policy.bind(self.token)
            result=json.loads(project_runner.project_runner({'action':'start','cwd':str(self.root),
                'argv':[sys.executable,'-c','import time; time.sleep(30)']},authority=bound))
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                with self.auth.connect() as db:
                    status=db.execute('SELECT status FROM project_jobs WHERE id=?',(result['job'],)).fetchone()[0]
                if status=='running': break
                time.sleep(.02)
            self.assertEqual(status,'running')
            self.auth.revoke(self.token)
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                with self.auth.connect() as db:
                    status=db.execute('SELECT status FROM project_jobs WHERE id=?',(result['job'],)).fetchone()[0]
                if status=='revoked': break
                time.sleep(.02)
            self.assertEqual(status,'revoked')

    def test_guest_cannot_launch_host_process(self):
        with patch.object(project_runner.subprocess,'Popen') as launch:
            with self.assertRaises(PermissionError):
                project_runner.project_runner({'action':'start'},authority=self.policy.bind(self.guest))
            launch.assert_not_called()

    def test_recovery_requires_reauthentication_and_is_single_use(self):
        with self.assertRaises(PermissionError): self.auth.issue_recovery('wrong')
        code=self.auth.issue_recovery(self.password)
        self.assertNotIn(code.encode(),self.auth.path.read_bytes())
        with self.assertRaises(PermissionError): self.auth.recover('x'*43,'new strong password 123')
        self.assertTrue(self.auth.valid(self.token))
        self.auth.recover(code,'new strong password 123')
        self.assertFalse(self.auth.valid(self.token))
        self.assertFalse(self.profiles.valid(self.guest))
        self.assertIsNone(self.auth.login(self.password))
        self.assertIsNotNone(self.auth.login('new strong password 123'))
        with self.assertRaises(PermissionError): self.auth.recover(code,self.password)

    def test_recovery_rotation_expiry_and_concurrency(self):
        first=self.auth.issue_recovery(self.password)
        second=self.auth.issue_recovery(self.password)
        with self.assertRaises(PermissionError): self.auth.recover(first,self.password)
        def attempt(_):
            try:
                self.auth.recover(second,'replacement password 12345')
                return True
            except PermissionError: return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(attempt,range(2))),1)
        third=self.auth.issue_recovery('replacement password 12345')
        with self.auth.connect() as db: db.execute('UPDATE owner_recovery_v1 SET expires=0')
        with self.assertRaises(PermissionError): self.auth.recover(third,self.password)
