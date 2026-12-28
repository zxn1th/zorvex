import concurrent.futures
import tempfile
import unittest
from pathlib import Path
from memory import history
from actions.life_log import life_log


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = history.DB_PATH
        history.DB_PATH = Path(self.temp.name) / 'history.sqlite3'

    def tearDown(self):
        history.DB_PATH = self.original
        self.temp.cleanup()

    def test_persistence_and_literal_search(self):
        history.record('command', 'build 100% of Zenith’s project')
        self.assertEqual(len(history.search('%')), 1)
        self.assertEqual(history.search("' OR 1=1 --"), [])
        self.assertEqual(history.search('zenith')[0]['kind'], 'command')

    def test_concurrent_writes(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda i: history.record('command', str(i)), range(40)))
        self.assertEqual(len(history.search(limit=100)), 40)

    def test_food_report(self):
        life_log({'action': 'log', 'category': 'food', 'note': 'rice at noon'})
        self.assertIn('user_report', life_log({'action': 'list', 'category': 'food'}))
        with self.assertRaises(ValueError):
            life_log({'action': 'log', 'category': 'sleep'})


if __name__ == '__main__':
    unittest.main()
