import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from cryptography.fernet import Fernet, InvalidToken
from memory import history, vault
from memory.vault import seal, unseal
from actions.history_controls import history_controls


class VaultTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.p = patch.object(history, 'DB_PATH', self.root / 'db')
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.temp.cleanup()

    def test_encrypted_storage_search_and_export(self):
        history.record('command', 'private project')
        with history.connect() as db:
            stored = db.execute('SELECT content FROM events').fetchone()[0]
        self.assertNotIn('private project', stored)
        self.assertEqual(history.search('PRIVATE')[0]['content'], 'private project')
        output = self.root / 'export.jsonl'
        history_controls({'action':'export','path':str(output)})
        self.assertEqual(json.loads(output.read_text())['content'], 'private project')

    def test_missing_key_fails_without_replacement(self):
        history.record('command','secret')
        key = self.root / '.vault.key'
        key.unlink()
        with self.assertRaises(RuntimeError):
            history.search()
        with self.assertRaises(RuntimeError):
            history.record('command','new')
        self.assertFalse(key.exists())

    def test_history_operations_open_key_once_and_reload_between_calls(self):
        history.record_batch(('user_transcript', f'fixture {i}') for i in range(80))
        with patch.object(vault, '_read_key', wraps=vault._read_key) as read_key:
            self.assertEqual(len(history.recent_conversation()), 30)
            self.assertEqual(read_key.call_count, 1)
            self.assertEqual(history.search('missing'), [])
            self.assertEqual(read_key.call_count, 2)
            self.assertEqual(history.delete_matching_text(['fixture 79']), (1, True))
            self.assertEqual(read_key.call_count, 3)
            (self.root / '.vault.key').write_bytes(Fernet.generate_key())
            with self.assertRaises(InvalidToken):
                history.search()
            self.assertEqual(read_key.call_count, 4)

    def test_reading_legacy_rows_does_not_require_a_key(self):
        with history.connect() as db:
            db.execute('INSERT INTO events(timestamp,kind,content) VALUES(?,?,?)',
                       ('now', 'typed_command', 'legacy note'))
        with patch.object(vault, '_read_key', side_effect=AssertionError('unexpected key access')):
            self.assertEqual(history.recent_conversation(), [('User', 'now', 'legacy note')])
            self.assertEqual(history.search('legacy')[0]['content'], 'legacy note')
            self.assertEqual(history.delete_matching_text(['legacy']), (1, True))

    def test_legacy_migration(self):
        with history.connect() as db:
            db.execute('INSERT INTO events(timestamp,kind,content) VALUES(?,?,?)', ('now','command','legacy'))
        self.assertEqual(history.encrypt_legacy(), 1)
        self.assertEqual(history.encrypt_legacy(), 0)
        self.assertEqual(history.search()[0]['content'], 'legacy')

    def test_tampering_detected(self):
        token = seal('secret', self.root)
        token = token[:-6] + 'AAAAAA'
        with self.assertRaises(InvalidToken):
            unseal(token, self.root)
