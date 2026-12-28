import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.authorization import Authorization
from core.intelligence import Intelligence,ConfiguredModel,assess
from dashboard.server import DashboardServer

class Model:
    def __init__(self,value): self.value=value; self.calls=0
    def complete(self,prompt,**kwargs): self.calls+=1; return json.dumps(self.value)

class IntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.auth=OwnerAuth(Path(self.tmp.name)/'db')
        self.auth.enroll('intelligence test password'); self.token=self.auth.login('intelligence test password')
        self.profiles=Profiles(self.auth); self.bound=Authorization(self.auth,self.profiles).bind(self.token)
        self.value={'goal':'inspect','assumptions':[],'steps':[{'id':'one','objective':'Inspect status','tool':None,'inputs':{},'depends_on':[],'verification':'Read returned status'}]}
    def tearDown(self): self.tmp.cleanup()
    def test_valid_plan_never_claims_execution(self):
        model=Model(self.value); result=Intelligence(model).plan(self.bound,'inspect')
        self.assertEqual(result['status'],'proposed'); self.assertFalse(result['completed'])
        self.assertFalse(result['execution_authorized']); self.assertEqual(model.calls,1)
    def test_reject_invented_tools_cycles_and_permissions(self):
        for change in ({'tool':'invented'},{'depends_on':['one']},{'verification':''},{'approved':True}):
            value=json.loads(json.dumps(self.value)); value['steps'][0].update(change)
            with self.subTest(change=change),self.assertRaises(ValueError): Intelligence(Model(value)).plan(self.bound,'inspect')
    def test_revoked_session_does_not_call_provider(self):
        model=Model(self.value); self.auth.revoke(self.token)
        with self.assertRaises(PermissionError): Intelligence(model).plan(self.bound,'inspect')
        self.assertEqual(model.calls,0)
    def test_evidence_required_for_success(self):
        self.assertEqual(assess(attempted=True,verified=True,evidence=[]).status,'unverified')
        self.assertEqual(assess(attempted=True,verified=True,evidence=['file reopened']).status,'verified')
        self.assertEqual(assess(attempted=True,verified=True,evidence=['file'],failed=True).status,'failed')
    def test_configured_model_reuses_routing(self):
        with patch('core.gemini.text',return_value='{}') as call:
            ConfiguredModel().complete('prompt',timeout=10,complexity='complex')
            self.assertEqual(call.call_args.kwargs['tier'],'smart')
    def test_real_api_wiring_with_mocked_inference(self):
        with TestClient(DashboardServer(auth=self.auth).app,base_url='https://testserver') as client:
            self.assertEqual(client.post('/api/intelligence/plan',json={'goal':'inspect'}).status_code,401)
            with patch('core.intelligence.ConfiguredModel.complete',return_value=json.dumps(self.value)),patch('core.action_loader.discover_actions') as discover,patch('memory.memory_manager.search_memory',return_value=''):
                discover.return_value.get_tool_declarations.return_value=[]
                response=client.post('/api/intelligence/plan',headers={'Authorization':'Bearer '+self.token},json={'goal':'inspect'})
                self.assertEqual(response.status_code,200,response.text)
                self.assertFalse(response.json()['completed'])
    def test_bounded_context_preserves_sources(self):
        from core.intelligence import WorkingContext
        context=WorkingContext(2)
        for n in range(3): context.observe(str(n),'test observation')
        self.assertEqual([e['observation'] for e in context.snapshot()],['1','2'])
        snapshot=context.snapshot(); snapshot[0]['observation']='changed'
        self.assertEqual(context.snapshot()[0]['observation'],'1')

    def test_real_memory_round_trip_requires_confirmation(self):
        from core.intelligence import remember_confirmed
        from memory import memory_manager
        path=Path(self.tmp.name)/'long_term.json'
        with patch.object(memory_manager,'MEMORY_PATH',path):
            with self.assertRaises(PermissionError): remember_confirmed(self.bound,'test_fact','memory round trip')
            self.assertFalse(path.exists())
            remember_confirmed(self.bound,'test_fact','memory round trip',confirmed=True)
            self.assertTrue(path.exists())
            self.assertIn('memory round trip',memory_manager.search_memory('round trip'))
