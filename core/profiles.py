"""Profile-scoped resources and owner-issued delegation in the canonical database.

Delegations never authorize the shared desktop/voice session. Resource scope is
resolved from the bearer session, never a request's claimed profile identifier.
"""
import json
import secrets
import time
import uuid
from memory.vault import seal, unseal

KINDS = frozenset({'file', 'memory', 'conversation', 'task', 'automation',
                   'project', 'artifact', 'preference', 'integration'})


class Profiles:
    def __init__(self, auth):
        self.auth = auth
        with auth.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS profiles_v1 (
              id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES owner_auth_v1(id) CHECK(owner='zenith'),
              name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS profile_sessions_v1 (
              digest TEXT PRIMARY KEY, profile TEXT NOT NULL REFERENCES profiles_v1(id),
              parent TEXT NOT NULL REFERENCES owner_sessions_v1(digest) ON DELETE CASCADE, expires REAL NOT NULL, writable INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS profile_resources_v1 (
              id TEXT PRIMARY KEY, profile TEXT NOT NULL REFERENCES profiles_v1(id), kind TEXT NOT NULL,
              payload TEXT NOT NULL, revision INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS profile_resource_scope_v1
              ON profile_resources_v1(profile,kind);
            ''')

    def admin(self, token):
        if not self.auth.valid(token):
            raise PermissionError('Owner session required')

    def _admin_transaction(self, db, token):
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM owner_sessions_v1 WHERE digest=? AND expires>?',
                          (self.auth.token_hash(token),time.time())).fetchone():
            raise PermissionError('Owner session required')

    def create(self, token, name):
        self.admin(token)
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise ValueError('Provide a profile name of 1–100 characters')
        identifier = uuid.uuid4().hex
        with self.auth.connect() as db:
            self._admin_transaction(db, token)
            db.execute('INSERT INTO profiles_v1(id,owner,name) VALUES(?,?,?)',
                       (identifier, 'zenith', name.strip()))
        return identifier

    def delegate(self, token, profile, writable=False):
        self.admin(token)
        if type(writable) is not bool:
            raise ValueError('writable must be boolean')
        delegated = secrets.token_urlsafe(32)
        with self.auth.connect() as db:
            self._admin_transaction(db, token)
            if not db.execute('SELECT 1 FROM profiles_v1 WHERE id=? AND enabled=1', (profile,)).fetchone():
                raise PermissionError('Profile unavailable')
            db.execute('INSERT INTO profile_sessions_v1 VALUES(?,?,?,?,?)',
                       (self.auth.token_hash(delegated), profile, self.auth.token_hash(token), time.time()+3600, writable))
        return delegated

    def principal(self, token):
        from core.session_reference import SessionReference
        if not isinstance(token, SessionReference) and (not isinstance(token,str) or not 20 <= len(token) <= 256):
            raise PermissionError('Profile session required')
        with self.auth.connect() as db:
            row = db.execute('''SELECT s.profile,s.writable FROM profile_sessions_v1 s
                JOIN profiles_v1 p ON p.id=s.profile
                JOIN owner_sessions_v1 o ON o.digest=s.parent
                WHERE s.digest=? AND s.expires>? AND o.expires>? AND p.enabled=1''',
                (self.auth.token_hash(token), time.time(), time.time())).fetchone()
        if not row:
            raise PermissionError('Profile session expired or revoked')
        return row[0], bool(row[1])

    def valid(self, token):
        try:
            self.principal(token)
            return True
        except PermissionError:
            return False

    def disable(self, token, profile):
        self.admin(token)
        with self.auth.connect() as db:
            self._admin_transaction(db, token)
            db.execute('UPDATE profiles_v1 SET enabled=0 WHERE id=?', (profile,))
            db.execute('DELETE FROM profile_sessions_v1 WHERE profile=?', (profile,))

    def revoke(self, token):
        with self.auth.connect() as db:
            db.execute('DELETE FROM profile_sessions_v1 WHERE digest=?', (self.auth.token_hash(token),))

    def iter_context_resources(self, token):
        """Read a bounded snapshot of a delegated profile's conversational context."""
        profile, _ = self.principal(token)
        with self.auth.connect() as db:
            db.execute('BEGIN')
            now = time.time()
            if not db.execute('''SELECT 1 FROM profile_sessions_v1 s
                JOIN profiles_v1 p ON p.id=s.profile
                JOIN owner_sessions_v1 o ON o.digest=s.parent
                WHERE s.digest=? AND s.profile=? AND p.enabled=1 AND s.expires>? AND o.expires>?''',
                (self.auth.token_hash(token), profile, now, now)).fetchone():
                raise PermissionError('Session revoked')
            for kind in ('memory', 'conversation', 'project'):
                for identifier, encrypted in db.execute('''
                    SELECT id,payload FROM profile_resources_v1 WHERE profile=? AND kind=?
                    ORDER BY rowid DESC LIMIT 64''', (profile, kind)):
                    yield kind, identifier, json.loads(unseal(encrypted, self.auth.path.parent))

    def resource(self, token, kind, identifier=None, payload=None, revision=None, delete=False):
        profile, writable = self.principal(token)
        if kind not in KINDS:
            raise ValueError('Unsupported resource category')
        mutation = payload is not None or delete
        if mutation and not writable:
            raise PermissionError('Read-only profile session')
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            # Revalidate inside the transaction; authorization changes cannot race a write.
            if not db.execute('''SELECT 1 FROM profile_sessions_v1 s JOIN profiles_v1 p ON p.id=s.profile
                JOIN owner_sessions_v1 o ON o.digest=s.parent WHERE s.digest=? AND p.enabled=1
                AND s.expires>? AND o.expires>?''', (self.auth.token_hash(token),time.time(),time.time())).fetchone():
                raise PermissionError('Session revoked')
            if identifier:
                row = db.execute('SELECT payload,revision FROM profile_resources_v1 WHERE id=? AND profile=? AND kind=?',
                                 (identifier, profile, kind)).fetchone()
                if row is None:
                    raise PermissionError('Resource unavailable')
                if mutation and revision != row[1]:
                    raise ValueError('Resource changed; reload its revision')
                if delete:
                    db.execute('DELETE FROM profile_resources_v1 WHERE id=? AND profile=?', (identifier,profile))
                    return {'deleted': True}
                if not mutation:
                    return {'id':identifier, 'revision':row[1], 'payload':json.loads(unseal(row[0],self.auth.path.parent))}
            elif not mutation:
                return [{'id':r[0],'revision':r[1]} for r in db.execute(
                    'SELECT id,revision FROM profile_resources_v1 WHERE profile=? AND kind=? ORDER BY id', (profile,kind))]
            encoded = json.dumps(payload, ensure_ascii=False)
            if len(encoded.encode()) > 1024*1024:
                raise ValueError('Resource exceeds 1 MiB')
            if not (self.auth.path.parent / ".vault.key").exists() and db.execute("SELECT 1 FROM profile_resources_v1 LIMIT 1").fetchone():
                raise RuntimeError("Vault key missing; restore the matching key before writing")
            encrypted = seal(encoded,self.auth.path.parent)
            if identifier:
                db.execute('UPDATE profile_resources_v1 SET payload=?,revision=revision+1 WHERE id=? AND profile=?', (encrypted,identifier,profile))
                return {'id':identifier,'revision':row[1]+1}
            identifier = uuid.uuid4().hex
            db.execute('INSERT INTO profile_resources_v1 VALUES(?,?,?,?,1)', (identifier,profile,kind,encrypted))
            return {'id':identifier,'revision':1}
