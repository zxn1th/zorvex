import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from actions.developer_workspace import developer_workspace
from core import coding_agents, confirm, outcome
from memory import history


class CodingDelegationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.folder = self.root / 'sample'
        self.folder.mkdir()
        self.auth = Mock()
        self.enterContext(patch.object(history, 'DB_PATH', self.root / 'test.sqlite3'))
        self.review = self.enterContext(patch.object(confirm, 'request', return_value='[CONFIRMATION_PENDING] Review details.'))

    def call(self, **parameters):
        return developer_workspace(parameters, authority=self.auth)

    def accepted_result(self, receipt):
        self.assertIn('[CONFIRMATION_PENDING]', receipt)
        self.assertFalse(history.DB_PATH.exists())
        launch = json.loads(self.review.call_args.kwargs['run']())
        self.assertIn(launch['job'], receipt)
        for _ in range(180):
            data = json.loads(outcome.unwrap(self.call(action='status', job=launch['job'])))
            if data['status'] not in ('queued', 'running'):
                return data
            time.sleep(.03)
        self.fail('Job did not return')

    def test_host_command_runs_only_after_review_and_keeps_literal_argument(self):
        value = 'two words; another line\nno shell expansion'
        receipt = self.call(action='run', target='owner_terminal', cwd=str(self.folder),
                            argv=[sys.executable, '-c', 'import sys; print(sys.argv[1])', value])
        detail = self.review.call_args.kwargs['detail']
        self.assertIn(json.dumps(value), detail)
        result = self.accepted_result(receipt)
        self.assertEqual(result['status'], 'succeeded')
        self.assertIn(value, result['log_tail'])

    def test_approval_rechecks_owner_after_revocation(self):
        self.call(action='run', target='owner_terminal', cwd=str(self.folder), argv=['/bin/pwd'])
        self.auth.check.side_effect = PermissionError('revoked')
        with self.assertRaises(PermissionError):
            self.review.call_args.kwargs['run']()
        self.assertFalse(history.DB_PATH.exists())

    def test_agent_events_do_not_substitute_for_independent_project_checks(self):
        event = json.dumps({'type':'step_finish','part':{'reason':'stop'}})
        with patch.object(coding_agents,'command',return_value=(
                ['/bin/echo',event], 'kilo/kilo-auto/free', {'sandboxed':True})), \
                patch('actions.developer_workspace.sys.platform','darwin'), \
                patch('core.sandbox._sandbox_argv',side_effect=lambda argv,*a,**kw:(argv,None)):
            receipt = self.call(action='delegate',agent='kilo',cwd=str(self.folder),task='Implement X',
                                verify_argv=[sys.executable,'-c','raise SystemExit(7)'])
            row = self.accepted_result(receipt)
            self.assertEqual(('checks_failed',7),(row['status'],row['exit_code']))

    def test_error_event_at_exit_zero_and_partial_steps_are_not_success(self):
        log = self.root / 'agent.log'
        for event, expected in [
                ({'type':'error','error':{'name':'ProviderError'}},'failed'),
                ({'type':'step_finish','part':{'reason':'tool-calls'}},'unverified'),
                ({'type':'text','part':{'text':'the job is complete'}},'unverified'),
                ({'type':'step_finish','part':{'reason':'stop'}},'agent_finished')]:
            log.write_text(json.dumps(event)+'\n')
            self.assertEqual(coding_agents.completion_status(log),expected)
        log.write_text('{"type":"retry","error":{"status":429}}\n'
                       '{"type":"step_finish","part":{"reason":"stop"}}\n')
        self.assertEqual(coding_agents.completion_status(log), 'agent_finished')

    def test_successful_check_does_not_hide_failed_agent(self):
        with patch.object(coding_agents, 'command', return_value=(
                ['/bin/sh', '-c', 'exit 7'], 'kilo/kilo-auto/free', {'sandboxed':True})), \
                patch('actions.developer_workspace.sys.platform', 'darwin'), \
                patch('core.sandbox._sandbox_argv', side_effect=lambda argv,*a,**kw:(argv,None)):
            receipt = self.call(action='delegate', cwd=str(self.folder), task='Edit project',
                                verify_argv=['/bin/sh', '-c', 'exit 0'])
            row = self.accepted_result(receipt)
            self.assertEqual(('failed', 7), (row['status'], row['exit_code']))
            self.assertIn('Verification exit: 0.', row['log_tail'])

    def test_free_catalog_requires_explicit_zero_input_output_and_tools(self):
        def model(identifier, output):
            return {'id':identifier, 'cost':{'text':{'input':{'price':0},'output':{'price':output}}},
                    'capabilities':{'tools':{'supported':True}}}
        with patch('requests.get') as get:
            get.return_value.json.return_value={'data':[model('test-paid-free',1),model('test-a-free',0)]}
            self.assertEqual(coding_agents.free_model('opencode'),'opencode/test-a-free')
            with self.assertRaisesRegex(ValueError, 'currently free'):
                coding_agents.free_model('opencode','opencode/test-paid-free')
            get.return_value.json.return_value={'data':[model('test-paid-free',1)]}
            with self.assertRaisesRegex(ValueError,'no compatible free'):
                coding_agents.free_model('opencode')

    def test_local_model_requires_tools_and_refuses_cloud_backed_ollama(self):
        installed = 'qwen3.5:4b'
        with patch.object(coding_agents, 'local_model_names', return_value=[installed]), \
                patch('requests.Session') as session, patch('requests.get') as hosted:
            response = session.return_value.__enter__.return_value.post.return_value
            for payload in ({'capabilities':['completion']},
                            {'capabilities':['tools'], 'remote_host':'https://cloud.example'}):
                response.json.return_value = payload
                with self.assertRaisesRegex(ValueError, 'locally installed'):
                    coding_agents.free_model('opencode', 'ollama/' + installed)
            response.json.return_value = {'capabilities':['completion','tools']}
            self.assertEqual(coding_agents.free_model('opencode', 'ollama/' + installed), 'ollama/' + installed)
            hosted.assert_not_called()

    def test_opencode_selects_only_public_free_gateway_models(self):
        name = 'nvidia/nemotron-3-ultra-550b-a55b:free'
        model = {'id':name, 'isFree': True, 'supported_parameters':['tools'],
                 'pricing':{'prompt':'0', 'completion':'0'}}
        with patch('requests.get') as get, patch.object(coding_agents,'executable', return_value=Path('/bin/echo')):
            get.return_value.json.return_value = {'data':[
                model, dict(model,id='paid:free',pricing={'prompt':'1','completion':'0'})]}
            argv, chosen, options = coding_agents.command('opencode','Make the requested edit')
            self.assertEqual(chosen, 'kilo/' + name)
            self.assertIn(chosen, argv)
            config = json.loads(options['env']['OPENCODE_CONFIG_CONTENT'])
            self.assertEqual(config['small_model'],chosen)
            self.assertEqual(config['providers']['kilo']['settings'],{'baseURL':'https://ai-gateway.kilo.ai/api/v1'})
            with self.assertRaisesRegex(ValueError,'available free'):
                coding_agents.free_model('opencode','kilo/paid:free')
