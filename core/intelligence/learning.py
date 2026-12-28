"""Encrypted scoped outcome history; only concrete artifact verification learns.
No API/model-provided success flags or free-form claims become trusted lessons.
"""
import base64
import hashlib
import json
import time
import uuid
from memory.vault import seal,unseal


class Learning:
    def __init__(self,auth):
        self.auth=auth
        with auth.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS intelligence_outcomes_v1 (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, status TEXT NOT NULL,
                at REAL NOT NULL, payload TEXT NOT NULL)''')
    def _record(self,authority,status,payload):
        principal=authority.check(write=True)
        identifier=uuid.uuid4().hex
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE'); authority.check(write=True)
            if not (self.auth.path.parent/'.vault.key').exists() and db.execute('SELECT 1 FROM intelligence_outcomes_v1 LIMIT 1').fetchone():
                raise RuntimeError('Restore the missing vault key')
            db.execute('INSERT INTO intelligence_outcomes_v1 VALUES(?,?,?,?,?)',
                       (identifier,principal.profile,status,time.time(),seal(json.dumps(payload),self.auth.path.parent)))
        return {'id':identifier,'status':status}
    def record_attempt(self,authority,status,observation):
        if status not in ('failed','incomplete','unverified'):
            raise ValueError('Success requires independent verification')
        if not isinstance(observation,str) or len(observation)>8000: raise ValueError('Invalid observation')
        return self._record(authority,status,{'observation':observation,'trusted_lesson':None})
    def verify_profile_artifact(self,authority,profiles,identifier,expected_sha256):
        authority.check(write=True)
        if authority.principal.administrator: raise PermissionError('Use the artifact-owning profile session')
        if not isinstance(expected_sha256,str) or len(expected_sha256)!=64:
            raise ValueError('Expected SHA-256 required')
        if not isinstance(identifier, str) or not identifier:
            raise ValueError('Artifact id required')
        artifact=profiles.resource(authority.token,'file',identifier)
        payload = artifact['payload']
        if not isinstance(payload, dict) or not isinstance(payload.get('base64'), str):
            raise ValueError('Resource is not a binary upload')
        data=base64.b64decode(payload['base64'],validate=True)
        actual=hashlib.sha256(data).hexdigest()
        if actual!=expected_sha256:
            return self._record(authority,'failed',{'artifact':identifier,'revision':artifact['revision'],'trusted_lesson':None})
        # Deterministic narrow fact, not a model's claim of task completion.
        lesson=f"Artifact {identifier} revision {artifact['revision']} reopened and matched SHA-256 {actual}; size {len(data)} bytes."
        return self._record(authority,'successful',{'artifact':identifier,'revision':artifact['revision'],'sha256':actual,'trusted_lesson':lesson})
    def history(self,authority):
        principal=authority.check()
        with self.auth.connect() as db:
            rows=db.execute('SELECT id,status,payload FROM intelligence_outcomes_v1 WHERE profile=? ORDER BY at DESC LIMIT 100',(principal.profile,)).fetchall()
        result=[{'id':i,'status':s,**json.loads(unseal(p,self.auth.path.parent))} for i,s,p in rows]
        authority.check(); return result
    def lessons(self,authority):
        return [{'id':r['id'],'text':r['trusted_lesson'],'source':'verified_artifact','trusted':True}
                for r in self.history(authority) if r['status']=='successful' and r.get('trusted_lesson')]
