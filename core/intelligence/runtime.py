"""Durable owner task execution. No automatic replay of uncertain effects."""
import asyncio
from contextvars import ContextVar
import inspect
import json
import time
import uuid
from core.authorization import Authorization
from memory.vault import seal, unseal
from core.intelligence import Intelligence
from core.intelligence.dataflow import resolve, digest, has_reference
from core.intelligence.tools import validate, TransientToolError
from core.sandbox import CancellationToken, ExecutionCancelled

_CLAIM = ContextVar("intelligence_worker_claim", default=None)
LEASE_SECONDS = 30
LEASE_RENEW_SECONDS = 5
CONTROL_POLL_SECONDS = .1

TERMINAL = {'steps_verified','failed','cancelled','revoked','interrupted','unverified','blocked'}


class Runtime:
    def __init__(self, auth, profiles, tools):
        self.auth, self.profiles, self.tools = auth, profiles, tools
        self.policy = Authorization(auth, profiles)
        self._active_tokens = {}
        self._active_lock = __import__('threading').RLock()
        with auth.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS intelligence_tasks_v1 (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, session_digest TEXT NOT NULL, session_token TEXT NOT NULL,
                state TEXT NOT NULL, updated REAL NOT NULL, payload TEXT NOT NULL)''')
            columns={r[1] for r in db.execute('PRAGMA table_info(intelligence_tasks_v1)')}
            for name,definition in (('claim','TEXT'),('lease_until','REAL NOT NULL DEFAULT 0'),('ready_at','REAL NOT NULL DEFAULT 0')):
                if name not in columns: db.execute(f'ALTER TABLE intelligence_tasks_v1 ADD COLUMN {name} {definition}')
            if 'claim' not in columns:
                # Old pending reviews lack materialized inputs/digests. Rebuild them,
                # without executing or silently retaining an earlier approval.
                db.execute("UPDATE intelligence_tasks_v1 SET state='queued' WHERE state='awaiting_approval'")
            # Finished task history can be large. The worker only needs queued
            # work and live/expired leases, not a scan of every prior payload.
            db.execute('CREATE INDEX IF NOT EXISTS intelligence_queue_v1 ON intelligence_tasks_v1(state,ready_at,updated)')
            db.execute('CREATE INDEX IF NOT EXISTS intelligence_recovery_v1 ON intelligence_tasks_v1(state,lease_until)')
            db.execute('CREATE INDEX IF NOT EXISTS intelligence_claims_v1 ON intelligence_tasks_v1(lease_until) WHERE claim IS NOT NULL')

    def _seal(self, value):
        with self.auth.connect() as db:
            if not (self.auth.path.parent/'.vault.key').exists() and db.execute('SELECT 1 FROM intelligence_tasks_v1 LIMIT 1').fetchone():
                raise RuntimeError('Restore the missing vault key')
        return seal(json.dumps(value), self.auth.path.parent)
    def _payload(self, raw): return json.loads(unseal(raw, self.auth.path.parent))
    def create(self, token, goal, model=None):
        return self.enqueue(token, self.prepare(token, goal, model))
    def prepare(self, token, goal, model=None):
        """Inference only: a detached/timed-out request cannot persist work."""
        bound = self.policy.bind(token); bound.check(write=True, admin=True)
        plan = Intelligence(model).plan(bound,goal,tools=self.tools.catalog())
        self.tools.validate_plan(plan)
        bound.check(write=True, admin=True)
        return plan
    def enqueue(self, token, plan):
        """Trusted application boundary; accepts only a locally prepared plan."""
        bound = self.policy.bind(token); bound.check(write=True, admin=True)
        if plan['profile'] != bound.principal.profile:
            raise PermissionError('Plan identity mismatch')
        payload = {'plan':plan,'cursor':0,'history':[], 'approved_step':None, 'results':{}, 'attempts':{}}
        identifier = uuid.uuid4().hex
        encoded = self._seal(payload)
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE'); bound.check(write=True,admin=True)
            db.execute('INSERT INTO intelligence_tasks_v1(id,profile,session_digest,session_token,state,updated,payload) VALUES(?,?,?,?,?,?,?)',
                       (identifier,bound.principal.profile,self.auth.token_hash(token),seal(token,self.auth.path.parent),'queued',time.time(),encoded))
        return self.get(token,identifier)
    def get(self, token, identifier):
        bound = self.policy.bind(token); principal = bound.check(admin=True)
        with self.auth.connect() as db:
            row = db.execute('SELECT state,payload FROM intelligence_tasks_v1 WHERE id=? AND profile=?',
                             (identifier,principal.profile)).fetchone()
        if row is None: raise PermissionError('Task unavailable')
        payload = self._payload(row[1]); bound.check(admin=True)
        return {'id':identifier,'state':row[0],'goal_verified':False,**payload}
    def list(self, token):
        bound = self.policy.bind(token); p = bound.check(admin=True)
        with self.auth.connect() as db:
            result = [dict(zip(('id','state','updated'),r)) for r in db.execute(
                'SELECT id,state,updated FROM intelligence_tasks_v1 WHERE profile=? ORDER BY updated DESC LIMIT 100',(p.profile,))]
        bound.check(admin=True)
        return result
    def approve(self, token, identifier, step_id, review_digest=None):
        bound = self.policy.bind(token); p = bound.check(write=True,admin=True)
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE'); bound.check(write=True,admin=True)
            row = db.execute('SELECT state,payload,session_token FROM intelligence_tasks_v1 WHERE id=? AND profile=?',(identifier,p.profile)).fetchone()
            if row is None or row[0]!='awaiting_approval': raise ValueError('Task is not awaiting approval')
            # Approval cannot revive an expired/revoked originating grant.
            self.policy.bind(unseal(row[2],self.auth.path.parent)).check(write=True,admin=True)
            payload = self._payload(row[1]); step = payload['plan']['plan']['steps'][payload['cursor']]
            if step['id'] != step_id: raise ValueError('Approval step mismatch')
            pending=payload.get('pending_action')
            if not pending or pending['step'] != step_id: raise ValueError('Pending review missing')
            if has_reference(step['inputs']) and review_digest is None: raise ValueError('Review the resolved inputs first')
            if review_digest is not None and review_digest != pending['digest']: raise ValueError('Review has changed')
            payload['approved_step'] = step_id
            payload['approved_digest'] = pending['digest']
            payload['history'].append({'event':'approved','step':step_id,'at':time.time()})
            db.execute("UPDATE intelligence_tasks_v1 SET state='queued',payload=?,updated=? WHERE id=?",
                       (seal(json.dumps(payload),self.auth.path.parent),time.time(),identifier))
    def cancel(self, token, identifier):
        bound = self.policy.bind(token); p = bound.check(write=True,admin=True)
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE'); bound.check(write=True,admin=True)
            count = db.execute("UPDATE intelligence_tasks_v1 SET state=CASE WHEN state='running' THEN 'cancelling' ELSE 'cancelled' END,updated=? WHERE id=? AND profile=? AND state IN ('queued','running','awaiting_approval')",
                               (time.time(),identifier,p.profile)).rowcount
        if count:
            with self._active_lock:
                active = self._active_tokens.get(identifier)
            if active is not None:
                active.cancel('owner requested cancellation')
        if not count: raise ValueError('Task unavailable or already terminal')
    def _finish(self, identifier, state, payload):
        active=_CLAIM.get()
        if active is None or active[0]!=identifier: return False
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT state FROM intelligence_tasks_v1 WHERE id=? AND claim=?",
                             (identifier, active[1])).fetchone()
            requested_state = state
            # Cancellation may arrive from a different runtime after a tool
            # resolves or before its attempt is persisted. Never revive that
            # work or promote it to success after the owner cancelled it.
            if (row is not None and row[0] == 'cancelling'
                    and state not in {'cancelled', 'revoked', 'interrupted', 'unverified'}):
                state = 'cancelled'
            updated = db.execute("""UPDATE intelligence_tasks_v1 SET state=?,payload=?,updated=?,ready_at=?
                WHERE id=? AND state IN ('running','cancelling') AND claim=?""",
                (state,self._seal(payload),time.time(),payload.get('retry_at',0) if state=='queued' else 0,
                 identifier,active[1])).rowcount == 1
            return updated and state == requested_state
    def recover(self):
        # Expired work is uncertain, never automatically replayed.
        with self.auth.connect() as db:
            db.execute("UPDATE intelligence_tasks_v1 SET state='interrupted',updated=?,claim=NULL WHERE state IN ('running','cancelling') AND lease_until<=?",(time.time(),time.time()))
            db.execute("UPDATE intelligence_tasks_v1 SET claim=NULL WHERE state NOT IN ('running','cancelling') AND lease_until<=?",(time.time(),))

    async def _drain_operation(self, operation, identifier):
        """Wait for the real adapter worker while keeping its lease current."""
        claim = _CLAIM.get()[1]
        next_renewal = time.monotonic()
        while not operation.done():
            await asyncio.wait((operation,), timeout=CONTROL_POLL_SECONDS)
            if not operation.done() and time.monotonic() >= next_renewal:
                with self.auth.connect() as db:
                    db.execute("UPDATE intelligence_tasks_v1 SET lease_until=? WHERE id=? AND state IN ('running','cancelling') AND claim=?",
                               (time.time()+LEASE_SECONDS,identifier,claim))
                next_renewal = time.monotonic()+LEASE_RENEW_SECONDS
        return await asyncio.gather(operation, return_exceptions=True)
    async def tick(self, task_id=None):
        self.recover()
        claim=uuid.uuid4().hex
        with self.auth.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            # Serialize tracked effects across native and dashboard workers.
            if db.execute('SELECT 1 FROM intelligence_tasks_v1 WHERE claim IS NOT NULL AND lease_until>? LIMIT 1',(time.time(),)).fetchone(): return False
            row=db.execute("SELECT id,session_token,payload FROM intelligence_tasks_v1 WHERE state='queued' AND ready_at<=? AND (? IS NULL OR id=?) ORDER BY updated LIMIT 1",(time.time(),task_id,task_id)).fetchone()
            if not row: return False
            db.execute("UPDATE intelligence_tasks_v1 SET state='running',updated=?,claim=?,lease_until=? WHERE id=?",(time.time(),claim,time.time()+LEASE_SECONDS,row[0]))
        context=_CLAIM.set((row[0],claim))
        try: return await self._execute(row)
        finally:
            with self.auth.connect() as db:
                db.execute('UPDATE intelligence_tasks_v1 SET claim=NULL,lease_until=0 WHERE id=? AND claim=?',(row[0],claim))
            _CLAIM.reset(context)
    async def _execute(self, row):
        identifier,encrypted_token,raw = row
        operation = None; bound = None; cancellation = CancellationToken()
        with self._active_lock:
            self._active_tokens[identifier] = cancellation
        try:
            payload = self._payload(raw)
        except Exception:
            # Retain unreadable ciphertext for diagnosis/restoration, isolate its failure.
            with self.auth.connect() as db:
                db.execute("UPDATE intelligence_tasks_v1 SET state='failed',updated=? WHERE id=? AND state='running' AND claim=?",(time.time(),identifier,_CLAIM.get()[1]))
            with self._active_lock:
                self._active_tokens.pop(identifier,None)
            return True
        try:
            bound = self.policy.bind(unseal(encrypted_token,self.auth.path.parent)); bound.check(write=True,admin=True)
            steps = payload['plan']['plan']['steps']; step = steps[payload['cursor']]
            if step['tool'] is None:
                payload['history'].append({'event':'unsupported_step','step':step['id']})
                self._finish(identifier,'blocked',payload); return True
            results=payload.setdefault('results',{})
            inputs=resolve(step['inputs'],results,step['depends_on'])
            tool = self.tools.get(step['tool'], inputs)
            fingerprint=digest(tool,inputs)
            if tool.approval and (payload['approved_step'] != step['id'] or payload.get('approved_digest')!=fingerprint):
                payload['approved_step']=None
                payload['pending_action']={'step':step['id'],'tool':step['tool'],'inputs':inputs,'digest':fingerprint}
                self._finish(identifier,'awaiting_approval',payload); return True
            payload['approved_step'] = None
            payload.pop('pending_action',None)
            payload.pop('retry_at',None)
            attempts=payload.setdefault('attempts',{})
            attempts[step['id']]=attempts.get(step['id'],0)+1
            payload['history'].append({'event':'attempted','step':step['id'],'at':time.time()})
            # Persist the attempt before any effect. A crash is then interrupted, not success.
            if not self._finish(identifier,'running',payload): return True
            bound.check(write=True,admin=True)
            cancellation.check()
            parameters = inspect.signature(tool.call).parameters
            if 'cancellation' in parameters:
                awaitable = tool.call(inputs,bound,cancellation=cancellation)
            else:
                awaitable = tool.call(inputs,bound)
            operation = asyncio.create_task(awaitable)
            deadline = time.monotonic()+tool.timeout
            next_renewal = time.monotonic()+LEASE_RENEW_SECONDS
            while not operation.done():
                await asyncio.wait((operation,),timeout=min(CONTROL_POLL_SECONDS, max(0, deadline-time.monotonic())))
                with self.auth.connect() as db:
                    task_state = db.execute('SELECT state FROM intelligence_tasks_v1 WHERE id=? AND claim=?',
                                            (identifier,_CLAIM.get()[1])).fetchone()
                if not task_state:
                    cancellation.cancel('task claim was lost')
                    if tool.cancellable and not operation.done():
                        operation.cancel()
                    await asyncio.gather(operation, return_exceptions=True)
                    return True
                if task_state[0] == 'cancelling':
                    cancellation.cancel('owner requested cancellation')
                if cancellation.cancelled:
                    if tool.cancellable and not operation.done():
                        operation.cancel()
                    await self._drain_operation(operation,identifier)
                    payload['history'].append({'event':'cancelled','reason':cancellation.reason,'at':time.time()})
                    self._finish(identifier,'cancelled',payload)
                    return True
                try:
                    bound.check(write=True,admin=True)
                except PermissionError:
                    cancellation.cancel('owner authorization revoked')
                    if tool.cancellable and not operation.done():
                        operation.cancel()
                    await self._drain_operation(operation,identifier)
                    raise
                # Cancellation and revocation are still checked every 100 ms;
                # only the lease heartbeat is less frequent. Rewriting its
                # 30-second expiry on every poll caused unnecessary WAL I/O.
                if time.monotonic() >= next_renewal:
                    with self.auth.connect() as db:
                        renewed=db.execute("UPDATE intelligence_tasks_v1 SET lease_until=? WHERE id=? AND state IN ('running','cancelling') AND claim=?",
                                           (time.time()+LEASE_SECONDS,identifier,_CLAIM.get()[1])).rowcount
                    if not renewed:
                        # The claim can change between the control read above
                        # and this heartbeat. Stop the actual adapter before
                        # returning; merely awaiting it in finally would leave
                        # cooperative workers running without cancellation.
                        cancellation.cancel('task claim was lost')
                        if tool.cancellable and not operation.done():
                            operation.cancel()
                        await asyncio.gather(operation, return_exceptions=True)
                        return True
                    next_renewal = time.monotonic()+LEASE_RENEW_SECONDS
                if not operation.done() and time.monotonic()>=deadline: raise TimeoutError('Tool deadline exceeded')
            result = await operation
            bound.check(write=True,admin=True)
            if isinstance(result,str) and (result.startswith('status=failed ') or
                                           result.startswith("Tool '")):
                payload['history'].append({'event':'failed','step':step['id'],'result':result[:16000],'at':time.time()})
                self._finish(identifier,'failed',payload)
                return True
            if tool.output_schema is not None: validate(result,tool.output_schema)
            verified = tool.verify is not None and tool.verify(inputs,result) is True
            # Cap stored untrusted output independently from completion evidence.
            if len(json.dumps(result)) > 32000:
                result = {'truncated':True,'text':json.dumps(result)[:16000]}
                verified=False
            payload['history'].append({'event':'verified' if verified else 'unverified','step':step['id'],
                                       'result':result,'at':time.time()})
            if not verified:
                self._finish(identifier,'unverified',payload)
            else:
                if tool.output_schema is not None: results[step['id']]=result
                payload['cursor']+=1
                self._finish(identifier,'steps_verified' if payload['cursor']==len(steps) else 'queued',payload)
        except TransientToolError:
            count=payload.get('attempts',{}).get(step['id'],0)
            retry=tool.retry_safe is True and not tool.approval and count<tool.max_attempts
            payload['history'].append({'event':'retry_scheduled' if retry else 'retry_exhausted','step':step['id'],'attempt':count,'at':time.time()})
            if retry: payload['retry_at']=time.time()+min(2,0.2*2**max(0,count-1))
            self._finish(identifier,'queued' if retry else 'failed',payload)
        except PermissionError:
            cancellation.cancel('owner authorization revoked')
            if operation is not None:
                if tool.cancellable:
                    if not operation.done(): operation.cancel()
                await self._drain_operation(operation,identifier)
            state='revoked'
            if bound is not None:
                try: bound.check(write=True,admin=True)
                except PermissionError: pass
                else:
                    state='blocked'
                    payload['history'].append({'event':'permission_denied','step':payload.get('cursor'),'at':time.time()})
            self._finish(identifier,state,payload)
        except ExecutionCancelled as exc:
            payload['history'].append({'event':'cancelled','reason':str(exc)[:160],'at':time.time()})
            terminal='revoked' if 'authorization revoked' in str(exc) else 'cancelled'
            self._finish(identifier,terminal,payload)
        except asyncio.CancelledError:
            cancellation.cancel('worker interrupted')
            if operation is not None:
                if tool.cancellable and not operation.done(): operation.cancel()
                await self._drain_operation(operation,identifier)
            self._finish(identifier,'interrupted',payload); raise
        except TimeoutError:
            cancellation.cancel('tool deadline exceeded')
            with self.auth.connect() as db:
                db.execute("UPDATE intelligence_tasks_v1 SET state='cancelling',updated=? WHERE id=? AND state='running' AND claim=?",
                           (time.time(),identifier,_CLAIM.get()[1]))
            if operation is not None:
                if tool.cancellable and not operation.done(): operation.cancel()
                await self._drain_operation(operation,identifier)
            payload['history'].append({'event':'timeout','effects':'unknown; inspect before retry'})
            self._finish(identifier,'unverified',payload)
        except Exception:
            cancellation.cancel('tool worker failed')
            if operation is not None:
                if tool.cancellable and not operation.done(): operation.cancel()
                await self._drain_operation(operation,identifier)
            payload['history'].append({'event':'failed','at':time.time()})
            self._finish(identifier,'failed',payload)
        finally:
            if operation is not None:
                if not operation.done() and tool.cancellable: operation.cancel()
                await asyncio.gather(operation,return_exceptions=True)
            with self._active_lock:
                self._active_tokens.pop(identifier,None)
        return True
    async def run(self):
        while True:
            progressed = await self.tick()
            # A completed step can leave the next step ready immediately.
            # Yield for fairness, but reserve polling delay for an idle queue.
            await asyncio.sleep(0 if progressed else .2)
