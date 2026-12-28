import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.intelligence.runtime import Runtime
from core.intelligence.tools import Tools,Tool,validate

class Model:
    def __init__(self,tool='probe',inputs=None,steps=1): self.tool,self.inputs,self.steps=tool,inputs or {},steps
    def complete(self,*args,**kwargs):
        return json.dumps({'goal':'inspect','assumptions':[],'steps':[{'id':str(i),'objective':'Inspect',
            'tool':self.tool,'inputs':self.inputs,'depends_on':[str(i-1)] if i else [],'verification':'Read observed evidence'} for i in range(self.steps)]})

class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.auth=OwnerAuth(Path(self.tmp.name)/'db')
        self.auth.enroll('runtime test password');self.token=self.auth.login('runtime test password');self.profiles=Profiles(self.auth)
        self.calls=0; self.tools=Tools()
        async def probe(inputs,bound):
            bound.check(admin=True); self.calls+=1
            # Real harmless OS observation, not a mocked success response.
            return {'size':Path(__file__).stat().st_size}
        self.tools.add(Tool('probe','Inspect test file size',{'type':'object','properties':{}},probe,
                            approval=True,verify=lambda i,r:r['size']>0))
        self.runtime=Runtime(self.auth,self.profiles,self.tools)
    def tearDown(self):self.tmp.cleanup()
    def create(self,model=None):return self.runtime.create(self.token,'inspect',model or Model())['id']
    def tick(self):asyncio.run(self.runtime.tick())
    def test_review_exact_step_then_verified_multistep_execution(self):
        task=self.create(Model(steps=2));self.tick();self.assertEqual(self.calls,0)
        with self.assertRaises(ValueError):self.runtime.approve(self.token,task,'foreign')
        self.runtime.approve(self.token,task,'0');self.tick();self.tick()
        self.assertEqual(self.calls,1);self.assertEqual(self.runtime.get(self.token,task)['state'],'awaiting_approval')
        self.runtime.approve(self.token,task,'1');self.tick()
        result=self.runtime.get(self.token,task);self.assertEqual(result['state'],'steps_verified');self.assertFalse(result['goal_verified']);self.assertEqual(self.calls,2)
        self.assertEqual(len([e for e in result['history'] if e['event']=='verified']),2)
        self.assertNotIn(b'Inspect test file size',self.auth.path.read_bytes())
    def test_cannot_invent_approval_or_cross_profile_access(self):
        task=self.create();profile=self.profiles.create(self.token,'guest');guest=self.profiles.delegate(self.token,profile,True)
        with self.assertRaises(PermissionError):self.runtime.get(guest,task)
        with self.assertRaises(PermissionError):self.runtime.approve(guest,task,'0')
        with self.assertRaises(ValueError):self.create(Model(inputs={'approved':True}))
        self.assertEqual(self.calls,0)
    def test_origin_revocation_cannot_be_reapproved_by_new_session(self):
        task=self.create();self.tick();self.auth.revoke(self.token)
        second=self.auth.login('runtime test password')
        with self.assertRaises(PermissionError):self.runtime.approve(second,task,'0')
        self.assertEqual(self.calls,0)
    def test_cancel_prevents_execution_and_replay(self):
        task=self.create();self.runtime.cancel(self.token,task);self.tick()
        self.assertEqual(self.calls,0);self.assertEqual(self.runtime.get(self.token,task)['state'],'cancelled')
    def test_cancellation_during_verification_cannot_become_success(self):
        task=self.create();self.tick();self.runtime.approve(self.token,task,'0')
        def cancelled_verify(inputs,result):
            self.runtime.cancel(self.token,task)
            return True
        self.tools.items['probe'].verify=cancelled_verify
        self.tick()
        self.assertEqual(self.calls,1)
        self.assertEqual(self.runtime.get(self.token,task)['state'],'cancelled')
        self.tick()
        self.assertEqual(self.calls,1)
    def test_cancellation_before_attempt_is_not_revived(self):
        from unittest.mock import patch
        task=self.create();self.tick();self.runtime.approve(self.token,task,'0')
        original_finish=self.runtime._finish
        def cancel_before_finish(identifier,state,payload):
            if state=='running':
                self.runtime.cancel(self.token,task)
            return original_finish(identifier,state,payload)
        with patch.object(self.runtime,'_finish',side_effect=cancel_before_finish):self.tick()
        self.assertEqual(self.calls,0)
        self.assertEqual(self.runtime.get(self.token,task)['state'],'cancelled')
    def test_unreadable_task_does_not_leak_active_cancellation_token(self):
        task=self.create()
        with self.auth.connect() as db:
            db.execute('UPDATE intelligence_tasks_v1 SET payload=? WHERE id=?',('unreadable',task))
        self.tick()
        self.assertNotIn(task,self.runtime._active_tokens)
        with self.auth.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM intelligence_tasks_v1 WHERE id=?',(task,)).fetchone()[0],'failed')
    def test_unverified_text_never_completes_or_runs_next_step(self):
        self.tools.items['probe'].verify=None
        task=self.create(Model(steps=2));self.tick();self.runtime.approve(self.token,task,'0');self.tick();self.tick()
        self.assertEqual(self.runtime.get(self.token,task)['state'],'unverified');self.assertEqual(self.calls,1)
    def test_restart_marks_uncertain_work_interrupted(self):
        task=self.create()
        with self.auth.connect() as db:db.execute("UPDATE intelligence_tasks_v1 SET state='running' WHERE id=?",(task,))
        reopened=Runtime(self.auth,self.profiles,self.tools);reopened.recover();asyncio.run(reopened.tick())
        self.assertEqual(reopened.get(self.token,task)['state'],'interrupted');self.assertEqual(self.calls,0)
    def test_timeout_and_cancellation_stop_async_adapter(self):
        stopped=[]
        async def slow(inputs,bound):
            try:await asyncio.sleep(10)
            finally:stopped.append(True)
        self.tools.items['probe'].call=slow;self.tools.items['probe'].timeout=.01;self.tools.items['probe'].cancellable=True
        task=self.create();self.tick();self.runtime.approve(self.token,task,'0');self.tick()
        self.assertEqual(self.runtime.get(self.token,task)['state'],'unverified');self.assertTrue(stopped)
    def test_revocation_during_operation(self):
        stopped=[]
        async def slow(inputs,bound):
            try:
                self.auth.revoke(self.token);await asyncio.sleep(5)
            finally:stopped.append(True)
        self.tools.items['probe'].call=slow
        task=self.create();self.tick();self.runtime.approve(self.token,task,'0');self.tick()
        second=self.auth.login('runtime test password')
        self.assertEqual(self.runtime.get(second,task)['state'],'revoked');self.assertTrue(stopped)
    def test_strict_schema(self):
        schema={'type':'OBJECT','properties':{'n':{'type':'INTEGER'}},'required':['n']}
        for value in ({},{'n':True},{'n':1,'extra':0}):
            with self.assertRaises(ValueError):validate(value,schema)
    def test_apple_mail_values_are_not_script_source(self):
        from core.intelligence.communications import mail
        from core.authorization import Authorization
        from unittest.mock import patch,AsyncMock,Mock
        process=Mock(returncode=0,stdout=b'Accepted');process.communicate=AsyncMock(return_value=(b'Accepted',b''))
        with patch('core.intelligence.communications.platform.system',return_value='Darwin'),patch('core.sandbox.arun',new_callable=AsyncMock,return_value=process) as launch:
            result=asyncio.run(mail({'operation':'send','recipient':'test@example.invalid','body':'" & do shell script "danger'},
                                    self.runtime.policy.bind(self.token)))
            command=launch.call_args.args[0]
            self.assertNotIn('danger',command[2]);self.assertIn('danger',command[-1]);self.assertFalse(result['delivery_verified'])
    def test_api_requires_auth_and_keeps_review_separate(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard.execution_api import install
        from unittest.mock import patch
        app=FastAPI();install(app,self.auth,self.profiles,self.tools)
        with TestClient(app) as client:
            self.assertEqual(client.post('/api/execution/tasks',json={'goal':'inspect'}).status_code,403)
            with patch('core.intelligence.ConfiguredModel.complete',return_value=Model().complete()):
                response=client.post('/api/execution/tasks',headers={'Authorization':'Bearer '+self.token},json={'goal':'inspect'})
                self.assertEqual(response.status_code,200,response.text)
                self.assertFalse(response.json()['plan']['completed'])
    def test_whatsapp_native_draft_does_not_send(self):
        from core.intelligence.communications import whatsapp_draft
        from unittest.mock import patch,AsyncMock,Mock
        process=Mock(returncode=0);process.communicate=AsyncMock(return_value=(b'',b''))
        with patch('core.intelligence.communications.platform.system',return_value='Darwin'),patch('core.sandbox.arun',new_callable=AsyncMock,return_value=process) as launch:
            result=asyncio.run(whatsapp_draft({'phone':'+12025550123','text':'Draft & question?'},self.runtime.policy.bind(self.token)))
            command=launch.call_args.args[0]
            self.assertEqual(command[:3],['/usr/bin/open','-a','WhatsApp'])
            self.assertIn('text=Draft+%26+question%3F',command[3]);self.assertFalse(result['sent'])
            with self.assertRaises(ValueError):asyncio.run(whatsapp_draft({'phone':'some contact','text':'hello'},self.runtime.policy.bind(self.token)))
    def test_encrypted_origin_session_not_exposed_in_results(self):
        task=self.create()
        self.assertNotIn(self.token,json.dumps(self.runtime.get(self.token,task)))
        self.assertNotIn(self.token.encode(),self.auth.path.read_bytes())
    def test_real_document_creation_verification_and_overwrite_denial(self):
        from core.intelligence.documents import document_tools
        for tool in document_tools():self.tools.add(tool)
        task=self.create(Model('task_document_create',{'name':'result.md','text':'# Actual document\n'}))
        self.tick();self.runtime.approve(self.token,task,'0');self.tick()
        result=self.runtime.get(self.token,task)
        self.assertEqual(result['state'],'steps_verified')
        self.assertEqual((self.auth.path.parent/'task_documents'/'result.md').read_text(),'# Actual document\n')
        again=self.create(Model('task_document_create',{'name':'result.md','text':'Overwrite'}))
        self.tick();self.runtime.approve(self.token,again,'0');self.tick()
        self.assertEqual(self.runtime.get(self.token,again)['state'],'failed')
        self.assertEqual((self.auth.path.parent/'task_documents'/'result.md').read_text(),'# Actual document\n')
    def test_document_path_escape_rejected(self):
        from core.intelligence.documents import create
        for name in ('../outside.txt','/tmp/outside.txt','secret.pdf'):
            with self.assertRaises(ValueError):asyncio.run(create({'name':name,'text':'no'},self.runtime.policy.bind(self.token)))
    def test_cancellation_during_attempt_persistence_prevents_dispatch(self):
        from unittest.mock import patch
        task=self.create();self.tick();self.runtime.approve(self.token,task,'0')
        finish=self.runtime._finish
        def cancel_first(identifier,state,payload):
            if state=='running':self.runtime.cancel(self.token,identifier)
            return finish(identifier,state,payload)
        with patch.object(self.runtime,'_finish',side_effect=cancel_first):self.tick()
        self.assertEqual(self.calls,0)
        self.assertEqual(self.runtime.get(self.token,task)['state'],'cancelled')
    def test_damaged_task_does_not_stop_the_worker_queue(self):
        first=self.create();second=self.create()
        with self.auth.connect() as db:db.execute('UPDATE intelligence_tasks_v1 SET payload=? WHERE id=?',('damaged',first))
        self.tick();self.tick()
        with self.auth.connect() as db:self.assertEqual(db.execute('SELECT state FROM intelligence_tasks_v1 WHERE id=?',(first,)).fetchone()[0],'failed')
        self.assertEqual(self.runtime.get(self.token,second)['state'],'awaiting_approval')
    def test_legacy_failure_is_failed_and_not_unverified(self):
        async def failure(inputs,bound):return 'status=failed action=probe reason=unavailable'
        self.tools.items['probe'].call=failure;self.tools.items['probe'].verify=None
        task=self.create();self.tick();self.runtime.approve(self.token,task,'0');self.tick()
        self.assertEqual(self.runtime.get(self.token,task)['state'],'failed')
    def test_unavailable_tool_not_advertised_or_dispatched(self):
        self.tools.items['probe'].unavailable=lambda:'Dependency unavailable'
        self.assertEqual(self.tools.catalog(),[])
        self.assertEqual(self.tools.status()[0]['availability'],'unavailable')
        self.assertFalse(self.tools.status()[0]['live_verified'])
        with self.assertRaises(ValueError):self.tools.get('probe',{})
    def test_strict_registry_dispatch_preserves_errors_and_empty_results(self):
        from core.action_loader import ActionRegistry,ActionRecord
        def broken(parameters):raise RuntimeError('expected failure')
        def empty(parameters):return None
        registry=ActionRegistry({'broken':ActionRecord('broken',handler=broken,valid=True),
                                 'empty':ActionRecord('empty',handler=empty,valid=True)},lambda _:None)
        context={'authority':self.runtime.policy.bind(self.token)}
        with self.assertRaises(RuntimeError):registry.dispatch('broken',{},context)
        self.assertIsNone(registry.dispatch('empty',{},context))
        self.assertTrue(registry.run('empty',{},context).startswith('status=unverified'))
    def test_native_context_reaches_existing_tool_handler(self):
        from core.action_loader import ActionRegistry,ActionRecord
        from core.intelligence.tools import default_tools
        from unittest.mock import patch
        marker=object();observed=[]
        def handler(parameters,player):observed.append(player);return 'observation'
        registry=ActionRegistry({'test_context':ActionRecord('test_context',description='Context test',handler=handler,valid=True)},lambda _:None)
        with patch('core.action_loader.discover_actions',return_value=registry):tools=default_tools({'player':marker})
        asyncio.run(tools.get('test_context',{}).call({},self.runtime.policy.bind(self.token)))
        self.assertEqual(observed,[marker])
    def test_native_resume_reissues_review_and_advances_real_task(self):
        from actions.task_assistant import task_assistant
        from unittest.mock import patch
        task=self.create();self.tick()
        notifications=[]
        with patch('actions.task_assistant.default_tools',return_value=self.tools),patch('core.confirm.request',return_value='pending') as confirm:
            result=task_assistant({'operation':'resume','id':task},authority=self.runtime.policy.bind(self.token),speak=notifications.append)
            self.assertEqual(result,'pending');self.assertEqual(self.calls,0)
            response=json.loads(confirm.call_args.args[3]())
            self.assertEqual(response['state'],'steps_verified');self.assertEqual(self.calls,1)
            self.assertEqual(len(notifications),1)
            self.assertIn('UNTRUSTED source=task_execution',notifications[0])
            self.assertIn('"goal_verified": false',notifications[0])
    def test_planning_timeout_never_enqueues_late_work(self):
        import time
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard.execution_api import install
        from unittest.mock import patch
        app=FastAPI();install(app,self.auth,self.profiles,self.tools)
        def delayed(*args,**kwargs):time.sleep(.1);return Model().complete()
        with TestClient(app) as client,patch('dashboard.execution_api.PLANNING_TIMEOUT_SECONDS',.01),patch('core.intelligence.ConfiguredModel.complete',side_effect=delayed):
            headers={'Authorization':'Bearer '+self.token}
            response=client.post('/api/execution/tasks',headers=headers,json={'goal':'inspect'})
            self.assertEqual(response.status_code,504,response.text)
            time.sleep(.2)
            self.assertEqual(client.get('/api/execution/tasks',headers=headers).json(),[])
            self.assertEqual(self.calls,0)
    def test_numeric_and_size_constraints_are_enforced(self):
        for value,schema in [(float('nan'),{'type':'NUMBER'}),(11,{'type':'INTEGER','maximum':10}),
                             ('large',{'type':'STRING','maxLength':2}),([1,2],{'type':'ARRAY','items':{'type':'INTEGER'},'maxItems':1})]:
            with self.assertRaises(ValueError):validate(value,schema)
    def test_tool_size_uses_the_same_unicode_representation_as_voice(self):
        from core.voice_tools import encode_tool_args

        schema = {'type': 'OBJECT', 'properties': {'message': {'type': 'STRING'}}, 'required': ['message']}
        args = {'message': 'नमस्ते। ' * 1200}
        validate(args, schema)
        self.assertIn('नमस्ते', encode_tool_args(args))
        oversized = {'message': 'न' * 32_000}
        with self.assertRaises(ValueError):
            validate(oversized, schema)
        with self.assertRaises(ValueError):
            encode_tool_args(oversized)
    def test_tool_permission_denial_is_not_session_revocation(self):
        async def denied(inputs,bound):raise PermissionError('OS permission unavailable')
        self.tools.items['probe'].call=denied
        task=self.create();self.tick();self.runtime.approve(self.token,task,'0');self.tick()
        self.assertEqual(self.runtime.get(self.token,task)['state'],'blocked')
        self.assertTrue(self.auth.valid(self.token))
    def test_malformed_availability_is_fail_closed(self):
        for result in (False,True,0,{},''):
            self.tools.items['probe'].unavailable=lambda result=result:result
            self.assertEqual(self.tools.catalog(),[])
            with self.assertRaises(ValueError):self.tools.get('probe',{})
    def test_malformed_api_json_returns_validation_error(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard.execution_api import install
        app=FastAPI();install(app,self.auth,self.profiles,self.tools)
        with TestClient(app) as client:
            headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'}
            for path in ('/api/execution/tasks','/api/execution/tasks/fake/approve'):
                self.assertEqual(client.post(path,headers=headers,content='{').status_code,422)
                self.assertEqual(client.post(path,headers=headers,json=[]).status_code,422)
