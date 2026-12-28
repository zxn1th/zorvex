"""Headless adapters for the owner's installed OpenCode and Kilo Code tools."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil


def executable(name):
    if name not in ('opencode', 'kilo'):
        raise ValueError('Choose opencode or kilo')
    paths = os.pathsep.join(filter(None, (os.environ.get('PATH'), str(Path.home() / '.opencode/bin'),
                                         str(Path.home() / '.npm-global/bin'), str(Path.home() / '.local/bin'),
                                         '/opt/homebrew/bin', '/usr/local/bin')))
    found = shutil.which(name, path=paths)
    if not found and name == 'kilo':
        found = shutil.which('kilocode', path=paths)
    if not found:
        return None
    path = Path(found).resolve()
    # The published npm launcher invokes its co-located native binary. Using
    # that binary directly avoids giving the sandbox access to all npm packages.
    if name == 'kilo' and path.parent.parent.parent.name == '@kilocode':
        native = path.with_name('.kilo')
        if native.is_file() and os.access(native, os.X_OK):
            return native
    return path


def local_model_names():
    import requests
    session = requests.Session()
    session.trust_env = False
    try:
        response = session.get('http://127.0.0.1:11434/api/tags', timeout=3, allow_redirects=False)
        response.raise_for_status()
        return [item['name'] for item in response.json()['models']
                if isinstance(item.get('name'), str) and not item.get('remote_model')
                and not item['name'].endswith((':cloud', '-cloud'))]
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError('Start Ollama locally on port 11434 to use an installed model.') from exc
    finally:
        session.close()


def _local_model(requested):
    import requests
    name = requested.removeprefix('ollama/')
    if name not in local_model_names():
        raise ValueError('This model is missing from the local Ollama catalog.')
    with requests.Session() as session:
        session.trust_env = False
        response = session.post('http://127.0.0.1:11434/api/show', json={'model': name},
                                allow_redirects=False, timeout=8)
        response.raise_for_status()
        data = response.json()
    if (data.get('remote_model') or data.get('remote_host')
            or 'tools' not in (data.get('capabilities') or ())):
        raise ValueError('Choose a locally installed Ollama model with tool support.')
    return requested


def gateway_models():
    import requests
    response = requests.get('https://ai-gateway.kilo.ai/api/v1/models', timeout=(3, 6))
    response.raise_for_status()
    models = []
    for item in response.json().get('data', []):
        identifier = str(item.get('id', ''))
        price = item.get('pricing') or {}
        if (item.get('isFree') is True and re.fullmatch(r'[a-zA-Z0-9._/-]+:free', identifier)
                and str(price.get('prompt')) in ('0', '0.0') and str(price.get('completion')) in ('0', '0.0')
                and 'tools' in (item.get('supported_parameters') or ())):
            models.append('kilo/' + identifier)
    return models


def free_models(agent):
    if agent == 'kilo':
        return ['kilo/kilo-auto/free']
    if agent != 'opencode':
        raise ValueError('Choose opencode or kilo')
    import requests
    response = requests.get('https://opencode.ai/zen/v1/models', timeout=(3, 6))
    response.raise_for_status()
    candidates = []
    for model in response.json().get('data', []):
        identifier = str(model.get('id', ''))
        cost = (model.get('cost') or {}).get('text') or {}
        capabilities = model.get('capabilities') or {}
        if (re.fullmatch(r'[a-z0-9.-]+-free', identifier)
                and (cost.get('input') or {}).get('price') == 0
                and (cost.get('output') or {}).get('price') == 0
                and (capabilities.get('tools') or {}).get('supported') is True):
            rank = ('coding' in str(model.get('description', '')).casefold(),
                    (capabilities.get('reasoning') or {}).get('supported') is True,
                    model.get('release_date') or '', int((model.get('limit') or {}).get('context') or 0))
            candidates.append((rank, identifier))
    if not candidates:
        raise ValueError('OpenCode lists no compatible free coding model. Try Kilo Code or retry later.')
    return ['opencode/' + identifier for _, identifier in sorted(candidates, reverse=True)]


def free_model(agent, requested=None):
    if agent == 'opencode' and requested and requested.startswith('ollama/'):
        return _local_model(requested)
    if agent == 'opencode' and requested and requested.startswith('kilo/'):
        if requested in gateway_models():
            return requested
        raise ValueError('Choose an available free, tool-capable model from the Kilo Gateway catalog.')
    if agent == 'opencode' and not requested:
        # Pick a publicly priced model before review. Changing a provider after
        # the owner has reviewed a task would require another review.
        try:
            gateway = gateway_models()
        except (OSError, ValueError):
            gateway = []
        if gateway:
            preferred = 'kilo/nvidia/nemotron-3-ultra-550b-a55b:free'
            return preferred if preferred in gateway else gateway[0]
    available = free_models(agent)
    if requested and requested not in available:
        raise ValueError('Choose a currently free tool-capable model: ' + ', '.join(available))
    return requested or available[0]


def command(agent, goal, *, model=None, independent_check=False):
    path = executable(agent)
    if path is None:
        raise FileNotFoundError(f'{agent} is unavailable on this computer')
    model = free_model(agent, model)
    check = ('Zorvex runs the verification command after you exit. Use the file tools for '
             'inspection and editing, then summarize the result.' if independent_check else
             'Run relevant project checks and report the changed files, checks actually run, '
             'and outstanding issues.')
    prompt = ('Work in the selected project on this task. Inspect existing files and conventions, '
              'preserve unrelated edits, and implement the requested behavior. ' + check + '\n\nTask\n' + goal)
    mode = '--standalone' if agent == 'opencode' else '--pure'
    argv = [str(path), mode, 'run', '--model', model, '--format', 'json', '--title', 'Zorvex task', prompt]
    settings = {'model': model, 'small_model': model}
    if agent == 'opencode' and model.startswith('kilo/'):
        name = model.removeprefix('kilo/')
        settings['providers'] = {'kilo': {
            'package': '@opencode/ai/providers/openai-compatible',
            'settings': {'baseURL': 'https://ai-gateway.kilo.ai/api/v1'},
            'models': {name: {'modelID': name}},
        }}
    config = json.dumps(settings)
    env = {'OPENCODE_CONFIG_CONTENT': config, 'KILO_CONFIG_CONTENT': config,
           'OPENCODE_DISABLE_AUTOUPDATE': '1', 'KILO_DISABLE_AUTOUPDATE': '1',
           'OPENCODE_DISABLE_PROJECT_CONFIG': '1', 'OPENCODE_DISABLE_DEFAULT_PLUGINS': '1'}
    readable = [path]
    if path.name == '.kilo':
        assets = path.parent / 'tree-sitter'
        if assets.is_dir():
            readable.append(assets)
            env['KILO_TREE_SITTER_WASM_DIR'] = str(assets)
    local = model.startswith('ollama/')
    if local:
        env['OPENCODE_DISABLE_MODELS_FETCH'] = '1'
    return argv, model, {'sandboxed': True, 'allow_network': 'ollama' if local else True,
                         'readable_paths': tuple(readable), 'env': env}


def completion_status(log):
    """CLIs can emit a provider error or end with empty output even at exit 0."""
    finished = False
    with open(log, encoding='utf-8', errors='replace') as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get('type')
            if kind == 'retry':
                continue
            if kind in ('error', 'session.error') or event.get('error'):
                return 'failed'
            part = event.get('part') or {}
            if isinstance(part, dict) and (kind == 'step_finish' or part.get('type') == 'step-finish'):
                reason = part.get('reason') or event.get('reason')
                if reason in ('error', 'length', 'content-filter'):
                    return 'incomplete'
                finished = reason == 'stop'
    return 'agent_finished' if finished else 'unverified'
