"""Durable, explicitly requested command jobs; interrupted work requires retry."""
import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from memory.history import connect
from actions import projects
from core.sandbox import (CancellationToken, cleanup_profile, popen,
                          terminate_process_tree, validate_workspace_dir)

_PROCESSES = {}
_TOKENS = {}
_LOCK = threading.RLock()


class OwnerRevoked(PermissionError):
    """The bound owner session expired while a command was queued or running."""


def _check_owner(authority):
    try:
        authority.check(write=True, admin=True)
    except PermissionError as exc:
        raise OwnerRevoked(str(exc)) from exc


def _schema(db):
    db.execute('CREATE TABLE IF NOT EXISTS project_jobs(id TEXT PRIMARY KEY, project TEXT, argv TEXT, status TEXT, exit_code INTEGER, log TEXT)')


def _set(job, status, code=None):
    with connect() as db:
        _schema(db)
        db.execute('UPDATE project_jobs SET status=?,exit_code=? WHERE id=?', (status, code, job))


def _kill(proc):
    terminate_process_tree(proc, grace=3)


def _owner_terminal(argv, *, cwd, timeout, cancellation, **streams):
    # Used only by the reviewed local terminal action. Inherit the user's shell
    # tools and home directory without copying provider or session credentials.
    env = {name: os.environ[name] for name in
           ('HOME', 'USER', 'PATH', 'LANG', 'LC_ALL', 'TMPDIR', 'SYSTEMROOT')
           if name in os.environ}
    proc = subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=os.name == 'posix', **streams)
    if not cancellation.register(proc):
        from core.sandbox import ExecutionCancelled
        raise ExecutionCancelled(cancellation.reason)
    return proc


def _stage(job, argv, folder, stream, deadline, authority, token, caller_token, options):
    from core.sandbox import ExecutionCancelled

    proc = None
    try:
        with _LOCK:
            token.check()
            if caller_token:
                caller_token.check()
            _check_owner(authority)
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(argv, 0)
            timeout = max(1, int(deadline - time.monotonic()))
            launcher = _owner_terminal if options.get('owner_terminal') else popen
            launch_options = {} if launcher is _owner_terminal else options
            proc = launcher(argv, cwd=folder, timeout=timeout, cancellation=token,
                            stdout=stream, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            text=True, **launch_options)
            if caller_token and not caller_token.register(proc):
                raise ExecutionCancelled(caller_token.reason)
            _PROCESSES[job] = proc
            _set(job, 'running')
        while True:
            _check_owner(authority)
            token.check()
            if caller_token:
                caller_token.check()
            code = proc.poll()
            if code is not None:
                return code
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(argv, timeout)
            time.sleep(.1)
    finally:
        if proc is not None:
            if proc.poll() is None:
                _kill(proc)
            if caller_token:
                caller_token.unregister(proc)
            token.unregister(proc)
            cleanup_profile(proc)


def _run(job, argv, folder, log, timeout, authority, token, caller_token, options,
         verification, agent, on_finish):
    from core.sandbox import ExecutionCancelled

    deadline = time.monotonic() + timeout
    code = None
    status = 'failed'
    try:
        with open(log, 'a', encoding='utf-8', buffering=1) as stream:
            code = _stage(job, argv, folder, stream, deadline, authority, token,
                          caller_token, options)
            status = 'succeeded' if code == 0 else 'failed'
            if agent:
                from core.coding_agents import completion_status
                status = completion_status(log) if code == 0 else 'failed'
                if verification:
                    agent_status, agent_code = status, code
                    code = None
                    stream.write('\nZorvex verification command: ' + json.dumps(verification) + '\n')
                    check_code = _stage(job, verification, folder, stream, deadline, authority,
                                        token, caller_token, {'sandboxed': True, 'workspace_roots': (folder,)})
                    stream.write(f'\nAgent: {agent_status} (exit {agent_code}). Verification exit: {check_code}.\n')
                    if agent_status == 'agent_finished':
                        code = check_code
                        status = 'checks_passed' if code == 0 else 'checks_failed'
                    else:
                        # A pre-existing file may already satisfy a check. Its result
                        # must never turn a failed or incomplete agent run into success.
                        code = agent_code
    except OwnerRevoked as exc:
        status = 'revoked'
        with open(log, 'a', encoding='utf-8') as stream:
            stream.write('\nAuthorization error: ' + str(exc))
    except ExecutionCancelled:
        status = 'cancelled'
    except subprocess.TimeoutExpired:
        status = 'timed_out'
    except Exception as exc:
        status = 'failed'
        with open(log, 'a', encoding='utf-8') as stream:
            stream.write('\nRunner error: ' + str(exc))
    finally:
        with _LOCK:
            if _PROCESSES.get(job) == 'cancelled':
                status = 'cancelled'
            else:
                _set(job, status, code)
            _PROCESSES.pop(job, None)
            _TOKENS.pop(job, None)
        if on_finish:
            on_finish(status, code)


