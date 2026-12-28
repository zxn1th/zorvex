"""Local device verification and revocable owner sessions in the history database."""
from contextlib import contextmanager
import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from pathlib import Path

from core.mfa import MFA

OWNER_ID = 'zenith'
DASHBOARD_APPROVAL_TTL = 120
TRUSTED_SESSION_ACCOUNT = 'owner/trusted-session'
DEFAULT_TRUSTED_SESSION_TTL = 8 * 60 * 60
MAX_TRUSTED_SESSION_TTL = 7 * 24 * 60 * 60


def trusted_session_ttl() -> int:
    """Read the local session lifetime policy, bounded to one week."""
    value = os.environ.get('ZORVEX_OWNER_SESSION_TTL_SECONDS', str(DEFAULT_TRUSTED_SESSION_TTL))
    try:
        seconds = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError('ZORVEX_OWNER_SESSION_TTL_SECONDS must be an integer') from exc
    if not 5 * 60 <= seconds <= MAX_TRUSTED_SESSION_TTL:
        raise ValueError('Owner session lifetime must be between 300 and 604800 seconds')
    return seconds


class OwnerAuth(MFA):
    def __init__(self, path=None):
        from memory.history import DB_PATH
        self.path = Path(path or DB_PATH)
        self._uses_live_store = self.path.resolve() == DB_PATH.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        from memory.durable_files import protect_private_path
        protect_private_path(self.path)
        with self.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS owner_auth_v1 (
                id TEXT PRIMARY KEY CHECK(id='zenith'), salt BLOB NOT NULL,
                digest BLOB NOT NULL, failures INTEGER NOT NULL DEFAULT 0,
                blocked_until REAL NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS owner_mfa_v1 (
                id INTEGER PRIMARY KEY CHECK(id=1), secret TEXT NOT NULL, enabled INTEGER NOT NULL,
                last_counter INTEGER NOT NULL, expires REAL NOT NULL, attempts INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS owner_recovery_v1 (
                owner TEXT PRIMARY KEY CHECK(owner='zenith'), digest TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS auth_audit_v1 (
                at REAL NOT NULL, event TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS owner_sessions_v1 (
                digest TEXT PRIMARY KEY, owner TEXT NOT NULL CHECK(owner='zenith'),
                expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS owner_portrait_v1 (
                owner TEXT PRIMARY KEY REFERENCES owner_auth_v1(id),
                image TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS owner_camera_check_v1 (
                owner TEXT PRIMARY KEY REFERENCES owner_portrait_v1(owner) ON DELETE CASCADE);
            CREATE TABLE IF NOT EXISTS owner_touch_id_v1 (
                owner TEXT PRIMARY KEY REFERENCES owner_auth_v1(id));
            CREATE TABLE IF NOT EXISTS dashboard_approvals_v1 (
                digest TEXT PRIMARY KEY, owner TEXT NOT NULL CHECK(owner='zenith'),
                expires REAL NOT NULL);
            ''')
        if os.name == 'posix':
            self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        from memory.sqlite_support import configure_connection
        configure_connection(db, self.path)
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def password_hash(password, salt):
        return hashlib.scrypt(password.encode(), salt=salt, n=2**17, r=8, p=1,
                              maxmem=256*1024*1024, dklen=32)

    def enroll(self, password):
        if self._uses_live_store:
            raise PermissionError('Owner enrollment requires device verification')
        if not isinstance(password, str) or not 14 <= len(password) <= 1024:
            raise ValueError('Use a password between 14 and 1024 characters')
        salt = secrets.token_bytes(32)
        digest = self.password_hash(password, salt)
        with self.connect() as db:
            db.execute('INSERT INTO owner_auth_v1(id,salt,digest) VALUES(?,?,?)',
                       (OWNER_ID, salt, digest))

    def login(self, password, ttl=3600, otp=None, *, remote=False):
        """Exercise legacy credential handling in isolated diagnostic databases."""
        if self._uses_live_store or not isinstance(password, str) or not 1 <= len(password) <= 1024:
            return None
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._touch_id_enabled(db):
                return None
            row = db.execute('SELECT salt,digest,failures,blocked_until FROM owner_auth_v1 WHERE id=?', (OWNER_ID,)).fetchone()
            if not row or row[3] > time.time():
                return None
            if remote and db.execute('SELECT 1 FROM owner_camera_check_v1 WHERE owner=?',
                                     (OWNER_ID,)).fetchone():
                return None
            if not hmac.compare_digest(self.password_hash(password, row[0]), row[1]) or not self._factor(db, otp):
                failures = row[2] + 1
                db.execute('UPDATE owner_auth_v1 SET failures=?,blocked_until=?',
                           (failures, time.time()+300 if failures >= 5 else 0))
                return None
            db.execute('UPDATE owner_auth_v1 SET failures=0,blocked_until=0')
            return self._issue_session(db, ttl)

    @staticmethod
    def _touch_id_enabled(db):
        return db.execute('SELECT 1 FROM owner_touch_id_v1 WHERE owner=?',
                          (OWNER_ID,)).fetchone() is not None

    def _issue_session(self, db, ttl):
        token = secrets.token_urlsafe(32)
        db.execute('INSERT INTO owner_sessions_v1 VALUES(?,?,?)',
                   (self.token_hash(token), OWNER_ID, time.time() + min(max(ttl, 1), MAX_TRUSTED_SESSION_TTL)))
        return token

    def sign_in_with_touch_id(self, cancelled, *, reason, ttl=None, dashboard_approval=False,
                              window_handle=None):
        """Compatibility name retained for existing macOS callers."""
        return self.sign_in_with_device_auth(
            cancelled, reason=reason, ttl=ttl,
            dashboard_approval=dashboard_approval, window_handle=window_handle,
        )

    def sign_in_with_device_auth(self, cancelled, *, reason, ttl=None, dashboard_approval=False,
                                 window_handle=None):
        from core.device_verification import verify_desktop_owner

        verification_args = {"reason": reason}
        if window_handle is not None:
            verification_args["window_handle"] = window_handle
        if not verify_desktop_owner(cancelled, **verification_args):
            return None
        ttl = trusted_session_ttl() if ttl is None else min(max(int(ttl), 1), MAX_TRUSTED_SESSION_TTL)
        token = None
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if cancelled.is_set():
                return None
            if not self._touch_id_enabled(db):
                # Retain the owner row referenced by portraits and profiles. Replace
                # both password fields with random bytes before disabling legacy login.
                db.execute('''
                    INSERT INTO owner_auth_v1(id, salt, digest) VALUES(?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET salt=excluded.salt, digest=excluded.digest,
                        failures=0, blocked_until=0
                ''', (OWNER_ID, secrets.token_bytes(32), secrets.token_bytes(32)))
                db.execute('INSERT INTO owner_touch_id_v1 VALUES(?)', (OWNER_ID,))
                db.execute('DELETE FROM owner_mfa_v1')
                db.execute('DELETE FROM owner_recovery_v1')
                db.execute('DELETE FROM owner_camera_check_v1')
                db.execute('DELETE FROM owner_sessions_v1')
                db.execute('DELETE FROM dashboard_approvals_v1')
                db.execute('INSERT INTO auth_audit_v1 VALUES(?, ?)',
                           (time.time(), 'touch_id_enabled_sessions_revoked'))
            if dashboard_approval:
                now = time.time()
                approval = secrets.token_urlsafe(32)
                db.execute('DELETE FROM dashboard_approvals_v1 WHERE expires<=?', (now,))
                db.execute('INSERT INTO dashboard_approvals_v1 VALUES(?,?,?)',
                           (self.token_hash(approval), OWNER_ID, now + min(max(ttl, 1), DASHBOARD_APPROVAL_TTL)))
                return approval
            token = self._issue_session(db, ttl)
        if self._uses_live_store:
            try:
                from memory import credential_store
                credential_store.set_secret(TRUSTED_SESSION_ACCOUNT, token)
            except Exception as exc:
                self.revoke(token)
                raise RuntimeError('The trusted owner session could not be stored securely') from exc
        return token

    def trusted_session(self):
        """Reuse a still-valid session from the current user's OS credential store."""
        if not self._uses_live_store:
            return None
        from memory import credential_store
        token = credential_store.get_secret(TRUSTED_SESSION_ACCOUNT)
        if not token:
            return None
        if self.valid(token):
            return token
        credential_store.delete_secret(TRUSTED_SESSION_ACCOUNT)
        return None

    def valid_dashboard_approval(self, token):
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return False
        with self.connect() as db:
            return self._dashboard_approval_valid(db, token)

    def _dashboard_approval_valid(self, db, token):
        return db.execute('SELECT 1 FROM dashboard_approvals_v1 WHERE digest=? AND expires>?',
                          (self.token_hash(token), time.time())).fetchone() is not None

    def redeem_dashboard_sign_in(self, approval_token):
        """Exchange the short-lived local approval for a separate browser session."""
        if not isinstance(approval_token, str) or not 20 <= len(approval_token) <= 256:
            return None
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self._dashboard_approval_valid(db, approval_token):
                return None
            db.execute('DELETE FROM dashboard_approvals_v1 WHERE digest=?',
                       (self.token_hash(approval_token),))
            return self._issue_session(db, 3600)

    def issue_recovery(self, password, otp=None):
        # Password reauthentication, not possession of an old bearer alone.
        token = self.login(password, otp=otp)
        if token is None:
            raise PermissionError('Owner reauthentication failed')
        try:
            code = secrets.token_urlsafe(32)
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM owner_sessions_v1 WHERE digest=? AND expires>?',
                                  (self.token_hash(token),time.time())).fetchone():
                    raise PermissionError('Session revoked')
                db.execute('INSERT OR REPLACE INTO owner_recovery_v1 VALUES(?,?,?)',
                           (OWNER_ID,self.token_hash(code),time.time()+30*86400))
                db.execute('INSERT INTO auth_audit_v1 VALUES(?,?)',(time.time(),'recovery_code_rotated'))
            return code
        finally:
            self.revoke(token)

    def recover(self, code, password):
        if self._uses_live_store:
            raise PermissionError('Owner access requires device verification')
        if not isinstance(password,str) or not 14 <= len(password) <= 1024:
            raise ValueError('Use a password between 14 and 1024 characters')
        if not isinstance(code,str) or not 20 <= len(code) <= 256:
            raise PermissionError('Invalid recovery code')
        # Recovery changes the password only: enabled MFA remains enforced at login.
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT digest,expires FROM owner_recovery_v1 WHERE owner=?',(OWNER_ID,)).fetchone()
            if not row or row[1] <= time.time() or not hmac.compare_digest(row[0],self.token_hash(code)):
                raise PermissionError('Invalid recovery code')
            salt=secrets.token_bytes(32)
            digest=self.password_hash(password,salt)
            cursor=db.execute('UPDATE owner_auth_v1 SET salt=?,digest=?,failures=0,blocked_until=0 WHERE id=?',
                              (salt,digest,OWNER_ID))
            if cursor.rowcount != 1:
                raise PermissionError('Owner enrollment missing')
            db.execute('DELETE FROM owner_recovery_v1 WHERE owner=?',(OWNER_ID,))
            db.execute('DELETE FROM owner_sessions_v1')
            db.execute('INSERT INTO auth_audit_v1 VALUES(?,?)',(time.time(),'owner_recovered_sessions_revoked'))


    @staticmethod
    def token_hash(token):
        from core.session_reference import SessionReference
        if isinstance(token, SessionReference):
            return token.digest
        return hashlib.sha256(token.encode()).hexdigest()

    def valid(self, token):
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return False
        with self.connect() as db:
            return self._session_valid(db, token)

    def _session_valid(self, db, token):
        return db.execute(
            'SELECT 1 FROM owner_sessions_v1 WHERE digest=? AND owner=? AND expires>?',
            (self.token_hash(token), OWNER_ID, time.time()),
        ).fetchone() is not None

    def owner_portrait(self, token, *, for_camera=False):
        from memory.vault import unseal

        with self.connect() as db:
            db.execute('BEGIN')
            if not isinstance(token, str) or not self._session_valid(db, token):
                raise PermissionError('Owner session required')
            row = db.execute('''
                SELECT p.image, c.owner IS NOT NULL
                FROM owner_portrait_v1 p
                LEFT JOIN owner_camera_check_v1 c ON c.owner=p.owner
                WHERE p.owner=?
            ''', (OWNER_ID,)).fetchone()
        if not row or (for_camera and not row[1]):
            return None
        return base64.b64decode(unseal(row[0], self.path.parent), validate=True)

    def set_owner_portrait(self, token, image):
        from memory.vault import seal

        if image is not None and (
            not isinstance(image, bytes) or len(image) > 256 * 1024
            or not image.startswith(b'\xff\xd8\xff')
        ):
            raise ValueError('A normalized owner portrait is required')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not isinstance(token, str) or not self._session_valid(db, token):
                raise PermissionError('Owner session required')
            if db.execute('SELECT 1 FROM owner_camera_check_v1 WHERE owner=?',
                          (OWNER_ID,)).fetchone():
                raise ValueError('Disable the camera match before changing the owner photo')
            if image is None:
                db.execute('DELETE FROM owner_portrait_v1 WHERE owner=?', (OWNER_ID,))
            else:
                encrypted = seal(base64.b64encode(image).decode('ascii'), self.path.parent)
                db.execute('''
                    INSERT INTO owner_portrait_v1 VALUES(?,?)
                    ON CONFLICT(owner) DO UPDATE SET image=excluded.image
                ''', (OWNER_ID, encrypted))

    def set_owner_camera_check(self, token, enabled, *, matched_portrait=None):
        from memory.vault import unseal

        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not isinstance(token, str) or not self._session_valid(db, token):
                raise PermissionError('Owner session required')
            if not enabled:
                db.execute('DELETE FROM owner_camera_check_v1 WHERE owner=?', (OWNER_ID,))
                return
            if self._touch_id_enabled(db):
                raise ValueError('This workspace uses device verification for owner sign-in')
            row = db.execute('SELECT image FROM owner_portrait_v1 WHERE owner=?',
                             (OWNER_ID,)).fetchone()
            if not row or matched_portrait != base64.b64decode(
                unseal(row[0], self.path.parent), validate=True,
            ):
                raise ValueError('The owner photo changed during camera setup')
            db.execute('INSERT OR IGNORE INTO owner_camera_check_v1 VALUES(?)', (OWNER_ID,))
            db.execute('DELETE FROM owner_sessions_v1 WHERE owner=? AND digest<>?',
                       (OWNER_ID, self.token_hash(token)))

    def revoke(self, token=None):
        clear_trusted = token is None
        if token is not None and self._uses_live_store:
            try:
                from memory import credential_store
                saved = credential_store.get_secret(TRUSTED_SESSION_ACCOUNT)
                clear_trusted = bool(saved and self.token_hash(saved) == self.token_hash(token))
            except Exception:
                clear_trusted = False
        with self.connect() as db:
            if token is None:
                db.execute('DELETE FROM owner_sessions_v1')
                db.execute('DELETE FROM dashboard_approvals_v1')
            else:
                db.execute('DELETE FROM owner_sessions_v1 WHERE digest=?', (self.token_hash(token),))
                db.execute('DELETE FROM dashboard_approvals_v1 WHERE digest=?', (self.token_hash(token),))
        if clear_trusted and self._uses_live_store:
            try:
                from memory import credential_store
                credential_store.delete_secret(TRUSTED_SESSION_ACCOUNT)
            except Exception:
                # The database token is revoked either way; a stale OS-store
                # entry cannot authorize a session on the next startup.
                pass


if __name__ == '__main__':
    raise SystemExit('Open Zorvex to sign in with local device verification.')
