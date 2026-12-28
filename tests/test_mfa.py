import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from core.owner_auth import OwnerAuth
from core.mfa import totp
import base64

class MFATests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.auth=OwnerAuth(Path(self.tmp.name)/'db')
        self.password='strong MFA test password'
        self.auth.enroll(self.password)
    def tearDown(self): self.tmp.cleanup()
    def test_rfc6238_vector(self):
        secret=base64.b32encode(b'12345678901234567890').decode()
        self.assertEqual(totp(secret,59//30,8),'94287082')
        self.assertEqual(totp(secret,1111111109//30,8),'07081804')
    def test_enrollment_login_replay_recovery(self):
        with patch('core.mfa.time.time',return_value=300000):
            old=self.auth.login(self.password)
            secret=self.auth.begin_mfa(self.password)
            self.assertFalse(self.auth.mfa_enabled())
            self.assertNotIn(secret.encode(),self.auth.path.read_bytes())
            self.auth.confirm_mfa(totp(secret,10000))
            self.assertFalse(self.auth.valid(old))
            self.assertIsNone(self.auth.login(self.password))
            self.assertIsNone(self.auth.login(self.password,otp=totp(secret,10000)))
        with patch('core.mfa.time.time',return_value=300030):
            self.assertIsNotNone(self.auth.login(self.password,otp=totp(secret,10001)))
            self.assertIsNone(self.auth.login(self.password,otp=totp(secret,10001)))
        with patch('core.mfa.time.time',return_value=300060):
            code=self.auth.issue_recovery(self.password,otp=totp(secret,10002))
            self.auth.recover(code,'replacement password 1234')
            self.assertTrue(self.auth.mfa_enabled())
            self.assertIsNone(self.auth.login('replacement password 1234'))
    def test_lost_device_requires_password_and_code(self):
        with patch('core.mfa.time.time',return_value=300000):
            secret=self.auth.begin_mfa(self.password)
            self.auth.confirm_mfa(totp(secret,10000))
        with patch('core.mfa.time.time',return_value=300030):
            code=self.auth.issue_recovery(self.password,otp=totp(secret,10001))
            with self.assertRaises(PermissionError): self.auth.disable_mfa('wrong',recovery=code)
            self.assertTrue(self.auth.mfa_enabled())
            self.auth.disable_mfa(self.password,recovery=code)
            self.assertFalse(self.auth.mfa_enabled())
            with self.assertRaises(PermissionError): self.auth.disable_mfa(self.password,recovery=code)
    def test_pending_enrollment_lockout_and_expiry(self):
        secret=self.auth.begin_mfa(self.password)
        for _ in range(5):
            with self.assertRaises(PermissionError): self.auth.confirm_mfa('invalid')
        import time
        with self.assertRaises(PermissionError): self.auth.confirm_mfa(totp(secret,int(time.time()//30)))
        self.assertFalse(self.auth.mfa_enabled())

    def test_login_rate_limit_and_concurrent_replay(self):
        import concurrent.futures
        with patch('core.mfa.time.time',return_value=300000):
            secret=self.auth.begin_mfa(self.password)
            self.auth.confirm_mfa(totp(secret,10000))
        with patch('core.mfa.time.time',return_value=300030):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(lambda _:self.auth.login(self.password,otp=totp(secret,10001)),range(2)))
            self.assertEqual(sum(value is not None for value in results),1)
        with patch('core.mfa.time.time',return_value=300060):
            for _ in range(5): self.auth.login(self.password,otp='bad')
            self.assertIsNone(self.auth.login(self.password,otp=totp(secret,10002)))