def queue_job(argv, folder, timeout, authority, cancellation=None, *, project=None,
              options=None, verification=None, agent=False, job=None, on_finish=None):
    """Queue a validated job. Launch policy comes from trusted code outside tool arguments."""
    from memory import history
    authority.check(write=True, admin=True)
    if cancellation is not None:
        cancellation.check()
    job = job or uuid.uuid4().hex
    logs = history.DB_PATH.parent / 'command-logs'
    logs.mkdir(mode=0o700, exist_ok=True)
    log = str(logs / (job + '.log'))
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    token = CancellationToken()
    with _LOCK:
        with connect() as db:
            _schema(db)
            db.execute('INSERT INTO project_jobs VALUES(?,?,?,?,?,?)',
                       (job, project or str(folder), json.dumps(argv), 'queued', None, log))
        _PROCESSES[job] = None
        _TOKENS[job] = token
        threading.Thread(target=_run, name='command-' + job[:8], daemon=True,
                         args=(job, tuple(argv), folder, log, timeout, authority, token, cancellation,
                               options or {'sandboxed': True}, verification, agent, on_finish)).start()
    return json.dumps({'job': job, 'status': 'queued', 'log': log})


def project_runner(parameters, **kwargs):
    authority = kwargs.get('authority')
    caller_token = kwargs.get('cancellation')
    if authority is None:
        raise PermissionError('Owner authority is required to manage command jobs')
    authority.check(write=True, admin=True)
    action = parameters.get('action', 'list')
    if action == 'start':
        project = str(parameters.get('project', ''))
        if project and parameters.get('cwd'):
            raise ValueError('Choose project or cwd, not both')
        if project:
            info = json.loads(projects.projects({'action': 'get', 'name': project}))
        elif parameters.get('cwd'):
            folder = validate_workspace_dir(parameters['cwd'])
            project = str(folder)
            info = {'workspace': str(folder), 'status': 'active'}
        else:
            raise ValueError('Provide a project name or explicit working directory')
        if info['status'] == 'archived':
            raise ValueError('Restore the archived project before running commands')
        argv = parameters.get('argv')
        if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or '\0' in a for a in argv):
            raise ValueError('Provide a non-empty argv array of strings')
        timeout = max(1, min(int(parameters.get('timeout', 300)), 3600))
        folder = validate_workspace_dir(info['workspace'])
        on_finish = kwargs.get('on_finish')
        options = {'on_finish': on_finish} if callable(on_finish) else {}
        return queue_job(argv, folder, timeout, authority, caller_token, project=project, **options)
    with _LOCK:
        with connect() as db:
            _schema(db)
            db.row_factory = __import__('sqlite3').Row
            rows = [dict(r) for r in db.execute('SELECT * FROM project_jobs ORDER BY rowid DESC')]
            # Never replay commands on restart: a previous command may have had effects.
            for row in rows:
                if row['status'] in ('queued', 'running') and row['id'] not in _PROCESSES:
                    db.execute('UPDATE project_jobs SET status=? WHERE id=?', ('interrupted', row['id']))
                    row['status'] = 'interrupted'
        if action == 'list':
            return json.dumps(rows[:100])
        job = parameters.get('job')
        row = next((r for r in rows if r['id'] == job), None)
        if row is None:
            raise ValueError('Unknown job')
        if action == 'cancel':
            proc = _PROCESSES.get(job)
            if job not in _PROCESSES:
                return json.dumps(row)
            _PROCESSES[job] = 'cancelled'
            token = _TOKENS.get(job)
            if token is not None:
                token.cancel('owner cancelled project command')
            if isinstance(proc, subprocess.Popen):
                _kill(proc)
            _set(job, 'cancelled')
            return json.dumps({'job': job, 'status': 'cancelled'})
        if action != 'status':
            raise ValueError('Use start, list, status or cancel')
        log = Path(row['log'])
        if log.exists():
            with log.open('rb') as stream:
                stream.seek(max(0, log.stat().st_size - 12000))
                row['log_tail'] = stream.read().decode('utf-8', errors='replace')
        return json.dumps(row)


TOOL = {'name': 'project_runner', 'description': 'Run explicitly requested commands only inside registered project workspaces, with durable job status and logs. argv is an argument array, not shell text. On macOS commands run in a deny-by-default sandbox with workspace writes and no network. Check status to verify completion. Interrupted jobs are never automatically replayed; inspect effects before retrying.',
        'parameters': {'type': 'OBJECT', 'properties': {**{k: {'type': 'STRING'} for k in ('action','project','job','cwd')}, 'argv': {'type': 'ARRAY', 'items': {'type': 'STRING'}}, 'timeout': {'type': 'INTEGER'}}, 'required': ['action']}, 'handler': project_runner}
