import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from memory import history
from actions import projects, modeling
from core.action_loader import _validate


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.patches = [patch.object(history, 'DB_PATH', root / 'history.db'), patch.object(projects, 'ROOT', root / 'projects'), patch.object(modeling, 'ROOT', root / 'models')]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def test_plan_revision_and_history(self):
        projects.projects({'action': 'create', 'name': 'part', 'plan': 'Design a bracket'})
        projects.projects({'action': 'update', 'name': 'part', 'revision': 1, 'status': 'active'})
        with self.assertRaises(ValueError):
            projects.projects({'action': 'update', 'name': 'part', 'revision': 1, 'plan': 'stale'})
        self.assertEqual(json.loads(projects.projects({'action': 'get', 'name': 'part'}))['revision'], 2)
        with history.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM project_revisions').fetchone()[0], 2)

    def test_path_traversal_rejected(self):
        with self.assertRaises(ValueError):
            projects.projects({'action': 'create', 'name': '../outside', 'plan': 'x'})

    def test_missing_model_engine(self):
        with patch.object(modeling, 'executable', return_value=None):
            self.assertIn('No model was built', modeling.modeling({'action': 'build', 'engine': 'blender', 'source': 'x'}))

    def test_success_exit_without_artifact_is_failure(self):
        source = json.dumps({"units": "mm", "objects": [
            {"type": "cube", "dimensions": [10, 10, 10]}]})
        with patch.object(modeling, 'executable', return_value='/fake/openscad'), patch.object(modeling.subprocess, 'run') as run:
            run.return_value.returncode = 0
            self.assertIn('Build failed', modeling.modeling({'action': 'build', 'engine': 'openscad', 'source': source}))

    def test_modeling_rejects_executable_source(self):
        with self.assertRaisesRegex(ValueError, "JSON"):
            modeling.modeling({'action': 'build', 'engine': 'blender', 'source': 'import os; os.remove("x")'})

    def test_modeling_rejects_non_finite_dimensions(self):
        source = '{"units":"mm","objects":[{"type":"cube","dimensions":[NaN,1,1]}]}'
        with self.assertRaisesRegex(ValueError, "finite"):
            modeling._model_spec(source)

    def test_tool_contracts(self):
        for module in (projects, modeling):
            rec = _validate(module, module.__file__)
            self.assertTrue(rec.valid, rec.error)


if __name__ == '__main__':
    unittest.main()
