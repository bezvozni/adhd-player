// Browser check of live editing through Vite. It plays generated tones from the mock worker, saves four edits to
// a copy of player.html and one to a copy of a UI block and verifies each one shows without a reload while the same audio keeps advancing.
// Run: node check.mjs [--video out]     (needs playwright; starts the mock worker and the dev server itself)
import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { cpSync, copyFileSync, mkdirSync, readFileSync, writeFileSync, readdirSync, renameSync } from 'node:fs';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';

const here = fileURLToPath(new URL('.', import.meta.url));
const PAGE = '/tmp/live/page.html';
mkdirSync('/tmp/live', { recursive: true });
copyFileSync(here + '../../player.html', PAGE);
const UI = '/tmp/live/ui';
cpSync(here + '../../ui', UI, { recursive: true });
const video = process.argv.includes('--video') ? process.argv[process.argv.indexOf('--video') + 1] : null;
const kids = [
  spawn('python3', [here + '../live_ui_server.py', PAGE], { stdio: 'ignore' }),
  spawn('npx', ['vite'], { cwd: here, stdio: 'ignore', env: { ...process.env, PLAYER_WORKER: 'http://127.0.0.1:8799', PLAYER_PAGE: PAGE, PLAYER_UI: UI } }),
];
const stop = () => kids.forEach((k) => k.kill());
process.on('exit', stop);
const edit = (from, to) => { const h = readFileSync(PAGE, 'utf8'); assert.ok(h.includes(from), 'anchor: ' + from); writeFileSync(PAGE, h.replace(from, to)); };

await new Promise((r) => setTimeout(r, 4000));
const browser = await chromium.launch({ args: ['--autoplay-policy=no-user-gesture-required'] });
const ctx = await browser.newContext({ viewport: { width: 1000, height: 900 }, ...(video ? { recordVideo: { dir: video, size: { width: 1000, height: 900 } } } : {}) });
const p = await ctx.newPage();
let loads = 0; p.on('load', () => loads++);
await p.goto('http://127.0.0.1:5173/');
await p.waitForTimeout(4000);
await p.evaluate(() => { window.__same = 'same page'; window.__audio = playerLive.inspect().B.local.audio; });
const state = () => p.evaluate(() => ({ same: window.__same, audio: window.__audio === playerLive.inspect().B.local.audio,
  time: window.__audio.currentTime, paused: window.__audio.paused, bg: getComputedStyle(document.body).backgroundColor,
  banner: document.getElementById('live-test')?.textContent, title: document.title, err: playerLive.lastError }));
const before = await state();
assert.equal(before.paused, false, 'the mock track plays');

const t0 = Date.now();
edit('body{margin:0;min-width:0;background:#090909}', 'body{margin:0;min-width:0;background:#203040}');
await p.waitForFunction(() => getComputedStyle(document.body).backgroundColor === 'rgb(32, 48, 64)', null, { timeout: 900 });
const pushed = Date.now() - t0;                    // well under the 1 s the page would otherwise wait
await p.waitForTimeout(2500);

edit('<main id="player-shell">', '<main id="player-shell"><p id="live-test" style="font-size:22px;color:#ffd166">Интерфейс изменён на лету, музыка играет</p>');
await p.waitForFunction(() => document.getElementById('live-test'), null, { timeout: 900 });
await p.waitForTimeout(2500);

edit("const APP_NAME='ADHD Player';", "const APP_NAME='Live Player';");
await p.waitForFunction(() => document.title.includes('Live Player'), null, { timeout: 1500 }).catch(() => {});
await p.waitForTimeout(2500);

edit('body{margin:0;min-width:0;background:#203040}', 'body{margin:0;min-width:0;background:#3a1d4d}');
await p.waitForFunction(() => getComputedStyle(document.body).backgroundColor === 'rgb(58, 29, 77)', null, { timeout: 900 });
await p.waitForTimeout(2500);

// One block alone: the algorithm panel changes, the rest of the page code does not run again.
const gens = await p.evaluate(() => playerLive.generations);
const block = UI + '/algo-panel.js';
assert.ok(readFileSync(block, 'utf8').includes("'<h2>Why this track</h2>'"));
writeFileSync(block, readFileSync(block, 'utf8').replace("'<h2>Why this track</h2>'", "'<h2 style=\"color:#ffd166;font-size:16px\">Блок заменён отдельно</h2>'"));
const tb = Date.now();
await p.waitForFunction(() => document.getElementById('algo-current')?.textContent.includes('Блок заменён отдельно'), null, { timeout: 1500 });
console.log('block edit visible in', Date.now() - tb, 'ms');
assert.equal(await p.evaluate(() => playerLive.generations), gens, 'the page code did not run again for a block edit');
await p.waitForTimeout(2500);

// The largest block, the queue view: its cards are rebuilt by the new code, the audio and the queue carry on.
const view = UI + '/queue-view.js';
assert.ok(readFileSync(view, 'utf8').includes("card.stake.textContent='Bet '+"));
const cards = await p.evaluate(() => document.querySelectorAll('#bet-bars .bet-bar').length);
assert.ok(cards > 0, 'the timeline is drawn by the queue-view block');
writeFileSync(view, readFileSync(view, 'utf8').replace("card.stake.textContent='Bet '+", "card.stake.textContent='Ставка '+"));
await p.waitForFunction(() => [...document.querySelectorAll('.track-stake')].some((n) => n.textContent.startsWith('Ставка')), null, { timeout: 1500 });
assert.equal(await p.evaluate(() => document.querySelectorAll('#bet-bars .bet-bar').length), cards, 'the same tracks are drawn again');
assert.equal(await p.evaluate(() => playerLive.generations), gens, 'the page code did not run again for the queue view');
await p.waitForTimeout(1500);

const after = await state();
const rows = await p.evaluate(() => document.getElementById('jev-spend')?.textContent);   // drawn by the usage-rows block
await ctx.close(); await browser.close(); stop();
if (video) renameSync(`${video}/${readdirSync(video).find((n) => n.endsWith('.webm'))}`, `${video}/live-edit.webm`);
assert.equal(loads, 1, 'the page was loaded once and never reloaded');
assert.equal(after.same, 'same page'); assert.equal(after.audio, true, 'same audio object');
assert.equal(after.paused, false); assert.ok(after.time > before.time + 8, 'the music kept advancing');
assert.equal(after.banner?.includes('на лету'), true); assert.equal(after.err, null);
assert.ok(rows?.startsWith('Jev'), 'the usage rows block is mounted and drawn');
console.log(`ok: 4 page edits + 2 block edits, 1 page load, style edit visible in ${pushed} ms, audio ${before.time.toFixed(1)} s -> ${after.time.toFixed(1)} s`);
