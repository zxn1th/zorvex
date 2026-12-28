"""Durable, profile-bound recurring Gemini research jobs; explicit worker loop.

No shell commands. Never infer authority from whichever user is active.
Interrupted claims require manual cancellation/recreation, not blind replay.
"""
import asyncio
import json
import time
import uuid
from core.authorization import Authorization
from core.session_reference import SessionReference
from core.profile_integrations import ProfileIntegrations
from memory.vault import seal, unseal


class Recurring:
    def __init__(self,profiles):
        self.profiles=profiles
        self.auth=profiles.auth
        self.policy=Authorization(self.auth,profiles)
        self.integrations=ProfileIntegrations(profiles)
        with self.auth.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS recurring_v1 (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL REFERENCES profiles_v1(id),
                session_digest TEXT NOT NULL, prompt TEXT NOT NULL,
                interval INTEGER NOT NULL, due REAL NOT NULL, status TEXT NOT NULL,
                result TEXT, runs INTEGER NOT NULL DEFAULT 0)''')

    def create(self,token,prompt,interval):
        bound=self.policy.bind(token); p=bound.check(write=True)
        if p.administrator: raise PermissionError('Profile session required')
        if not isinstance(prompt,str) or not 1<=len(prompt)<=16000: raise ValueError('Invalid prompt')
        if type(interval) is not int or not 60<=interval<=86400: raise ValueError('Interval must be 60–86400 seconds')
        self.integrations._credential(bound) # require a real configured integration
        identifier=uuid.uuid4().hex
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE'); bound.check(write=True)
            db.execute('INSERT INTO recurring_v1(id,profile,session_digest,prompt,interval,due,status) VALUES(?,?,?,?,?,?,?)',
                       (identifier,p.profile,self.auth.token_hash(token),seal(prompt,self.auth.path.parent),interval,time.time(),'scheduled'))
        return identifier

    def list(self,token):
        p=self.policy.bind(token).check()
        with self.auth.connect() as db:
            return [dict(zip(('id','status','due','runs'),r)) for r in db.execute('SELECT id,status,due,runs FROM recurring_v1 WHERE profile=?',(p.profile,))]

    def result(self,token,identifier):
        p=self.policy.bind(token).check()
        with self.auth.connect() as db:
            row=db.execute('SELECT status,result FROM recurring_v1 WHERE id=? AND profile=?',(identifier,p.profile)).fetchone()
        if row is None: raise PermissionError('Job unavailable')
        return {'status':row[0],'result':json.loads(unseal(row[1],self.auth.path.parent)) if row[1] else None}

    def cancel(self,token,identifier):
        p=self.policy.bind(token).check(write=True)
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE'); self.policy.bind(token).check(write=True)
            if db.execute("UPDATE recurring_v1 SET status='cancelled' WHERE id=? AND profile=?",(identifier,p.profile)).rowcount!=1:
                raise PermissionError('Job unavailable')

    async def tick(self):
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT id,profile,session_digest,prompt,interval FROM recurring_v1 WHERE status='scheduled' AND due<=? ORDER BY due LIMIT 1",(time.time(),)).fetchone()
            if row: db.execute("UPDATE recurring_v1 SET status='running' WHERE id=?",(row[0],))
        if not row: return False
        identifier,profile,digest,prompt,interval=row
        reference=SessionReference(digest)
        operation=None
        try:
            bound=self.policy.bind(reference)
            if bound.check(write=True).profile!=profile: raise PermissionError('Profile mismatch')
            operation=asyncio.create_task(self.integrations.generate(reference,unseal(prompt,self.auth.path.parent)))
            while not operation.done():
                await asyncio.wait((operation,),timeout=.1)
                bound.check(write=True)
                with self.auth.connect() as db:
                    if db.execute('SELECT status FROM recurring_v1 WHERE id=?',(identifier,)).fetchone()[0]!='running':
                        return True
            result=await operation
            bound.check(write=True)
            with self.auth.connect() as db:
                db.execute('BEGIN IMMEDIATE'); bound.check(write=True)
                db.execute("UPDATE recurring_v1 SET result=?,runs=runs+1,due=?,status='scheduled' WHERE id=? AND status='running'",
                           (seal(json.dumps({'text':result}),self.auth.path.parent),time.time()+interval,identifier))
        except PermissionError:
            with self.auth.connect() as db:
                db.execute("UPDATE recurring_v1 SET status='revoked' WHERE id=? AND status='running'",(identifier,))
        except asyncio.CancelledError:
            with self.auth.connect() as db:
                db.execute("UPDATE recurring_v1 SET status='interrupted' WHERE id=? AND status='running'",(identifier,))
            raise
        except Exception:
            with self.auth.connect() as db:
                db.execute("UPDATE recurring_v1 SET status='failed' WHERE id=? AND status='running'",(identifier,))
        finally:
            if operation is not None:
                if not operation.done(): operation.cancel()
                await asyncio.gather(operation,return_exceptions=True)
        return True

    async def run(self):
        while True:
            await self.tick()
            await asyncio.sleep(1)


if __name__=='__main__':
    from core.owner_auth import OwnerAuth
    from core.profiles import Profiles
    asyncio.run(Recurring(Profiles(OwnerAuth())).run())
