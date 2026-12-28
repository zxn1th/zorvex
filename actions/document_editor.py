"""Exact UTF-8 document edits with optimistic concurrency and durable backups."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import uuid

_LOCK = threading.Lock()
TEXT_EXTENSIONS = {'.txt', '.md', '.csv', '.tsv', '.json', '.yaml', '.yml', '.toml', '.xml', '.html', '.css', '.py', '.js', '.ts', '.tex', '.scad'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def document_editor(parameters, **kwargs):
    path = Path(parameters.get('path', '')).expanduser()
    if not path.is_absolute() or path.suffix.lower() not in TEXT_EXTENSIONS:
        raise ValueError('Provide an absolute path to a supported UTF-8 text document')
    path = path.resolve(strict=True)
    action = parameters.get('action', 'read')
    with _LOCK:
        raw = path.read_bytes()
        text = raw.decode('utf-8')
        version = digest(raw)
        if action == 'read':
            offset = max(0, int(parameters.get('offset', 0)))
            return json.dumps({'path': str(path), 'sha256': version, 'text': text[offset:offset + 12000], 'offset': offset, 'total_characters': len(text)}, ensure_ascii=False)
        if action != 'replace':
            raise ValueError('Use read or replace')
        if parameters.get('sha256') != version:
            raise ValueError('Document changed: read it again before editing')
        old = parameters.get('old_text', '')
        new = parameters.get('new_text')
        if not old or not isinstance(new, str):
            raise ValueError('Provide non-empty old_text and a new_text string')
        count = text.count(old)
        if count != 1:
            raise ValueError(f'Expected exactly one matching passage; found {count}. Provide a unique passage.')
        updated = text.replace(old, new, 1).encode('utf-8')
        backups = path.parent / '.zorvex-backups'
        backups.mkdir(exist_ok=True, mode=0o700)
        backup = backups / (path.name + '.' + uuid.uuid4().hex + '.bak')
        shutil.copy2(path, backup)
        fd, temp = tempfile.mkstemp(prefix='.zorvex-', dir=path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(updated)
                stream.flush()
                os.fsync(stream.fileno())
            shutil.copymode(path, temp)
            if path.read_bytes() != raw:
                raise ValueError('Document changed during editing; no replacement was made')
            os.replace(temp, path)
        finally:
            Path(temp).unlink(missing_ok=True)
        return json.dumps({'status': 'saved', 'path': str(path), 'backup': str(backup), 'sha256': digest(updated)})


TOOL = {'name': 'document_editor', 'description': 'Read and precisely edit UTF-8 text/code documents. Read first, then replace a unique exact passage with the returned sha256. Keeps a backup. Does not edit binary Word, PDF, spreadsheet or slide files.',
        'parameters': {'type': 'OBJECT', 'properties': {**{k: {'type': 'STRING'} for k in ('action', 'path', 'sha256', 'old_text', 'new_text')}, 'offset': {'type': 'INTEGER'}}, 'required': ['path', 'action']}, 'handler': document_editor}
