"""Private local SerpAPI credentials, separate from general UI preferences."""
import json
import os
import tempfile
from memory.config_manager import CONFIG_DIR
from memory.vault import seal, unseal


def get_search_key():
    path = CONFIG_DIR / 'search_credentials.json'
    if not path.exists():
        return ''
    return unseal(json.loads(path.read_text())['serpapi_key'], CONFIG_DIR)


def save_search_key(key):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    path = CONFIG_DIR / 'search_credentials.json'
    if not key.strip():
        path.unlink(missing_ok=True)
        return
    payload = json.dumps({'serpapi_key': seal(key.strip(), CONFIG_DIR)})
    fd, temporary = tempfile.mkstemp(prefix='.search-', dir=CONFIG_DIR)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(payload)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
