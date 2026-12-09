'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('path');
const {EventEmitter} = require('events');
const b = require('./backend');

test('player root prefers the packaged copy, else the checkout', () => {
  const res = path.join('/', 'app', 'resources');
  assert.equal(b.playerRoot({resourcesPath: res, exists: p => p === path.join(res, 'player', 'music.py')}), path.join(res, 'player'));
  assert.equal(b.playerRoot({resourcesPath: res, here: '/repo/desktop', exists: () => false}), path.resolve('/repo'));
});

test('python: env override, bundled runtime, then PATH', () => {
  assert.equal(b.pythonCommand({root: '/p', env: {MUSIC_PYTHON: '/x/py'}}), '/x/py');
  const bundled = path.join('/p', 'runtime', 'python', 'pythonw.exe');
  assert.equal(b.pythonCommand({root: '/p', env: {}, platform: 'win32', exists: p => p === bundled}), bundled);
  assert.equal(b.pythonCommand({root: '/p', env: {}, platform: 'win32', exists: () => false}), 'pythonw.exe');
  assert.equal(b.pythonCommand({root: '/p', env: {}, platform: 'linux', exists: () => false}), 'python3');
});

test('worker command is the same as the Windows startup task', () => {
  assert.deepEqual(b.workerArgs('/p'), ['-X', 'utf8', '-B', path.join('/p', 'music.py'), 'ensure-worker']);
});

test('a running player is reused: no second worker', async () => {
  let spawned = 0;
  const state = await b.ensurePlayer({root: '/p', check: async () => true, spawn: () => { spawned++; }});
  assert.deepEqual(state, {started: false, ready: true});
  assert.equal(spawned, 0);
});

test('a missing player starts one detached hidden worker and waits for it', async () => {
  const calls = [];
  let up = false;
  const child = Object.assign(new EventEmitter(), {unref() { calls.push('unref'); }});
  const state = await b.ensurePlayer({
    root: '/p', env: {MUSIC_PYTHON: 'py'}, check: async () => up,
    spawn: (cmd, args, options) => { calls.push([cmd, args, options]); up = true; return child; },
    wait: async ({check}) => check(),
  });
  assert.equal(state.started, true);
  assert.equal(state.ready, true);
  assert.equal(calls[0][0], 'py');
  assert.deepEqual(calls[0][2], {cwd: '/p', detached: true, stdio: 'ignore', windowsHide: true});
  assert.ok(calls.includes('unref'));
});

test('waiting gives up at the deadline without throwing', async () => {
  let t = 0;
  const ok = await b.waitForPlayer({deadlineMs: 1000, everyMs: 300, check: async () => false,
    sleep: async ms => { t += ms; }, now: () => t});
  assert.equal(ok, false);
});

test('ping reads /api/ping from the real local server shape', async () => {
  const http = require('http');
  const server = http.createServer((req, res) => { res.statusCode = req.url === '/api/ping' ? 200 : 404; res.end('{"ok":true}'); });
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = `http://127.0.0.1:${server.address().port}/`;
  assert.equal(await b.ping(url), true);
  server.close();
  assert.equal(await b.ping('http://127.0.0.1:9/'), false);
});
