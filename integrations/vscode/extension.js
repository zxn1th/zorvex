const vscode = require('vscode');
const fs = require('fs');
const path = require('path');
const cp = require('child_process');
const crypto = require('crypto');
const ROOT = require('./bridge-root.json').root;
const REQUEST_TTL_MS = 10 * 60 * 1000;
const active = new Map();
function writeState(id, state) {
  const file = path.join(ROOT, id + '.status.json');
  const temp = file + '.tmp';
  fs.writeFileSync(temp, JSON.stringify({...state, updated: new Date().toISOString()}), {mode: 0o600});
  fs.renameSync(temp, file);
}
function equal(a, b) {
  const aa = Buffer.from(String(a || '')), bb = Buffer.from(String(b || ''));
  return aa.length === bb.length && crypto.timingSafeEqual(aa, bb);
}
function stop(proc) {
  if (proc.exitCode !== null) return;
  try { process.platform === 'win32' ? proc.kill() : process.kill(-proc.pid, 'SIGTERM'); } catch (_) {}
  const kill = setTimeout(() => {
    if (proc.exitCode === null) {
      try { process.platform === 'win32' ? proc.kill('SIGKILL') : process.kill(-proc.pid, 'SIGKILL'); } catch (_) {}
    }
  }, 2000);
  kill.unref();
}
async function handle(uri) {
  if (uri.path !== '/run') return;
  const query = new URLSearchParams(uri.query);
  const id = query.get('id');
  if (!/^[a-f0-9]{32}$/.test(id || '')) return;
  const requestPath = path.join(ROOT, id + '.request.json');
  if (!fs.existsSync(requestPath)) return;
  const request = JSON.parse(fs.readFileSync(requestPath, 'utf8'));
  if (!equal(query.get('token'), request.token) || Date.now() - request.created > REQUEST_TTL_MS) return;
  // Atomic claim: repeated URI delivery cannot execute a command twice.
  fs.renameSync(requestPath, path.join(ROOT, id + '.claimed.json'));
  if (!vscode.workspace.isTrusted) {
    writeState(id, {status: 'blocked', reason: 'VS Code workspace is not trusted'}); return;
  }
  if (fs.existsSync(path.join(ROOT, id + '.cancel'))) {
    writeState(id, {status: 'cancelled'}); return;
  }
  if (!Array.isArray(request.argv) || !request.argv.length || request.argv.some(x => typeof x !== 'string' || x.includes('\0')) || !path.isAbsolute(request.cwd) || !fs.statSync(request.cwd).isDirectory()) {
    writeState(id, {status: 'failed', reason: 'Invalid command or working directory'}); return;
  }
  const emitter = new vscode.EventEmitter();
  const closeEmitter = new vscode.EventEmitter();
  let proc, timer, poll, ended = false, stopReason;
  const log = fs.createWriteStream(path.join(ROOT, id + '.log'), {flags: 'a', mode: 0o600});
  const base = {cwd: request.cwd, argv: request.argv, target: 'vscode'};
  const finish = (code, reason) => {
    if (ended) return;
    ended = true; clearTimeout(timer); clearInterval(poll); active.delete(id);
    const status = stopReason || (code === 0 ? 'succeeded' : 'failed');
    writeState(id, {...base, status, exit_code: code, reason});
    emitter.fire(`\r\n[Zorvex · ${status}${code === null ? '' : ' · exit ' + code}]\r\n`);
    log.end(); closeEmitter.fire(code === 0 ? 0 : 1);
  };
  const pty = {
    onDidWrite: emitter.event, onDidClose: closeEmitter.event,
    open() {
      if (ended || proc) return;
      emitter.fire(`ZORVEX  /  ${request.cwd}\r\n${request.argv.join(' ')}\r\n\r\n`);
      proc = cp.spawn(request.argv[0], request.argv.slice(1), {cwd: request.cwd, shell: false,
        detached: process.platform !== 'win32', env: {...process.env, PYTHONUNBUFFERED: '1'}});
      active.set(id, proc);
      writeState(id, {...base, status: 'running', pid: proc.pid});
      for (const stream of [proc.stdout, proc.stderr]) stream.on('data', bytes => {
        log.write(bytes); emitter.fire(bytes.toString().replace(/\r?\n/g, '\r\n'));
      });
      proc.on('error', error => finish(null, error.message));
      proc.on('close', code => finish(code));
      timer = setTimeout(() => { stopReason = 'timed_out'; stop(proc); }, request.timeout * 1000);
      poll = setInterval(() => {
        if (fs.existsSync(path.join(ROOT, id + '.cancel'))) { stopReason = 'cancelled'; stop(proc); }
      }, 250);
    },
    close() { if (proc && !ended) { stopReason = 'cancelled'; stop(proc); } },
    handleInput(data) {
      if (data.includes('\x03')) { stopReason = 'cancelled'; if (proc) stop(proc); }
      else if (proc && !ended) proc.stdin.write(data);
    }
  };
  const terminal = vscode.window.createTerminal({name: 'Zorvex · ' + path.basename(request.cwd), pty});
  terminal.show(false);
}
function activate(context) {
  context.subscriptions.push(vscode.window.registerUriHandler({handleUri: uri => handle(uri).catch(error => {
    const id = new URLSearchParams(uri.query).get('id');
    if (/^[a-f0-9]{32}$/.test(id || '') && fs.existsSync(path.join(ROOT, id + '.claimed.json'))) {
      writeState(id, {status: 'failed', reason: error.message});
    }
    vscode.window.showErrorMessage('Zorvex terminal: ' + error.message);
  })}));
}
function deactivate() { for (const proc of active.values()) stop(proc); }
module.exports = {activate, deactivate, equal};
