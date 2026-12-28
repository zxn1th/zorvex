"""Optional RFC 6238 TOTP, with encrypted secrets and atomic replay protection."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from memory.vault import seal, unseal


def totp(secret, counter, digits=6):
    key=base64.b32decode(secret,casefold=True)
    digest=hmac.new(key,struct.pack('>Q',counter),hashlib.sha1).digest()
    offset=digest[-1]&15
    value=struct.unpack('>I',digest[offset:offset+4])[0]&0x7fffffff
    return str(value % (10**digits)).zfill(digits)


class MFA:
    def mfa_enabled(self):
        with self.connect() as db:
            return db.execute('SELECT 1 FROM owner_mfa_v1 WHERE enabled=1').fetchone() is not None

    def _factor(self, db, code):
        row=db.execute('SELECT secret,last_counter FROM owner_mfa_v1 WHERE enabled=1').fetchone()
        if not row: return True
        if not isinstance(code,str) or len(code)!=6 or not code.isascii() or not code.isdigit(): return False
        secret=unseal(row[0],self.path.parent)
        counter=int(time.time()//30)
        for step in (counter,counter-1,counter+1):
            if step>row[1] and hmac.compare_digest(totp(secret,step),code):
                db.execute('UPDATE owner_mfa_v1 SET last_counter=?',(step,))
                return True
        return False

    def begin_mfa(self,password,otp=None):
        token=self.login(password,otp=otp)
        if token is None: raise PermissionError('Reauthentication failed')
        try:
            secret=base64.b32encode(secrets.token_bytes(20)).decode()
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM owner_sessions_v1 WHERE digest=? AND expires>?',(self.token_hash(token),time.time())).fetchone():
                    raise PermissionError('Session revoked')
                if db.execute('SELECT 1 FROM owner_mfa_v1 WHERE enabled=1').fetchone():
                    raise ValueError('Disable the existing factor before enrolling a replacement')
                db.execute('INSERT OR REPLACE INTO owner_mfa_v1 VALUES(1,?,0,-1,?,0)',
                           (seal(secret,self.path.parent),time.time()+300))
            return secret
        finally: self.revoke(token)

    def confirm_mfa(self,code):
        if self._uses_live_store:
            raise PermissionError('Owner access requires device verification')
        accepted=False
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT secret,expires,attempts FROM owner_mfa_v1 WHERE enabled=0').fetchone()
            if row and row[1]>time.time() and row[2]<5:
                db.execute('UPDATE owner_mfa_v1 SET attempts=attempts+1')
                counter=int(time.time()//30)
                if isinstance(code,str) and len(code)==6 and code.isascii() and code.isdigit() and hmac.compare_digest(totp(unseal(row[0],self.path.parent),counter),code):
                    db.execute('UPDATE owner_mfa_v1 SET enabled=1,last_counter=?',(counter,))
                    db.execute('DELETE FROM owner_sessions_v1')
                    db.execute('DELETE FROM owner_recovery_v1')
                    db.execute('INSERT INTO auth_audit_v1 VALUES(?,?)',(time.time(),'mfa_enabled'))
                    accepted=True
        if not accepted: raise PermissionError('Invalid, expired or locked enrollment')

    def disable_mfa(self,password,otp=None,recovery=None):
        if self._uses_live_store:
            raise PermissionError('Owner access requires device verification')
        # Lost-device replacement needs TWO secrets: current password + offline code.
        if recovery is None:
            token=self.login(password,otp=otp)
            if token is None: raise PermissionError('Reauthentication failed')
            try:
                with self.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    if not db.execute('SELECT 1 FROM owner_sessions_v1 WHERE digest=? AND expires>?',(self.token_hash(token),time.time())).fetchone():
                        raise PermissionError('Session revoked')
                    self._remove_factor(db)
            finally: self.revoke(token)
            return
        accepted=False
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT salt,digest,failures,blocked_until FROM owner_auth_v1').fetchone()
            rec=db.execute('SELECT digest,expires FROM owner_recovery_v1').fetchone()
            if row and row[3]<=time.time():
                if (isinstance(password,str) and 1<=len(password)<=1024 and isinstance(recovery,str)
                    and 20<=len(recovery)<=256 and rec and rec[1]>time.time()
                    and hmac.compare_digest(rec[0],self.token_hash(recovery))
                    and hmac.compare_digest(row[1],self.password_hash(password,row[0]))):
                    self._remove_factor(db)
                    accepted=True
                else:
                    failures=row[2]+1
                    db.execute('UPDATE owner_auth_v1 SET failures=?,blocked_until=?',(failures,time.time()+300 if failures>=5 else 0))
        if not accepted: raise PermissionError('Recovery reauthentication failed')

    def _remove_factor(self,db):
        db.execute('DELETE FROM owner_mfa_v1')
        db.execute('DELETE FROM owner_recovery_v1')
        db.execute('DELETE FROM owner_sessions_v1')
        db.execute('INSERT INTO auth_audit_v1 VALUES(?,?)',(time.time(),'mfa_disabled_sessions_revoked'))
