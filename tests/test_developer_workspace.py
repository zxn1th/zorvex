import json
from pathlib import Path
import tempfile
import sys
import time
import unittest
from unittest.mock import patch
from core import editor_bridge, outcome
from memory import history
from actions.developer_workspace import developer_workspace


class DeveloperWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        from types import SimpleNamespace
        self.authority = SimpleNamespace(check=lambda **kwargs: None)
        self.patches = [patch.object(editor_bridge, 'ROOT', self.root/'bridge'),
                        patch.object(history,'DB_PATH',self.root/'history.db'),
                        patch('core.sandbox._sandbox_argv', side_effect=lambda argv, cwd, enabled, allow_network, writable_paths=(), **kwargs: (argv, None)),
                        patch('core.sandbox._process_group_count', return_value=1),
                        patch('core.sandbox._approved_workspace_roots', return_value=(self.root,))]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in reversed(self.patches): p.stop()
        self.temp.cleanup()

    def test_existing_directory_command_and_output(self):
        result = json.loads(outcome.unwrap(developer_workspace({'action':'run','cwd':str(self.root),'argv':[sys.executable,'-c','print("verified workspace")']}, authority=self.authority)))
        for _ in range(100):
            status = json.loads(outcome.unwrap(developer_workspace({'action':'status','job':result['job']}, authority=self.authority)))
            if status['status'] not in ('queued','running'): break
            time.sleep(.02)
        self.assertEqual(status['exit_code'],0)
        self.assertIn('verified workspace',status['log_tail'])

    @patch.object(editor_bridge,'installed',return_value=True)
    @patch.object(editor_bridge,'cli')
    def test_request_keeps_spaces_literal_and_hides_token(self, cli, installed):
        result = editor_bridge.launch(self.root,['echo','hello; not a shell command'])
        request = json.loads((editor_bridge.ROOT/(result['job']+'.request.json')).read_text())
        self.assertEqual(request['argv'],['echo','hello; not a shell command'])
        self.assertNotIn('token',result)
        self.assertNotIn('token',editor_bridge.status(result['job']))
        self.assertIn('--open-url',cli.call_args.args[0])

    def test_no_path_traversal(self):
        with self.assertRaises(ValueError): editor_bridge.status('../config')

    def test_vscode_terminal_execution_is_refused_without_isolation(self):
        result = developer_workspace({'action':'run','target':'vscode','cwd':str(self.root),
                                      'argv':[sys.executable,'-c','print("unsafe")']},
                                     authority=self.authority)
        self.assertIn('not isolated', result)

    @patch.object(editor_bridge,'installed',return_value=False)
    def test_missing_bridge_does_not_queue(self, installed):
        with self.assertRaisesRegex(RuntimeError,'not installed'):
            editor_bridge.launch(self.root,['echo','x'])
        self.assertFalse(editor_bridge.ROOT.exists())

    @patch.object(editor_bridge,'cli')
    def test_file_line_navigation(self, cli):
        path=self.root/'file with spaces.py';path.write_text('')
        editor_bridge.open_path(path,42)
        self.assertEqual(cli.call_args.args[0],['--reuse-window','--goto',str(path.resolve(strict=True))+':42'])

    def test_package_includes_protocol_and_absolute_root(self):
        import zipfile
        with zipfile.ZipFile(editor_bridge.package()) as archive:
            self.assertIn('extension.vsixmanifest',archive.namelist())
            root=json.loads(archive.read('extension/bridge-root.json'))
            self.assertEqual(root['root'],str(editor_bridge.ROOT))

if __name__=='__main__': unittest.main()
