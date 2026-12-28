import asyncio
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.intelligence.runtime import Runtime, _CLAIM
from core.intelligence.tools import Tool,Tools,TransientToolError
from core.intelligence.documents import document_tools


def step(identifier,tool,inputs,dependencies=()):
    return {'id':identifier,'objective':'Observe actual result','tool':tool,'inputs':inputs,
            'depends_on':list(dependencies),'verification':'Check adapter evidence'}

def ref(identifier,*path):return {'$result':{'step':identifier,'path':list(path)}}

class Plan:
    def __init__(self,steps):self.steps=steps
    def complete(self,*args,**kwargs):return json.dumps({'goal':'Test result flow','assumptions':[],'steps':self.steps})

class DataflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.auth=OwnerAuth(Path(self.tmp.name)/'db')
        self.auth.enroll('dataflow testing password');self.token=self.auth.login('dataflow testing password')
        self.profiles=Profiles(self.auth);self.tools=Tools()
        for tool in document_tools():self.tools.add(tool)
        self.runtime=Runtime(self.auth,self.profiles,self.tools)
    def tearDown(self):self.tmp.cleanup()
    def create(self,steps):return self.runtime.create(self.token,'Test result flow',Plan(steps))['id']
    def tick(self):asyncio.run(self.runtime.tick())
    def approve(self,identifier):
        pending=self.runtime.get(self.token,identifier)['pending_action']
        self.runtime.approve(self.token,identifier,pending['step'],pending['digest'])
    def test_actual_create_read_copy_with_resolved_approval(self):
        task=self.create([step('a','task_document_create',{'name':'original.md','text':'Verified content'}),
                          step('b','task_document_read',{'name':ref('a','name')},['a']),
                          step('c','task_document_create',{'name':'copy.md','text':ref('b','text')},['b'])])
        self.tick();self.approve(task);self.tick();self.tick()
        pending=self.runtime.get(self.token,task)['pending_action']
        self.assertEqual(pending['inputs'],{'name':'original.md'})
        with self.assertRaises(ValueError):self.runtime.approve(self.token,task,'b')
        with self.assertRaises(ValueError):self.runtime.approve(self.token,task,'b','stale-digest')
        self.approve(task);self.tick();self.tick()
        pending=self.runtime.get(self.token,task)['pending_action']
        self.assertEqual(pending['inputs']['text'],'Verified content')
        self.approve(task);self.tick()
        result=self.runtime.get(self.token,task)
        self.assertEqual(result['state'],'steps_verified');self.assertFalse(result['goal_verified'])
        self.assertEqual((self.auth.path.parent/'task_documents'/'copy.md').read_text(),'Verified content')
        self.assertEqual(result['results']['a']['sha256'],result['results']['c']['sha256'])
    def test_reference_dependency_path_and_type_are_strict(self):
        first=step('a','task_document_create',{'name':'a.md','text':'content'})
        for reference,deps in [(ref('foreign','name'),['a']),(ref('a','name'),[]),(ref('a','unknown'),['a']),(ref('a','bytes'),['a']),({'$result':{'step':'a','path':['name']},'approved':True},['a'])]:
            with self.subTest(reference=reference),self.assertRaises(ValueError):
                self.create([first,step('b','task_document_read',{'name':reference},deps)])
    def test_unverified_source_cannot_supply_result(self):
        self.tools.items['task_document_create'].verify=None
        with self.assertRaises(ValueError):self.create([step('a','task_document_create',{'name':'a.md','text':'x'}),step('b','task_document_read',{'name':ref('a','name')},['a'])])
    def test_result_text_is_data_not_an_instruction_or_recursive_reference(self):
        literal='{"$result":{"step":"foreign","path":["secret"]}}'
        task=self.create([step('a','task_document_create',{'name':'a.md','text':literal}),step('b','task_document_read',{'name':'a.md'}),step('c','task_document_create',{'name':'b.md','text':ref('b','text')},['b'])])
        for _ in range(3):self.tick();self.approve(task);self.tick()
        self.assertEqual((self.auth.path.parent/'task_documents'/'b.md').read_text(),literal)
    def test_malformed_output_cannot_become_verified(self):
        async def bad(inputs,bound):return {'wrong':'format'}
        self.tools.items['task_document_create'].call=bad
        task=self.create([step('a','task_document_create',{'name':'a.md','text':'x'})])
        self.tick();self.approve(task);self.tick()
        result=self.runtime.get(self.token,task)
        self.assertEqual(result['state'],'failed');self.assertEqual(result['results'],{})
    def test_nonboolean_verifier_does_not_certify_results(self):
        self.tools.items['task_document_create'].verify=lambda i,r:'yes'
        task=self.create([step('a','task_document_create',{'name':'a.md','text':'x'})])
        self.tick();self.approve(task);self.tick()
        self.assertEqual(self.runtime.get(self.token,task)['state'],'unverified')
    def test_safe_retry_survives_runtime_reopen_and_is_bounded(self):
        calls=[]
        async def read(inputs,bound):
            calls.append(1)
            if len(calls)==1:raise TransientToolError('temporary read failure')
            return Path(__file__).stat().st_size
        self.tools.add(Tool('safe','Read test metadata',{'type':'object','properties':{}},read,approval=False,
                            verify=lambda i,r:r>0,output_schema={'type':'integer'},retry_safe=True,max_attempts=2))
        task=self.create([step('a','safe',{})]);self.tick()
        self.assertEqual(self.runtime.get(self.token,task)['state'],'queued')
        self.assertFalse(asyncio.run(self.runtime.tick())) # backoff is persisted
        with self.auth.connect() as db:db.execute('UPDATE intelligence_tasks_v1 SET ready_at=0 WHERE id=?',(task,))
        self.runtime=Runtime(self.auth,self.profiles,self.tools);self.tick()
        self.assertEqual(self.runtime.get(self.token,task)['state'],'steps_verified');self.assertEqual(len(calls),2)
        async def always(inputs,bound):raise TransientToolError('still unavailable')
        self.tools.items['safe'].call=always
        task=self.create([step('a','safe',{})]);self.tick()
        with self.auth.connect() as db:db.execute('UPDATE intelligence_tasks_v1 SET ready_at=0 WHERE id=?',(task,))
        self.tick();self.tick()
        self.assertEqual(self.runtime.get(self.token,task)['state'],'failed')
        self.assertEqual(self.runtime.get(self.token,task)['attempts']['a'],2)
    def test_side_effecting_tool_cannot_enable_auto_retry(self):
        with self.assertRaises(ValueError):self.tools.add(Tool('unsafe','Effect',{},None,approval=True,retry_safe=True,max_attempts=2))
    def test_revocation_during_retry_backoff_stops_work(self):
        calls=[]
        async def unavailable(i,b):calls.append(1);raise TransientToolError()
        self.tools.add(Tool('retry','Read',{'type':'object','properties':{}},unavailable,approval=False,retry_safe=True,max_attempts=2))
        task=self.create([step('a','retry',{})]);self.tick();self.auth.revoke(self.token)
        with self.auth.connect() as db:db.execute('UPDATE intelligence_tasks_v1 SET ready_at=0 WHERE id=?',(task,))
        self.tick();replacement=self.auth.login('dataflow testing password')
        self.assertEqual(self.runtime.get(replacement,task)['state'],'revoked');self.assertEqual(len(calls),1)
    def test_concurrent_workers_do_not_overlap_effects(self):
        async def run():
            started=asyncio.Event();release=asyncio.Event();calls=[]
            async def tool(i,b):calls.append(1);started.set();await release.wait();return 'observed'
            self.tools.add(Tool('one','One effect',{'type':'object','properties':{}},tool,approval=False,verify=lambda i,r:True))
            a=self.create([step('a','one',{})]);b=self.create([step('b','one',{})])
            worker=asyncio.create_task(self.runtime.tick(a));await started.wait()
            other=Runtime(self.auth,self.profiles,self.tools)
            other.recover() # must not interrupt a live claim
            self.assertFalse(await other.tick(b));self.assertEqual(len(calls),1)
            release.set();await worker;self.assertTrue(await other.tick(b));self.assertEqual(len(calls),2)
        asyncio.run(run())
    def test_real_worker_process_death_is_recovered_without_replay(self):
        async def unused(i,b):return None
        self.tools.add(Tool('crash','Test process death',{'type':'object','properties':{}},unused,approval=False))
        task=self.create([step('a','crash',{})])
        code='''import asyncio,os,sys
from pathlib import Path
from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.intelligence.tools import Tool,Tools
import core.intelligence.runtime as runtime
runtime.LEASE_SECONDS=.05
async def crash(i,b):os._exit(7)
a=OwnerAuth(Path(sys.argv[1]));t=Tools();t.add(Tool('crash','Crash',{'type':'object','properties':{}},crash,approval=False))
asyncio.run(runtime.Runtime(a,Profiles(a),t).tick(sys.argv[2]))
'''
        process=subprocess.run([sys.executable,'-c',code,str(self.auth.path),task],timeout=10,capture_output=True)
        self.assertEqual(process.returncode,7,process.stderr.decode())
        time.sleep(.1);self.assertFalse(asyncio.run(self.runtime.tick()))
        result=self.runtime.get(self.token,task)
        self.assertEqual(result['state'],'interrupted');self.assertEqual(result['attempts']['a'],1)
    def test_stale_worker_cannot_publish_after_recovery(self):
        task=self.create([step('a','task_document_read',{'name':'missing.md'})])
        with self.auth.connect() as db:db.execute("UPDATE intelligence_tasks_v1 SET state='running',claim='stale',lease_until=0 WHERE id=?",(task,))
        self.runtime.recover();context=_CLAIM.set((task,'stale'))
        try:self.assertFalse(self.runtime._finish(task,'steps_verified',{}))
        finally:_CLAIM.reset(context)
        self.assertEqual(self.runtime.get(self.token,task)['state'],'interrupted')
    def test_old_schema_pending_review_is_rebuilt_without_execution(self):
        from memory.vault import seal
        task=self.create([step('a','task_document_create',{'name':'legacy.md','text':'preserved'})]);self.tick()
        with self.auth.connect() as db:
            row=list(db.execute('SELECT id,profile,session_digest,session_token,state,updated,payload FROM intelligence_tasks_v1 WHERE id=?',(task,)).fetchone())
            payload=self.runtime._payload(row[-1]);payload.pop('pending_action');row[-1]=seal(json.dumps(payload),self.auth.path.parent)
            db.execute('DROP TABLE intelligence_tasks_v1')
            db.execute('CREATE TABLE intelligence_tasks_v1(id TEXT PRIMARY KEY,profile TEXT NOT NULL,session_digest TEXT NOT NULL,session_token TEXT NOT NULL,state TEXT NOT NULL,updated REAL NOT NULL,payload TEXT NOT NULL)')
            db.execute('INSERT INTO intelligence_tasks_v1 VALUES(?,?,?,?,?,?,?)',row)
        self.runtime=Runtime(self.auth,self.profiles,self.tools)
        self.assertEqual(self.runtime.get(self.token,task)['state'],'queued');self.tick()
        result=self.runtime.get(self.token,task)
        self.assertEqual(result['state'],'awaiting_approval')
        self.assertEqual(result['pending_action']['inputs']['text'],'preserved')
        self.assertFalse((self.auth.path.parent/'task_documents'/'legacy.md').exists())
    def test_profile_cannot_approve_a_materialized_action(self):
        task=self.create([step('a','task_document_create',{'name':'owner.md','text':'private'})]);self.tick()
        guest=self.profiles.delegate(self.token,self.profiles.create(self.token,'guest'),True)
        pending=self.runtime.get(self.token,task)['pending_action']
        with self.assertRaises(PermissionError):self.runtime.approve(guest,task,'a',pending['digest'])
        with self.assertRaises(PermissionError):self.runtime.get(guest,task)
    def test_expired_review_source_is_not_implicitly_reauthorized(self):
        task=self.create([step('a','task_document_create',{'name':'owner.md','text':'private'})]);self.tick()
        pending=self.runtime.get(self.token,task)['pending_action']
        with self.auth.connect() as db:db.execute('UPDATE owner_sessions_v1 SET expires=0 WHERE digest=?',(self.auth.token_hash(self.token),))
        replacement=self.auth.login('dataflow testing password')
        with self.assertRaises(PermissionError):self.runtime.approve(replacement,task,'a',pending['digest'])
    def test_native_callback_observes_completion_claimed_by_another_worker(self):
        from unittest.mock import patch
        from actions.task_assistant import task_assistant
        task=self.create([step('a','task_document_create',{'name':'worker.md','text':'observed'})]);self.tick()
        original=Runtime.tick
        other=Runtime(self.auth,self.profiles,self.tools)
        background=[];notifications=[]
        async def competing(instance,task_id=None):
            background.append(asyncio.create_task(original(other,task_id)))
            return False
        with patch('actions.task_assistant.default_tools',return_value=self.tools),patch('core.confirm.request',return_value='pending') as confirm:
            task_assistant({'operation':'resume','id':task},authority=self.runtime.policy.bind(self.token),speak=notifications.append)
            with patch.object(Runtime,'tick',competing):response=json.loads(confirm.call_args.args[3]())
        self.assertEqual(response['state'],'steps_verified')
        self.assertEqual(len(notifications),1)
        self.assertEqual((self.auth.path.parent/'task_documents'/'worker.md').read_text(),'observed')
        self.assertTrue(all(f.done() for f in background))
