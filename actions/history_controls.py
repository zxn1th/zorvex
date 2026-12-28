"""Explicit history export and legacy encryption migration."""
import json
from pathlib import Path
from memory import history


def history_controls(parameters, **kwargs):
    action = parameters.get('action')
    if action == 'encrypt_legacy':
        count = history.encrypt_legacy()
        return f'Encrypted {count} legacy event payloads. Other tables, old backups and exported files are not covered. Keep memory/.vault.key with your backup.'
    if action == 'export_recording':
        from core.monitoring import ROOT
        from cryptography.fernet import Fernet
        source = Path(parameters.get('source', '')).expanduser().resolve(strict=True)
        if not source.is_relative_to(ROOT.resolve()) or source.suffix != '.enc':
            raise ValueError('Source must be an encrypted file in the recordings directory')
        output = Path(parameters.get('path', '')).expanduser()
        expected = Path(source.stem).suffix
        if not output.is_absolute() or output.suffix != expected:
            raise ValueError('Provide an absolute output path with the original .wav or .jpg extension')
        key = ROOT.parent / '.vault.key'
        payload = Fernet(key.read_bytes()).decrypt(source.read_bytes())
        with output.open('xb') as stream:
            output.chmod(0o600)
            stream.write(payload)
        return f'Exported recording to {output}. This requested copy is plaintext.'
    if action != 'export':
        raise ValueError('Use export, export_recording or encrypt_legacy')
    path = Path(parameters.get('path', '')).expanduser()
    if not path.is_absolute() or path.suffix != '.jsonl':
        raise ValueError('Provide an absolute .jsonl output path')
    count = 0
    try:
        with path.open('x', encoding='utf-8') as stream:
            path.chmod(0o600)
            before = None
            while True:
                rows = history.search(limit=100, before_id=before)
                if not rows:
                    break
                for row in rows:
                    stream.write(json.dumps(row, ensure_ascii=False) + '\n')
                    count += 1
                before = rows[-1]['id']
    except FileExistsError:
        raise ValueError('Output already exists; choose a new filename')
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return f'Exported {count} events to {path}. This explicitly requested export is plaintext.'


TOOL = {'name': 'history_controls', 'description': 'Export complete event history as plaintext JSONL only when requested, or encrypt legacy event payloads. New event payloads are encrypted automatically. Existing exports, other tables and backups are not encrypted by this action.', 'parameters': {'type': 'OBJECT', 'properties': {'action': {'type': 'STRING', 'enum': ['export','export_recording','encrypt_legacy']}, 'path': {'type': 'STRING'}, 'source': {'type': 'STRING'}}, 'required': ['action']}, 'handler': history_controls}
