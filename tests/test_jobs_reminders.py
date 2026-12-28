import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from actions import projects, project_runner, reminder
from memory import history


class JobReminderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.authority = Mock()
        self.authority.check.return_value = None
        self._sandbox_patch = patch('core.sandbox._sandbox_argv',
            side_effect=lambda argv,cwd,enabled,allow_network,writable_paths=(),**kwargs:(argv,None))
        self._sandbox_patch.start()
        self._process_count_patch = patch('core.sandbox._process_group_count', return_value=1)
        self._process_count_patch.start()
        self.patches = [patch.object(history, 'DB_PATH', self.root / 'db'), patch.object(projects, 'ROOT', self.root / 'projects')]
        for p in self.patches:
            p.start()
        projects.projects({'action': 'create', 'name': 'test', 'plan': 'Test execution'})

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self._sandbox_patch.stop()
        self._process_count_patch.stop()
        self.temp.cleanup()

    def wait(self, job):
        for _ in range(300):
            result = json.loads(project_runner.project_runner({'action': 'status', 'job': job}, authority=self.authority))
            if result['status'] not in ('queued','running'):
                return result
            time.sleep(.03)
        self.fail('Job failed to finish')

    def test_execution_and_failure(self):
        for code, expected in [('print("verified")','succeeded'), ('raise ValueError("expected")','failed')]:
            job = json.loads(project_runner.project_runner({'action': 'start', 'project': 'test', 'argv': [sys.executable, '-c', code]}, authority=self.authority))['job']
            self.assertEqual(self.wait(job)['status'], expected)

    def test_timeout(self):
        job = json.loads(project_runner.project_runner({'action': 'start', 'project': 'test', 'argv': [sys.executable, '-c', 'import time; time.sleep(10)'], 'timeout': 1}, authority=self.authority))['job']
        self.assertEqual(self.wait(job)['status'], 'timed_out')

    def test_restart_marks_interrupted(self):
        with history.connect() as db:
            project_runner._schema(db)
            db.execute('INSERT INTO project_jobs VALUES(?,?,?,?,?,?)', ('old','test','[]','running',None,str(self.root/'log')))
        self.assertEqual(json.loads(project_runner.project_runner({'action':'status','job':'old'}, authority=self.authority))['status'],'interrupted')

    def test_command_jobs_require_owner_authority(self):
        with self.assertRaises(PermissionError):
            project_runner.project_runner({'action':'list'})

    def test_reminder_cancel_marker(self):
        reminder.reminder({'action':'list'})
        script = self.root / 'notify.py'
        script.write_text('')
        with history.connect() as db:
            db.execute('INSERT INTO reminders VALUES(?,?,?,?,?)', ('r1','2099-01-01','test',str(script),'scheduled'))
        reminder.reminder({'action':'cancel','id':'r1'})
        self.assertTrue(script.with_suffix('.cancelled').exists())
        self.assertEqual(json.loads(reminder.reminder({'action':'list'}))[0]['status'],'cancelled')
