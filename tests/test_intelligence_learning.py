import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from core.owner_auth import OwnerAuth
from core.profiles import Profiles
from core.authorization import Authorization
from core.intelligence import ConfiguredModel,ProviderFailure,Intelligence
from core.intelligence.learning import Learning
from core.intelligence.retrieval import rank,retrieve

class LearningTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.auth=OwnerAuth(Path(self.tmp.name)/'db')
        self.auth.enroll('learning test password'); self.owner=self.auth.login('learning test password')
        self.profiles=Profiles(self.auth); policy=Authorization(self.auth,self.profiles)
        self.tokens=[self.profiles.delegate(self.owner,self.profiles.create(self.owner,n),True) for n in ('A','B')]
        self.a,self.b=[policy.bind(t) for t in self.tokens]; self.learning=Learning(self.auth)
    def tearDown(self): self.tmp.cleanup()
    def test_semantic_related_words_rank_over_irrelevant(self):
        rows=rank('repair automobile',[{'id':'a','text':'fix car fault'},{'id':'b','text':'calendar appointment'}])
        self.assertEqual(rows[0]['id'],'a'); self.assertGreater(rows[0]['score'],0)
    def test_hindi_query_matches_local_and_english_project_context(self):
        self.profiles.resource(self.tokens[0], 'project', payload={'note': 'मरम्मत का दस्तावेज़'})
        self.profiles.resource(self.tokens[0], 'project', payload={'note': 'vehicle repair document'})
        self.profiles.resource(self.tokens[1], 'project', payload={'note': 'private मरम्मत दस्तावेज़'})
        rows = retrieve(self.a, self.profiles, 'मुझे मरम्मत का दस्तावेज़ बताओ')
        self.assertEqual(len(rows), 2)
        self.assertIn('मरम्मत', rows[0]['text'])
        self.assertIn('vehicle repair document', rows[1]['text'])
    def test_memory_scope_before_ranking(self):
        self.profiles.resource(self.tokens[0],'memory',payload={'note':'repair automobile engine'})
        self.assertTrue(retrieve(self.a,self.profiles,'fix car',self.learning))
        self.assertEqual(retrieve(self.b,self.profiles,'fix car',self.learning),[])
    def test_untrusted_success_never_learns(self):
        with self.assertRaises(ValueError): self.learning.record_attempt(self.a,'successful','model says done')
        for state in ('failed','incomplete','unverified'): self.learning.record_attempt(self.a,state,'model says done')
        self.assertEqual(self.learning.lessons(self.a),[])
        self.assertEqual(len(self.learning.history(self.a)),3)
        self.assertEqual(self.learning.history(self.b),[])
    def test_real_artifact_verification_restart_and_retrieval(self):
        data=b'actual artifact content'
        item=self.profiles.resource(self.tokens[0],'file',payload={'base64':base64.b64encode(data).decode()})
        with self.assertRaises(PermissionError): self.learning.verify_profile_artifact(self.b,self.profiles,item['id'],hashlib.sha256(data).hexdigest())
        self.assertEqual(self.learning.verify_profile_artifact(self.a,self.profiles,item['id'],'0'*64)['status'],'failed')
        self.assertEqual(self.learning.verify_profile_artifact(self.a,self.profiles,item['id'],hashlib.sha256(data).hexdigest())['status'],'successful')
        reopened=Learning(self.auth)
        matches=retrieve(self.a,self.profiles,'artifact matched',reopened)
        self.assertTrue(any(r['trusted'] for r in matches))
        self.assertEqual(reopened.lessons(self.b),[])
        self.assertNotIn(b'reopened and matched',self.auth.path.read_bytes())
    def test_revocation_blocks_retrieval_and_learning(self):
        self.profiles.revoke(self.tokens[0])
        with self.assertRaises(PermissionError): retrieve(self.a,self.profiles,'secret',self.learning)
        with self.assertRaises(PermissionError): self.learning.record_attempt(self.a,'failed','attempt')
    def test_provider_failure_timeout_and_malformed_output(self):
        for result in ('',None):
            with patch('core.gemini.text',return_value=result),self.assertRaises(ProviderFailure):
                ConfiguredModel().complete('test',timeout=1,complexity='standard')
        with patch('core.gemini.text',side_effect=TimeoutError),self.assertRaises(TimeoutError):
            ConfiguredModel().complete('test',timeout=1,complexity='standard')
        with patch('core.gemini.text',side_effect=RuntimeError('secret error')),self.assertRaisesRegex(ProviderFailure,'Configured provider request failed'):
            ConfiguredModel().complete('test',timeout=1,complexity='standard')
        class Broken:
            def complete(self,*args,**kwargs): return 'I completed everything!'
        with self.assertRaises(ValueError): Intelligence(Broken()).plan(self.a,'inspect')
    def test_verified_learning_is_supplied_to_future_planning(self):
        data=b'reusable persistence evidence'
        item=self.profiles.resource(self.tokens[0],'file',payload={'base64':base64.b64encode(data).decode()})
        self.learning.verify_profile_artifact(self.a,self.profiles,item['id'],hashlib.sha256(data).hexdigest())
        class Capture:
            prompt=''
            def complete(self,prompt,**kwargs):
                self.prompt=prompt
                return json.dumps({'goal':'inspect artifact','assumptions':[],'steps':[{'id':'one','objective':'Inspect persisted bytes','tool':None,'inputs':{},'depends_on':[],'verification':'Compare the artifact digest'}]})
        model=Capture()
        Intelligence(model).plan(self.a,'inspect artifact',memories=[str(r) for r in retrieve(self.a,self.profiles,'artifact digest',self.learning)])
        self.assertIn(hashlib.sha256(data).hexdigest(),model.prompt)
        self.assertNotIn(hashlib.sha256(data).hexdigest(),str(retrieve(self.b,self.profiles,'artifact digest',self.learning)))
    def test_profile_planning_api_scopes_context_and_rejects_bad_provider_output(self):
        from fastapi.testclient import TestClient
        from dashboard.server import DashboardServer
        from unittest.mock import AsyncMock
        self.profiles.resource(self.tokens[0],'memory',payload={'note':'repair automobile private_A'})
        self.profiles.resource(self.tokens[1],'memory',payload={'note':'repair automobile private_B'})
        value={'goal':'fix car','assumptions':[],'steps':[{'id':'one','objective':'Inspect','tool':None,'inputs':{},'depends_on':[],'verification':'Read evidence'}]}
        headers={'Authorization':'Bearer '+self.tokens[0]}
        with TestClient(DashboardServer(auth=self.auth).app,base_url='https://testserver') as client:
            with patch('core.profile_integrations.ProfileIntegrations.generate',new_callable=AsyncMock,return_value=json.dumps(value)) as provider:
                response=client.post('/api/profile/intelligence/plan',headers=headers,json={'goal':'fix car','profile':self.b.principal.profile})
                self.assertEqual(response.status_code,200,response.text)
                self.assertEqual(response.json()['profile'],self.a.principal.profile)
                prompt=provider.call_args.args[1]
                self.assertIn('private_A',prompt); self.assertNotIn('private_B',prompt)
            for failure,code in ((TimeoutError(),504),(RuntimeError('secret provider detail'),503)):
                with patch('core.profile_integrations.ProfileIntegrations.generate',new_callable=AsyncMock,side_effect=failure):
                    response=client.post('/api/profile/intelligence/plan',headers=headers,json={'goal':'fix car'})
                    self.assertEqual(response.status_code,code,response.text)
                    self.assertNotIn('secret provider detail',response.text)
            with patch('core.profile_integrations.ProfileIntegrations.generate',new_callable=AsyncMock,return_value='completed!'):
                self.assertEqual(client.post('/api/profile/intelligence/plan',headers=headers,json={'goal':'fix car'}).status_code,422)
            self.profiles.revoke(self.tokens[0])
            self.assertEqual(client.post('/api/profile/intelligence/plan',headers=headers,json={'goal':'fix car'}).status_code,401)
