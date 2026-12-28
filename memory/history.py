"""Durable local event history, independent of the bounded prompt memory."""
from contextlib import contextmanager
import json
import sqlite3
import unicodedata
from memory.vault import make_unsealer, seal, PREFIX
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / 'history.sqlite3'
CONVERSATION_KINDS = {
    'typed_command': 'User', 'remote_command': 'User',
    'user_transcript': 'User', 'assistant_transcript': 'Assistant',
}


@contextmanager
def connect():
    db = sqlite3.connect(DB_PATH, timeout=15)
    from memory.sqlite_support import configure_connection
    configure_connection(db, DB_PATH)
    db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, timestamp TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL)')
    try:
        with db:
            yield db
    finally:
        db.close()


def record(kind, content):
    return record_batch(((kind, content),))[0]


def record_batch(records):
    """Commit a group of events in their original order."""
    with connect() as db:
        if not (DB_PATH.parent / '.vault.key').exists() and db.execute("SELECT 1 FROM events WHERE content LIKE 'zorvex:v1:%' LIMIT 1").fetchone():
            raise RuntimeError('Vault key missing; restore it before writing new history')
        identifiers = []
        for kind, content in records:
            payload = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            cursor = db.execute('INSERT INTO events(timestamp,kind,content) VALUES(?,?,?)',
                                (datetime.now(timezone.utc).isoformat(), kind, seal(payload, DB_PATH.parent)))
            identifiers.append(cursor.lastrowid)
        return identifiers


def recent_conversation(limit=30):
    """Return the newest conversation events without examining tool payloads."""
    if not DB_PATH.exists():
        return []
    placeholders = ','.join('?' for _ in CONVERSATION_KINDS)
    with connect() as db:
        rows = db.execute(
            f'SELECT kind, timestamp, content FROM events WHERE kind IN ({placeholders}) '
            'ORDER BY id DESC LIMIT ?', (*CONVERSATION_KINDS, limit),
        ).fetchall()
        decrypt = make_unsealer(DB_PATH.parent)
        return [(CONVERSATION_KINDS[kind], stamp, decrypt(content))
                for kind, stamp, content in rows]


def search(query='', kind='', limit=30, *, kind_prefix='', before_id=None):
    # Decrypt one row at a time; SQL still filters kind and pagination first.
    limit = max(1, min(int(limit), 100))
    keyword = query.casefold()
    decrypt = make_unsealer(DB_PATH.parent)
    found = []
    with connect() as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM events WHERE (? = '' OR kind = ?) AND substr(kind,1,length(?)) = ? AND (? IS NULL OR id < ?) ORDER BY id DESC",
                          (kind, kind, kind_prefix, kind_prefix, before_id, before_id))
        for row in rows:
            item = dict(row)
            item['content'] = decrypt(item['content'])
            if keyword in item['content'].casefold():
                found.append(item)
                if len(found) >= limit:
                    break
    return found


