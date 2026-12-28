import concurrent.futures
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from actions.document_editor import document_editor
from actions.life_log import life_log
from memory import history, memory_manager


class DocumentMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.patches = [patch.object(history, 'DB_PATH', self.root / 'events.db'), patch.object(memory_manager, 'MEMORY_PATH', self.root / 'memory.json')]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def test_edit_preserves_backup_and_rejects_stale_version(self):
        path = self.root / 'plan.md'
        path.write_text('Original plan\n', encoding='utf-8')
        read = json.loads(document_editor({'path': str(path), 'action': 'read'}))
        args = {'path': str(path), 'action': 'replace', 'sha256': read['sha256'], 'old_text': 'Original', 'new_text': 'Updated'}
        result = json.loads(document_editor(args))
        self.assertEqual(path.read_text(), 'Updated plan\n')
        self.assertEqual(Path(result['backup']).read_text(), 'Original plan\n')
        with self.assertRaises(ValueError):
            document_editor(args)

    def test_ambiguous_replacement_leaves_file_unchanged(self):
        path = self.root / 'plan.txt'
        path.write_text('same same')
        read = json.loads(document_editor({'path': str(path), 'action': 'read'}))
        with self.assertRaises(ValueError):
            document_editor({'path': str(path), 'action': 'replace', 'sha256': read['sha256'], 'old_text': 'same', 'new_text': 'different'})
        self.assertEqual(path.read_text(), 'same same')

    def test_life_records_survive_busy_history(self):
        life_log({'action': 'log', 'category': 'food', 'note': 'Lunch'})
        for i in range(110):
            history.record('tool_result', str(i))
        self.assertIn('Lunch', life_log({'action': 'list'}))

    def test_history_pagination_has_no_gaps(self):
        for i in range(25):
            history.record('command', str(i))
        first = history.search(limit=10)
        second = history.search(limit=10, before_id=first[-1]['id'])
        self.assertEqual([r['id'] for r in first + second], list(range(25, 5, -1)))

    def test_concurrent_memory_updates_do_not_lose_entries(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda i: memory_manager.update_memory({'notes': {str(i): {'value': str(i)}}}), range(18)))
        self.assertEqual(len(memory_manager.load_memory()['notes']), 18)


if __name__ == '__main__':
    unittest.main()
