// M43: everything the desktop shell needs to know about the existing local player, without Electron,
// so it can be tested with plain Node. The shell never re-implements the player: it starts the same
// Python worker (music.py ensure-worker) and shows the same page on 127.0.0.1:8791.
'use strict';
const fs = require('fs');
const path = require('path');
const http = require('http');

const PLAYER_URL = 'http://127.0.0.1:8791/';

// Where the player source lives: packaged builds carry it in resources/player, a checkout uses the parent folder.
function playerRoot({resourcesPath, here = __dirname, exists = fs.existsSync} = {}) {
  const packaged = resourcesPath && path.join(resourcesPath, 'player');
  if (packaged && exists(path.join(packaged, 'music.py'))) return packaged;
  return path.resolve(here, '..');
}

// Python: MUSIC_PYTHON, then a bundled runtime (portable build), then pythonw/python from PATH.
function pythonCommand({root, env = process.env, platform = process.platform, exists = fs.existsSync} = {}) {
  if (env.MUSIC_PYTHON) return env.MUSIC_PYTHON;
  const windows = platform === 'win32';
  const bundled = windows ? [path.join(root, 'runtime', 'python', 'pythonw.exe')]
                          : [path.join(root, 'runtime', 'python', 'bin', 'python3')];
  for (const candidate of bundled) if (exists(candidate)) return candidate;
  return windows ? 'pythonw.exe' : 'python3';
}

function workerArgs(root) {
  return ['-X', 'utf8', '-B', path.join(root, 'music.py'), 'ensure-worker'];
}

function ping(url = PLAYER_URL, timeoutMs = 1000, get = http.get) {
  return new Promise(resolve => {
    const request = get(new URL('api/ping', url), response => {
      response.resume();
      resolve(response.statusCode === 200);
    });
    request.on('error', () => resolve(false));
    request.setTimeout(timeoutMs, () => { request.destroy(); resolve(false); });
  });
}

// Wait until the player answers; returns true/false, never throws.
async function waitForPlayer({deadlineMs = 30000, everyMs = 500, check = ping, sleep = ms => new Promise(r => setTimeout(r, ms)), now = Date.now} = {}) {
  const until = now() + deadlineMs;
  while (true) {
    if (await check()) return true;
    if (now() >= until) return false;
    await sleep(everyMs);
  }
}

// Start the worker only when no player answers: one worker, never a second one (music.py also guards this).
async function ensurePlayer({root, spawn, check = ping, wait = waitForPlayer, env = process.env, platform = process.platform, exists = fs.existsSync} = {}) {
  if (await check()) return {started: false, ready: true};
  const command = pythonCommand({root, env, platform, exists});
  const child = spawn(command, workerArgs(root), {cwd: root, detached: true, stdio: 'ignore', windowsHide: true});
  child.on?.('error', () => {});
  child.unref?.();
  return {started: true, ready: await wait({check}), command};
}

module.exports = {PLAYER_URL, playerRoot, pythonCommand, workerArgs, ping, waitForPlayer, ensurePlayer};
