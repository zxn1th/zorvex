/* Offline checks for remote command delivery; no browser, accounts or network. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const html = fs.readFileSync(path.join(__dirname, '../dashboard/static/app.html'), 'utf8');
const commandCode = html.slice(html.indexOf('let _sendingCommand ='),
  html.indexOf("document.getElementById('inp').addEventListener"));

function harness(fetch) {
  const input = { value: '  Open notes  ' };
  const messages = [];
  const errors = [];
  const context = vm.createContext({
    document: { getElementById: () => input },
    _encrypt: async () => null,
    _authFetch: (...args) => fetch(input, ...args),
    append: (...args) => messages.push(args),
    sys: text => errors.push(text)
  });
  vm.runInContext(commandCode, context);
  return { input, messages, errors, send: () => context.doSend(), wake: () => context.doWake() };
}

test('accepted command clears only the submitted text and records it', async () => {
  let body;
  const ui = harness(async (_input, _url, options) => {
    body = JSON.parse(options.body);
    return { ok: true, json: async () => ({ ok: true }) };
  });
  await ui.send();
  assert.deepEqual(body, { text: 'Open notes' });
  assert.equal(ui.input.value, '');
  assert.deepEqual(ui.messages, [['user', 'Open notes']]);
  assert.deepEqual(ui.errors, []);
});

test('rejected command remains editable and reports the server cause', async () => {
  const ui = harness(async () => ({ ok: false, json: async () => ({ error: 'Queue is full' }) }));
  await ui.send();
  assert.equal(ui.input.value, '  Open notes  ');
  assert.deepEqual(ui.messages, []);
  assert.deepEqual(ui.errors, ['Queue is full']);
});

test('text typed while sending is preserved after acceptance', async () => {
  const ui = harness(async input => {
    input.value = 'A new request';
    return { ok: true, json: async () => ({ ok: true }) };
  });
  await ui.send();
  assert.equal(ui.input.value, 'A new request');
});

test('a network failure does not discard the command', async () => {
  const ui = harness(async () => { throw new Error('Connection unavailable'); });
  await ui.send();
  assert.equal(ui.input.value, '  Open notes  ');
  assert.deepEqual(ui.messages, []);
  assert.deepEqual(ui.errors, ['Connection unavailable']);
});

test('repeated Enter while a command is pending enqueues only once', async () => {
  let accept;
  let began;
  let calls = 0;
  const response = new Promise(resolve => { accept = resolve; });
  const started = new Promise(resolve => { began = resolve; });
  const ui = harness(async () => { calls += 1; began(); return response; });
  const first = ui.send();
  const second = ui.send();
  await started;
  assert.equal(calls, 1);
  accept({ ok: true, json: async () => ({ ok: true }) });
  await Promise.all([first, second]);
  assert.equal(ui.messages.length, 1);
});