def delete_matching_text(needles):
    """Erase matching local memory rows and compact the history database.

    The UI's Forget action and the voice tool use this after removing a saved
    fact. Matching covers conversation events, the explicit daily schedule,
    executive desk entries and saved project plans/revisions. Matching is case-insensitive,
    Unicode-normalized phrase matching. Unreadable encrypted rows fail closed
    so the caller cannot report a full erase when the vault key is missing.
    """
    def normalise(value):
        value = unicodedata.normalize('NFKC', str(value or '')).casefold()
        return ' '.join(''.join(
            ch if ch.isalnum() or unicodedata.category(ch)[0] == 'M' else ' '
            for ch in value
        ).split())

    phrases = tuple(dict.fromkeys(
        phrase for phrase in (normalise(value) for value in needles)
        if len(phrase) >= 2
    ))
    if not phrases:
        return 0, True

    db = sqlite3.connect(DB_PATH, timeout=15)
    from memory.sqlite_support import configure_connection
    configure_connection(db, DB_PATH)
    removed = 0
    try:
        db.execute('PRAGMA secure_delete=ON')
        db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, timestamp TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL)')
        event_ids = []
        decrypt = make_unsealer(DB_PATH.parent)
        for identifier, content in db.execute('SELECT id,content FROM events'):
            text = normalise(decrypt(content))
            if any(phrase in text for phrase in phrases):
                event_ids.append((identifier,))

        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        schedule_ids = []
        if 'daily_schedule_v1' in tables:
            for identifier, content in db.execute(
                    'SELECT id,activity FROM daily_schedule_v1'):
                text = normalise(decrypt(content))
                if any(phrase in text for phrase in phrases):
                    schedule_ids.append((identifier,))

        desk_matches = []
        if 'executive_desk_v1' in tables:
            for identifier, content in db.execute('SELECT id,payload FROM executive_desk_v1'):
                row = json.loads(decrypt(content))
                # Never use a substring of a random ID or workspace name
                # to delete an unrelated item or a whole company.
                values = (normalise(row.get(k)) for k in (
                    'title', 'details', 'owner', 'blocker'))
                exact = {normalise(row.get(k)) for k in (
                    'workspace', 'id', 'unit', 'due', 'value', 'target', 'previous')}
                if exact.intersection(phrases) or any(phrase in text for text in values for phrase in phrases):
                    desk_matches.append((identifier, content))

        # Projects are plaintext in the local database. Match current plans,
        # names, and old revisions, then remove the whole matching plan record.
        project_names = set()
        if 'projects' in tables:
            for name, plan in db.execute('SELECT name,plan FROM projects'):
                if any(phrase in normalise(name) or phrase in normalise(plan)
                       for phrase in phrases):
                    project_names.add(name)
        if 'project_revisions' in tables:
            for name, plan in db.execute('SELECT name,plan FROM project_revisions'):
                if any(phrase in normalise(name) or phrase in normalise(plan)
                       for phrase in phrases):
                    project_names.add(name)

        with db:
            if event_ids:
                db.executemany('DELETE FROM events WHERE id=?', event_ids)
                removed += len(event_ids)
            if schedule_ids:
                db.executemany('DELETE FROM daily_schedule_v1 WHERE id=?', schedule_ids)
                removed += len(schedule_ids)
            if desk_matches:
                deleted = db.executemany('DELETE FROM executive_desk_v1 WHERE id=? AND payload=?', desk_matches)
                if deleted.rowcount != len(desk_matches):
                    raise RuntimeError('Desk records changed during erasure. Review the current records.')
                db.execute('DELETE FROM executive_workspaces_v1 WHERE id NOT IN '
                           '(SELECT scope FROM executive_desk_v1)')
                removed += len(desk_matches)
            for name in project_names:
                if 'project_revisions' in tables:
                    cursor = db.execute('DELETE FROM project_revisions WHERE name=?', (name,))
                    removed += max(0, cursor.rowcount)
                if 'projects' in tables:
                    cursor = db.execute('DELETE FROM projects WHERE name=?', (name,))
                    removed += max(0, cursor.rowcount)
    finally:
        db.close()

    if not removed:
        return 0, True
    # DELETE removes the rows from the live database. Checkpoint and VACUUM
    # retire their old SQLite pages and WAL contents where the filesystem allows.
    compacted = False
    cleanup = sqlite3.connect(DB_PATH, timeout=15)
    configure_connection(cleanup, DB_PATH)
    try:
        checkpoint = cleanup.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        cleanup.execute('VACUUM')
        final_checkpoint = cleanup.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        compacted = bool(checkpoint and checkpoint[0] == 0
                         and final_checkpoint and final_checkpoint[0] == 0)
    except sqlite3.Error:
        compacted = False
    finally:
        cleanup.close()
    return removed, compacted


def encrypt_legacy():
    """Transactional payload migration. Old backups/free pages may retain plaintext."""
    count = 0
    with connect() as db:
        db.execute('PRAGMA secure_delete=ON')
        rows = db.execute('SELECT id,content FROM events').fetchall()
        for identifier, content in rows:
            if not content.startswith(PREFIX):
                db.execute('UPDATE events SET content=? WHERE id=?', (seal(content, DB_PATH.parent), identifier))
                count += 1
    with connect() as db:
        db.execute('VACUUM')
    return count


def record_safely(kind, content):
    try:
        return record(kind, content)
    except Exception as exc:
        print(f'[History] Could not persist {kind}: {exc}')
        return None
