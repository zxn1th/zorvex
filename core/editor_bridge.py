"""Single-use local VS Code handoff, with durable receipts and no shell interpolation."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time
import uuid
import zipfile
from urllib.parse import urlencode

BASE = Path(__file__).resolve().parent.parent
ROOT = BASE / 'config' / 'editor-bridge'
EXTENSION = 'zorvex.workspace-bridge'
# VS Code can take a couple of minutes to start its extension host after an
# update or a cold launch. Keep the one-use URI valid through that startup
# window, while still giving the job a firm expiry and never replaying it.
REQUEST_TTL_MS = 10 * 60 * 1000


def executable():
    found = shutil.which('code')
    candidate = Path('/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code')
    return found or (str(candidate) if candidate.is_file() else None)


def cli(arguments):
    code = executable()
    if not code:
        raise RuntimeError('VS Code command-line launcher was not found')
    result = subprocess.run([code, *arguments], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError('VS Code did not accept the request: ' + result.stderr[-600:])
    return result.stdout


def installed():
    return EXTENSION in {line.split('@')[0].strip() for line in cli(['--list-extensions']).splitlines()}


def package():
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == 'posix':
        ROOT.chmod(0o700)
    output = ROOT / 'zorvex-workspace-bridge.vsix'
    manifest = '''<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011"><Metadata><Identity Language="en-US" Id="workspace-bridge" Version="1.0.0" Publisher="zorvex"/><DisplayName>Zorvex Workspace Bridge</DisplayName><Description xml:space="preserve">Local command execution in VS Code.</Description><Tags/><Categories>Other</Categories><GalleryFlags>Public</GalleryFlags><Properties><Property Id="Microsoft.VisualStudio.Code.Engine" Value="^1.85.0"/></Properties></Metadata><Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation><Dependencies/><Assets><Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/></Assets></PackageManifest>'''
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('extension.vsixmanifest', manifest)
        archive.writestr('[Content_Types].xml', '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="json" ContentType="application/json"/><Default Extension="js" ContentType="application/javascript"/><Default Extension="vsixmanifest" ContentType="text/xml"/></Types>')
        for name in ('package.json', 'extension.js'):
            archive.write(BASE / 'integrations' / 'vscode' / name, 'extension/' + name)
        archive.writestr('extension/bridge-root.json', json.dumps({'root': str(ROOT)}))
    return output


def install():
    cli(['--install-extension', str(package()), '--force'])
    if not installed():
        raise RuntimeError('VS Code did not report the bridge as installed')
    return {'installed': True, 'extension': EXTENSION}


def open_path(value, line=None):
    path = Path(value).expanduser().resolve(strict=True)
    args = ['--reuse-window']
    if line is not None:
        if not path.is_file() or int(line) < 1:
            raise ValueError('Line navigation needs a file and a positive line number')
        args += ['--goto', str(path) + ':' + str(int(line))]
    else:
        args += [str(path)]
    cli(args)
    return {'status': 'unverified', 'path': str(path), 'reason': 'VS Code accepted the open request; editor visibility was not observed'}


def launch(cwd, argv, timeout=300):
    folder = Path(cwd).expanduser().resolve(strict=True)
    if not folder.is_dir():
        raise ValueError('cwd must be an existing directory')
    if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or '\0' in a for a in argv):
        raise ValueError('Provide a non-empty argument array')
    if not installed():
        raise RuntimeError('The VS Code bridge is not installed; use install_bridge first')
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    job, token = uuid.uuid4().hex, secrets.token_urlsafe(32)
    request = {'id': job, 'token': token, 'cwd': str(folder), 'argv': argv,
               'timeout': max(1, min(int(timeout), 3600)), 'created': time.time()*1000}
    path = ROOT / (job + '.request.json')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(request, stream)
    try:
        cli(['--open-url', 'vscode://' + EXTENSION + '/run?' + urlencode({'id': job, 'token': token})])
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {'job': job, 'status': 'queued', 'target': 'vscode', 'cwd': str(folder)}


def status(job):
    if not re.fullmatch(r'[a-f0-9]{32}', str(job)):
        raise ValueError('Invalid editor job ID')
    state = ROOT / (job + '.status.json')
    request_path = ROOT / (job + '.request.json')
    claimed = ROOT / (job + '.claimed.json')
    source = claimed if claimed.exists() else request_path
    if not source.exists() and not state.exists():
        raise ValueError('Unknown editor job')
    request = json.loads(source.read_text()) if source.exists() else {}
    result = {'job': job, 'target': 'vscode', 'cwd': request.get('cwd'), 'argv': request.get('argv'), 'status': 'queued'}
    if state.exists():
        result.update(json.loads(state.read_text()))
        if result.get('status') == 'running' and result.get('pid'):
            import psutil
            if not psutil.pid_exists(result['pid']):
                result['status'] = 'interrupted'
    elif time.time()*1000-request.get('created', 0) > REQUEST_TTL_MS:
        result['status'] = 'unacknowledged'
        result['reason'] = 'VS Code did not acknowledge this request; it will not be replayed automatically'
    log = ROOT / (job + '.log')
    if log.exists():
        with log.open('rb') as stream:
            stream.seek(max(0, log.stat().st_size-12000))
            result['log_tail'] = stream.read().decode('utf8', 'replace')
    return result


def jobs():
    ids = {p.name.split('.')[0] for p in ROOT.glob('*.json') if re.match(r'^[a-f0-9]{32}\.', p.name)}
    return [status(job) for job in sorted(ids, key=lambda j: max((p.stat().st_mtime for p in ROOT.glob(j+'.*')), default=0), reverse=True)[:30]]


def cancel(job):
    state = status(job)
    if state['status'] not in ('queued', 'running'):
        return state
    (ROOT / (job + '.cancel')).touch(mode=0o600)
    return {'job': job, 'status': 'cancel_requested', 'target': 'vscode'}
