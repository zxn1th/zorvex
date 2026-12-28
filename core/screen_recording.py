"""Opt-in, owner-controlled screen history; no recording starts on import.

The durable device grant permits only the fixed screen-only recorder. It is not
a login session and cannot authorize tools, API calls, or access to history.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import requests

from memory.vault import cipher

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / 'memory' / 'screen_recording'
LABEL = 'com.zorvex.screen-recording'
PORT = 3031
BASE = f'http://127.0.0.1:{PORT}'
MIN_FREE = 2 * 1024**3


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def owner_revision(auth):
    """Invalidate the device grant after owner recovery or factor changes."""
    with auth.connect() as db:
        owner = db.execute('SELECT salt,digest FROM owner_auth_v1 WHERE id=?', ('zenith',)).fetchone()
        factor = db.execute('SELECT secret,enabled FROM owner_mfa_v1 WHERE id=1').fetchone()
    if not owner:
        raise PermissionError('Owner enrollment required')
    return hashlib.sha256(owner[0] + owner[1] + repr(factor).encode()).hexdigest()


def binary():
    if platform.system() != 'Darwin':
        raise RuntimeError('Persistent screen recording currently supports macOS only')
    arch = {'x86_64': 'x64', 'arm64': 'arm64'}.get(platform.machine())
    path = PROJECT / 'tools/screenpipe/node_modules/@screenpipe' / f'cli-darwin-{arch}/bin/screenpipe'
    if not arch or not path.is_file() or not os.access(path, os.X_OK):
        raise RuntimeError('The bundled Screenpipe recorder is unavailable for this Mac')
    return path


def recording_permission_guidance():
    return ('Open System Settings → Privacy & Security → Screen & System Audio Recording '
            f'and allow the bundled Screenpipe recorder ({binary()}). '
            'If an old entry is already on, remove it and add the current recorder again.')


def record_args(root, retention_days):
    if type(retention_days) is not int or not 1 <= retention_days <= 30:
        raise ValueError('Choose a retention period between 1 and 30 days')
    # Do not inherit cloud credentials, shared data, recording schedules or audio.
    return ['record', '--data-dir', str(Path(root).resolve() / 'data'), '--port', str(PORT),
            '--disable-audio', '--audio-transcription-engine', 'disabled',
            '--disable-telemetry', '--disable-meeting-detector', '--app-context', 'off',
            '--disable-clipboard-capture=true', '--disable-keyboard-capture=true',
            '--disable-click-capture', '--ignore-incognito-windows=true',
            '--ignored-windows', '1Password', '--ignored-windows', 'Bitwarden',
            '--ignored-windows', 'Passwords', '--ignored-windows', 'Keychain Access',
            '--recording-detail', 'low_impact', '--capture-max-width', '1280',
            '--video-quality', 'low', '--idle-capture-interval-ms', '30000',
            '--api-auth=true', '--retention-days', str(retention_days), '--retention-mode', 'all']


def health():
    # Only metadata, never screenshots, OCR, or Screenpipe's live SQLite files.
    with requests.Session() as session:
        session.trust_env = False
        with session.get(BASE + '/health', timeout=(.5, 2), allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise RuntimeError('Recorder health unavailable')
            raw = bytearray()
            for chunk in response.iter_content(4096):
                raw.extend(chunk)
                if len(raw) > 65536:
                    raise ValueError('Recorder health response exceeded limit')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('Invalid recorder health response')
    return value


def capture_state(value, now=None):
    """A live API/PID does not prove screen capture. Require fresh frame evidence."""
    now = time.time() if now is None else now
    if not isinstance(value, dict):
        return 'unavailable'
    stamp = value.get('last_frame_timestamp')
    try:
        parsed = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            return 'not_capturing'
        at = parsed.astimezone(timezone.utc).timestamp()
        fresh = 0 <= now - at <= 180
    except (AttributeError, ValueError, TypeError, OverflowError):
        fresh = False
    if value.get('audio_status') != 'disabled':
        return 'checking_screen_only'
    if value.get('frame_status') == 'ok' and fresh:
        return 'recording'
    return 'not_capturing'


def directory_bytes(root):
    """File metadata only. Never open the live Screenpipe database."""
    total = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs if not (Path(folder) / name).is_symlink()]
        for name in files:
            path = Path(folder) / name
            try:
                if not path.is_symlink():
                    total += path.stat().st_size
            except FileNotFoundError:
                pass
    return total


class ScreenRecording:
    def __init__(self, root=ROOT, auth=None, agent_dir=None):
        self.root = Path(root).resolve()
        self.auth = auth
        self.plist = Path(agent_dir or Path.home() / 'Library/LaunchAgents') / f'{LABEL}.plist'

    def _auth(self):
        if self.auth is None:
            from core.owner_auth import OwnerAuth
            self.auth = OwnerAuth()
        return self.auth

    def config(self):
        path = self.root / 'grant.enc'
        if not path.exists():
            return {'enabled': False}
        # Never replace a missing key with a new one for an existing grant.
        if not (self.root / '.vault.key').is_file():
            raise PermissionError('Recording grant key missing')
        return json.loads(cipher(self.root).decrypt(path.read_bytes()))

    def save(self, config):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)
        atomic_write(self.root / 'grant.enc', cipher(self.root).encrypt(json.dumps(config).encode()))

    def authorized(self, config):
        return (config.get('enabled') is True and config.get('owner') == 'zenith'
                and config.get('revision') == owner_revision(self._auth()))

    def status(self):
        try:
            config = self.config()
            value = json.loads((self.root / 'status.json').read_text()) if (self.root / 'status.json').exists() else {}
            enabled = self.authorized(config)
            # Stale worker heartbeats never certify current recording.
            state = value.get('state', 'starting' if enabled else 'stopped')
            if config.get('enabled') and not enabled:
                state = 'stopped'
                value['detail'] = 'Owner authentication changed. Authorize screen recording again to resume.'
            elif enabled and time.time() - value.get('at', 0) > 20:
                state = 'not_running'
            elif not enabled and state != 'failed':
                state = 'stopped' if state == 'stopped' or not value else 'stopping'
            return {**value, 'state': state, 'enabled': enabled,
                    'data_directory': str(self.root / 'data'),
                    'retention_days': config.get('retention_days'), 'max_gib': config.get('max_gib')}
        except Exception:
            return {'state': 'error', 'enabled': False, 'detail': 'Recording configuration/status cannot be read'}

    def report(self, state, **details):
        atomic_write(self.root / 'status.json', json.dumps({'state': state, 'at': time.time(), **details}).encode())

    def enable(self, token, *, retention_days=7, max_gib=10):
        auth = self._auth()
        if not auth.valid(token):
            raise PermissionError('Current owner authentication required')
        revision = owner_revision(auth)
        executable = binary()
        record_args(self.root, retention_days)
        if type(max_gib) is not int or not 1 <= max_gib <= 100:
            raise ValueError('Choose a storage limit between 1 and 100 GiB')
        if self.authorized(self.config()):
            raise RuntimeError('Stop the current recording before changing its settings')
        with socket.socket() as probe:
            try:
                probe.bind(('127.0.0.1', PORT))
            except OSError:
                raise RuntimeError('Recording port 3031 is already in use; no existing recorder was changed') from None
        if shutil.disk_usage(self.root if self.root.exists() else self.root.parent).free < MIN_FREE:
            raise RuntimeError('At least 2 GiB free disk space is required')
        if not auth.valid(token):
            raise PermissionError('Owner session expired or revoked')
        config = {'enabled': True, 'owner': 'zenith', 'revision': revision,
                  'grant_id': uuid.uuid4().hex, 'retention_days': retention_days, 'max_gib': max_gib,
                  'created': time.time(), 'binary': str(executable)}
        self.save(config)
        self.report('starting')
        # A separate login agent avoids changing the user's existing Screenpipe service.
        payload = {'Label': LABEL, 'ProgramArguments': [sys.executable, '-m', 'core.screen_recording', '--worker'],
                   'WorkingDirectory': str(PROJECT), 'RunAtLoad': True,
                   'KeepAlive': {'SuccessfulExit': False}, 'ThrottleInterval': 60,
                   'ProcessType': 'Background', 'Umask': 0o077,
                   'StandardOutPath': '/dev/null', 'StandardErrorPath': '/dev/null'}
        try:
            self.plist.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.plist, plistlib.dumps(payload))
            # A prior stopped job may still be registered.
            subprocess.run(['/bin/launchctl', 'bootout', f'gui/{os.getuid()}/{LABEL}'],
                           capture_output=True, timeout=10)
            result = subprocess.run(['/bin/launchctl', 'bootstrap', f'gui/{os.getuid()}', str(self.plist)],
                                    capture_output=True, timeout=15)
            if result.returncode:
                raise RuntimeError('macOS could not start the recording service; check the login session and permissions')
        except Exception:
            self.save({**config, 'enabled': False})
            self.plist.unlink(missing_ok=True)
            self.report('failed', detail='Service installation failed; recording disabled')
            raise
        return self.status()

    def stop(self):
        # Local emergency stop requires no login. Cannot enable capture or read data.
        (self.root / 'grant.enc').unlink(missing_ok=True)
        # The supervisor checks the grant every two seconds and reaps its child.
        self.plist.unlink(missing_ok=True)
        return self.status()

    def run(self, stop_event=None):
        import fcntl
        stop_event = stop_event or threading.Event()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.root / 'worker.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            self._supervise(stop_event)

    def _supervise(self, stop_event):
        process = None
        try:
            config = self.config()
            if not self.authorized(config):
                self.report('stopped', detail='No current device recording authorization')
                return
            grant_id = config['grant_id']
            # Isolated, explicit local settings; no inherited provider/sync credentials.
            env = {key: os.environ[key] for key in ('HOME', 'USER', 'TMPDIR', 'LANG') if key in os.environ}
            env.update(PATH='/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin', SCREENPIPE_CLI=str(binary()))
            data = self.root / 'data'
            data.mkdir(exist_ok=True, mode=0o700)
            attempts = 0
            used, last_scan, last_poll = 0, 0, time.monotonic()
            while not stop_event.is_set():
                current = self.config()
                if current.get('grant_id') != grant_id or not self.authorized(current):
                    break
                now = time.monotonic()
                # Give the native recorder time to recover after system sleep.
                if now - last_poll > 20 and process is not None:
                    started = now
                last_poll = now
                if now - last_scan >= 60 or last_scan == 0:
                    used, last_scan = directory_bytes(data), now
                if used >= config['max_gib'] * 1024**3 or shutil.disk_usage(data).free < MIN_FREE:
                    raise RuntimeError('Storage limit reached; recording stopped without deleting extra history')
                if process is None or process.poll() is not None:
                    if attempts >= 3:
                        raise RuntimeError(f'Recorder failed three times (exit {process.returncode}); explicit restart required')
                    attempts += 1
                    self.report('starting', attempt=attempts, storage_bytes=used)
                    process = subprocess.Popen(
                        ['/bin/bash', '-c', 'cd "$(mktemp -d)" && exec ${SCREENPIPE_CLI:-bun x screenpipe@latest} "$@"',
                         'zorvex-screen-recorder', *record_args(self.root, config['retention_days'])],
                        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    started = time.monotonic()
                    stop_event.wait(2)
                    continue
                try:
                    value = health()
                    state = capture_state(value)
                    stamp = value.get('last_frame_timestamp')
                except Exception:
                    state, stamp, value = 'unavailable', None, {}
                if value.get('audio_status') not in (None, 'unknown', 'disabled'):
                    raise RuntimeError('Screen-only policy violated: audio is not disabled; recorder stopped')
                self.report(state, last_frame=stamp, storage_bytes=used, attempt=attempts)
                if state != 'recording' and time.monotonic() - started > 180:
                    raise RuntimeError('No fresh screen frames. Allow the bundled screenpipe recorder '
                                       'in System Settings → Privacy & Security → Screen & System Audio Recording.')
                if state == 'recording':
                    started = time.monotonic()
                stop_event.wait(2)
            self.report('stopping')
        except Exception as exc:
            self.report('failed', detail=str(exc)[:240])
            # No unattended restart after repeated failure or exhausted storage.
            (self.root / 'grant.enc').unlink(missing_ok=True)
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            if (self.root / 'status.json').exists():
                last = json.loads((self.root / 'status.json').read_text())
                if last.get('state') != 'failed':
                    self.report('stopped')


def main():
    if '--worker' in sys.argv:
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        ScreenRecording().run(stop)
    else:
        from core.screen_recording_ui import main as controls
        controls()


if __name__ == '__main__':
    main()
