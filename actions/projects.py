"""Persistent project plans with revision history and explicit task status."""
import json
import re
from pathlib import Path
from memory.history import connect

ROOT = Path(__file__).resolve().parent.parent / 'projects'


def projects(parameters, **kwargs):
    action = parameters.get('action', 'list')
    name = str(parameters.get('name', ''))
    if action != 'list' and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', name):
        raise ValueError('Use a project name containing letters, numbers, underscores or hyphens')

    if action == 'cancel':
        authority = kwargs.get('authority')
        with connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS projects(name TEXT PRIMARY KEY, plan TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS project_revisions(name TEXT, revision INTEGER, plan TEXT, status TEXT, PRIMARY KEY(name,revision))')
            row = db.execute('SELECT plan,status,revision FROM projects WHERE name=?', (name,)).fetchone()
            if row is None:
                raise ValueError('Project does not exist')
            has_jobs = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_jobs'").fetchone()
            active_jobs = ([r[0] for r in db.execute(
                "SELECT id FROM project_jobs WHERE project=? AND status IN ('queued','running')",
                (name,))] if has_jobs else [])
            if active_jobs:
                if authority is None:
                    raise PermissionError('Owner authority is required to stop running project jobs')
                authority.check(write=True, admin=True)
            revision = row[2]
            if row[1] != 'cancelled':
                revision += 1
                cursor = db.execute(
                    'UPDATE projects SET status=?,revision=? WHERE name=? AND revision=?',
                    ('cancelled', revision, name, row[2]))
                if cursor.rowcount != 1:
                    raise ValueError('Project changed: get the latest revision before cancelling')
                db.execute('INSERT INTO project_revisions VALUES(?,?,?,?)',
                           (name, revision, row[0], 'cancelled'))

        stopped, failed = [], []
        if active_jobs:
            from actions.project_runner import project_runner
            for job in active_jobs:
                try:
                    project_runner({'action': 'cancel', 'job': job}, authority=authority)
                    stopped.append(job)
                except Exception:
                    failed.append(job)
        result = {'name': name, 'status': 'cancelled', 'revision': revision,
                  'stopped_jobs': stopped}
        if failed:
            result['warning'] = 'Project marked cancelled, but some running jobs did not stop.'
            result['jobs_not_stopped'] = failed
        return json.dumps(result)

    with connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS projects(name TEXT PRIMARY KEY, plan TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS project_revisions(name TEXT, revision INTEGER, plan TEXT, status TEXT, PRIMARY KEY(name,revision))')
        if action == 'list':
            return json.dumps(db.execute('SELECT name,status,revision FROM projects ORDER BY name').fetchall())
        if action == 'create':
            plan = str(parameters.get('plan', '')).strip()
            if not plan:
                raise ValueError('Provide a project plan with objective and next steps')
            db.execute('INSERT INTO projects VALUES(?,?,?,1)', (name, plan, 'planned'))
            db.execute('INSERT INTO project_revisions VALUES(?,1,?,?)', (name, plan, 'planned'))
            folder = ROOT / name
            folder.mkdir(parents=True, exist_ok=True)
            return json.dumps({'name': name, 'status': 'planned', 'revision': 1, 'workspace': str(folder), 'plan': plan})
        row = db.execute('SELECT plan,status,revision FROM projects WHERE name=?', (name,)).fetchone()
        if row is None:
            raise ValueError('Project does not exist')
        if action == 'get':
            return json.dumps({'name': name, 'plan': row[0], 'status': row[1], 'revision': row[2], 'workspace': str(ROOT / name)})
        if action != 'update':
            raise ValueError('Use create, list, get, update or cancel')
        if parameters.get('revision') != row[2]:
            raise ValueError('Project changed: get the latest revision before updating')
        status = parameters.get('status', row[1])
        if status not in ('planned', 'active', 'blocked', 'completed', 'archived', 'cancelled'):
            raise ValueError('Invalid project status')
        plan = str(parameters.get('plan', row[0])).strip()
        if not plan:
            raise ValueError('Plan cannot be empty')
        revision = row[2] + 1
        cursor = db.execute('UPDATE projects SET plan=?,status=?,revision=? WHERE name=? AND revision=?', (plan, status, revision, name, row[2]))
        if cursor.rowcount != 1:
            raise ValueError('Concurrent update: reload the project')
        db.execute('INSERT INTO project_revisions VALUES(?,?,?,?)', (name, revision, plan, status))
        return json.dumps({'name': name, 'status': status, 'revision': revision})


TOOL = {'name': 'projects', 'tier': 'core', 'description': 'Create and maintain persistent project plans. Get the current revision before updating. Use action=cancel to stop a project, cancel its active registered command jobs, and record a cancelled status without deleting its history. Plans do not execute code: use development and file tools for actual work, then record verified progress.',
        'parameters': {'type': 'OBJECT', 'properties': {**{k: {'type': 'STRING'} for k in ('action','name','plan','status')}, 'revision': {'type': 'INTEGER'}}, 'required': ['action']}, 'handler': projects}
