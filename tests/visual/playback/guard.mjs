// The playback guard (#434): the owner's rule is that playback never breaks, whoever changes the code. This run is
// the real page (player.html and ui/ of this checkout) in real Chromium, talking over real sockets to a stand-in
// worker that is as slow as the owner's busy one: one connection per request (Connection: close, as the worker's
// HTTP/1.0), /api/next 8-25 s, /api/event 7-13 s, /api/stats 3-5 s, audio sent slowly after a first-byte delay, and
// Range answers capped at 1 MiB. The audio is synthetic Opus made with ffmpeg. Random skips (the skip key's `altx`, as
// keys.py sends it), quick bursts of skips (once a run four presses a second apart, #441), a hold of the skip key
// that skims (once a run, #544: skimstart, 7 s, skimstop)
// and natural track ends, for MINUTES minutes per seed. It measures from inside the page, every 50 ms, the time from
// each skip to the next track sounding, every silence after the first start and every stall of the playing track,
// and fails when playback breaks:
//   - a playing track stalls, or the music goes silent after the first start (a gap over 150 ms);
//   - a skip to a track whose file the page holds takes over 0.5 s to sound, any skip over 2.5 s, or a skip never
//     sounds;
//   - the first track sounds more than 3 s after the worker first named it;
//   - a press ends in no skip, as when one came while a skip still waited for its track (#479);
//   - a 7 s hold skims fewer than two tracks, or the track changes after its release (each step is a skip, held
//     to the same limits);
//   - a press through the exe's key window (#540: keys.py -> the exe -> a web message, no worker) to a held track:
//     its next track's sound starts over 50 ms after the press;
//     the new card is on screen over 50 ms after the press for the middle press of the run, or over 250 ms for any;
//     the worker's late copy of the press (2 s later, as the live worker kept presses on 2027-01-01) changes anything.
// usage: node playback/guard.mjs [minutes] [seed ...]   (from tests/visual; defaults: 3 minutes, seeds 11 and 4)
import http from 'node:http';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, appendFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { chromium } from '@playwright/test';
import { StandIn, TRACKS, ORIGIN } from '../support/standin.mjs';

const MINUTES = Number(process.argv[2] || 3);
const SEEDS = process.argv.slice(3).map(Number).filter(Number.isFinite);
// The window press (#540): its sound within 50 ms every time; the new card on screen within 50 ms for the middle press
// of a run, and within 250 ms for every press, because a GitHub runner now and then draws one frame of the new card
// slowly (121 ms once, with 2-18 ms for the other nine presses of that run's two seeds).
const LIMITS = { heldSkipMs: 500, anySkipMs: 2500, firstAfterNamedMs: 3000, gapMs: 150,
  windowSoundMs: 50, windowShownMedianMs: 50, windowShownMs: 250 };
const WINDOW_PRESSES = 5;   // presses through the exe's key window at the end of each run (#540)

// Twelve synthetic tracks, 30 s to 4 min, as large as real 160 kbit/s Opus (0.6-4.8 MB).
const DURATIONS = [30, 45, 200, 35, 180, 240, 40, 160, 210, 50, 190, 220];
function makeMedia() {
  const dir = mkdtempSync(join(tmpdir(), 'playback-guard-'));
  return DURATIONS.map((seconds, k) => {
    const file = join(dir, `t${k + 1}.webm`);
    execFileSync('ffmpeg', ['-v', 'error', '-f', 'lavfi', '-i', `sine=frequency=${220 + 40 * k}:duration=${seconds}`,
      '-c:a', 'libopus', '-b:a', '160k', '-vbr', 'off', file]);
    return file;
  });
}

async function run(media, seed) {
  const rand = () => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648 };
  const between = (a, b) => a + (b - a) * rand();
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const catalog = Array.from({ length: 600 }, (_, k) => {
    const base = TRACKS[k % 8];
    return { ...base, videoId: 's' + k, queue_id: k + 1, title: base.title + ' ' + k, duration_s: DURATIONS[k % 12],
      audio_url: '/api/audio?v=s' + k, file: media[k % 12], artwork_urls: [] };
  });
  const standin = new StandIn();
  standin.catalog = catalog; standin.readyCount = catalog.length;
  standin.sendAudio = (route) => {
    const url = new URL(route.request().url()), track = catalog.find((t) => t.videoId === url.searchParams.get('v'));
    if (!track) return route.fulfill({ status: 404, body: '' });
    const body = readFileSync(track.file), wanted = /bytes=(\d+)-(\d*)/.exec(route.request().headers().range ?? '');
    const headers = { 'Accept-Ranges': 'bytes', 'Cache-Control': 'no-store' };
    if (!wanted) return route.fulfill({ status: 200, contentType: 'audio/webm', headers, body, slow: true });
    const start = Number(wanted[1]);
    const end = Math.min(wanted[2] ? Number(wanted[2]) : body.length - 1, start + 1024 * 1024 - 1, body.length - 1);
    headers['Content-Range'] = `bytes ${start}-${end}/${body.length}`;
    return route.fulfill({ status: 206, contentType: 'audio/webm', headers, body: body.subarray(start, end + 1), slow: true });
  };
  const realNext = standin.next.bind(standin);
  standin.next = (route) => {   // the worker leaves out what the page says it played (#392)
    const asked = new URL(route.request().url()).searchParams;   // and the spares it holds (#478)
    const recent = new Set([asked.get('recent'), asked.get('held')].join(',').split(',').filter(Boolean));
    const saved = standin.started; standin.started = new Set([...saved, ...recent]);
    try { return realNext(route) } finally { standin.started = saved }
  };
  const answer = standin.answer.bind(standin);
  const delayed = { '/api/next': [8000, 25000], '/api/event': [7000, 13000], '/api/stats': [3000, 5000], '/api/usage': [1000, 3000] };
  const RATE = 1.5 * 1024 * 1024;   // bytes per second of an audio body
  let firstNamed = null;
  const requests = [];   // every request's path and open/close times, to explain a slow skip (#478)
  const server = http.createServer((req, res) => {
    const seen = { path: new URL(req.url, ORIGIN).pathname + (req.url.includes('v=') ? '?' + new URL(req.url, ORIGIN).searchParams.get('v') : ''),
      from: Date.now(), to: null };
    requests.push(seen);
    res.on('close', () => { seen.to = Date.now() });
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', async () => {
      const raw = Buffer.concat(chunks).toString();
      let done = false;
      res.on('close', () => { done = true });
      const route = {
        request: () => ({ url: () => ORIGIN + req.url, method: () => req.method, headers: () => req.headers,
          postDataJSON: () => { try { return JSON.parse(raw) } catch { return null } }, postData: () => raw }),
        async fulfill({ status = 200, contentType, headers = {}, body = '', slow = false }) {
          if (done) return;
          const buf = Buffer.isBuffer(body) ? body : Buffer.from(String(body));
          res.writeHead(status, { ...headers, ...(contentType ? { 'Content-Type': contentType } : {}), 'Content-Length': buf.length, Connection: 'close' });
          if (!slow) { res.end(buf); return }
          await sleep(between(100, 1500));   // the worker finds the file
          for (let at = 0; at < buf.length && !done; at += 65536) {
            const part = buf.subarray(at, at + 65536);
            if (!res.write(part)) await new Promise((r) => res.once('drain', r));
            await sleep(1000 * part.length / RATE);
          }
          res.end();
        },
        abort: () => res.destroy(),
      };
      const path = new URL(req.url, ORIGIN).pathname;
      if (delayed[path]) await sleep(between(...delayed[path]));
      try {
        await answer(route);
        if (path === '/api/next' && firstNamed === null) firstNamed = Date.now();
      } catch { if (!done) res.destroy() }
    });
  });
  server.keepAliveTimeout = 0;
  await new Promise((r) => server.listen(new URL(ORIGIN).port, '127.0.0.1', r));

  const browser = await chromium.launch({ args: ['--autoplay-policy=no-user-gesture-required', '--mute-audio'] });
  const context = await browser.newContext({ serviceWorkers: 'block' });
  // What the exe gives its page (#540): chrome.webview, whose 'message' events carry the skips of its key window.
  await context.addInitScript(() => {
    const target = new EventTarget();
    window.chrome = { ...(window.chrome || {}), webview: {
      addEventListener: (kind, fn) => target.addEventListener(kind, fn),
      removeEventListener: (kind, fn) => target.removeEventListener(kind, fn) } };
    window.__keyWindow = (data) => { const e = new Event('message'); e.data = data; target.dispatchEvent(e) };
  });
  await context.route('**/*', (route) => route.request().url().startsWith(ORIGIN) ? route.continue() : answer(route).catch(() => {}));
  await context.addInitScript(() => {
    const made = [], Real = window.Audio;
    // Each element's last events (#608): what a silence at a track's start waited on.
    const EVENTS = ['play', 'playing', 'pause', 'seeking', 'seeked', 'waiting', 'canplay', 'canplaythrough', 'stalled', 'suspend', 'loadeddata', 'emptied', 'ended'];
    window.Audio = function (...a) {
      const el = new Real(...a); made.push(el); el.__events = [];
      for (const kind of EVENTS) el.addEventListener(kind, () => { el.__events.push(kind + '@' + Math.round(performance.now()) + (el.warming ? 'w' : '')); if (el.__events.length > 12) el.__events.shift() });
      return el;
    };
    window.Audio.prototype = Real.prototype;
    const log = window.__guard = [];
    window.__cmds = [];   // skip commands since the last look, the kept presses the page takes included (#479)
    let last = new Map(), silentState = null, silentEl = null, silentSince = null, firstSound = null, skip = null, stallOn = null, heard = [];
    const idOf = (el) => { try { for (const [id, a] of B.local.files) if (a === el) return id } catch {} return el.__id ?? null };
    const current = () => { try { return B.local.audio } catch { return undefined } };
    // What is still open when the run ends counts too: a silence or stall that never ended, a skip that never sounded.
    // The silence's state with the events of the element it began with, and of the current one where that differs.
    const told = () => {
      const now = current(), state = { ...silentState, events: silentEl?.__events?.slice() };
      if (now && now !== silentEl) state.nowEvents = now.__events?.slice();
      return state;
    };
    window.__guardClose = () => {
      const t = performance.now();
      if (silentSince != null && t - silentSince > 150) log.push({ k: 'silence', t, ms: Math.round(t - silentSince), open: true, state: told() });
      if (stallOn != null && t - stallOn > 150) log.push({ k: 'stall', t, ms: Math.round(t - stallOn), open: true });
      if (skip) log.push({ k: 'skip-open', t, ms: Math.round(t - skip.t), presses: skip.presses, early: skip.early });
    };
    setInterval(() => {
      const t = performance.now(), now = new Map(), sounding = [];
      for (const el of made) {
        const id = idOf(el); if (id) el.__id = id;
        const prev = last.get(el); now.set(el, el.currentTime);
        if (prev != null && !el.paused && el.currentTime > prev + 0.001) sounding.push(el);
      }
      last = now;
      if (sounding.length && firstSound == null) { firstSound = t; log.push({ k: 'first', t }) }
      if (firstSound != null) {
        if (!sounding.length && silentSince == null) {
          silentSince = t; silentEl = current() ?? null;
          // What the silence began with (#478), for a red run: the track left, the current one and the open skip.
          try { silentState = { cur: cur?.videoId, handoff: handoff ? handoff.track?.videoId : null, skip: skip ? Math.round(t - skip.t) : null,
            el: current()?.__id ?? null, time: current()?.currentTime, duration: current()?.duration, ready: current()?.readyState,
            paused: current()?.paused, wait: !!trackWait, seeking: current()?.seeking, warming: !!current()?.warming, held: !!current()?.held,
            at: Math.round(t) } } catch (e) { silentState = { error: String(e) } }
        }
        else if (sounding.length && silentSince != null) {
          const ms = t - silentSince;
          if (ms > 150) log.push({ k: 'silence', t, ms: Math.round(ms), state: told() });
          silentSince = null;
        }
      }
      const a = current();
      {   // a stall: the current track is meant to play and does not advance
        if (a && !a.paused && a.currentTime > 0.2 && !(a.duration - a.currentTime < 0.5) && !sounding.includes(a)) stallOn ??= t;
        else if (stallOn != null) { const ms = t - stallOn; if (ms > 150) log.push({ k: 'stall', t, ms: Math.round(ms), id: a?.__id }); stallOn = null }
      }
      // A skip is measured from its first press: presses during a pending skip join it rather than restart the clock.
      // It has sounded once the page's current element advances and is none of the tracks heard or named at that
      // first press, so the track left, still heard during the hand-off, never counts as the skip's arrival.
      // The commands since the last look, in order (several can come within one look).
      for (const c of window.__cmds.splice(0)) {
        if (c.undo) { skip = null; continue }
        // The page takes a kept press only once the track it waited for has sounded (its 'playing'), within a few ms
        // and so often between two looks: that moment closes the skip before it, on that track, and the kept skip opens.
        if (c.kept && skip) {
          log.push({ k: 'skip', t: c.t, ms: Math.round(c.t - skip.t), id: c.from, held: skip.held.has(c.from), presses: skip.presses, early: skip.early });
          skip = null;
        }
        if (skip) skip.presses += c.n;
        else {
          let held = []; try { held = [...B.local.files].filter(([, el]) => el.held).map(([id]) => id) } catch {}
          skip = { t: c.t, presses: c.n, early: firstSound == null, held: new Set(held),
            from: new Set([c.from, ...heard.map((el) => el.__id)].filter(Boolean)) };
        }
      }
      heard = sounding;
      const next = skip && (a === undefined ? sounding : [a]).find((el) => el && sounding.includes(el) && el.__id && !skip.from.has(el.__id));
      // A skip slower than the limit says what the page waited for (#478): once, 2 s after its press.
      if (skip && !next && !skip.early && !skip.told && t - skip.t > 2000) {
        skip.told = true;
        let state = {};
        try { state = { cur: cur?.videoId, el: a?.__id ?? null, held: !!a?.held, streaming: !!a?.streaming, ready: a?.readyState,
          network: a?.networkState, paused: a?.paused, time: a?.currentTime, handoff: !!handoff, queue: q.length,
          shown: shownQueue().slice(0, 3).map((t) => t.videoId), options: (exploration || []).length, spares: usableSpares(cur).length, fetching: [...B.local.fetching.keys()],
          files: [...B.local.files].map(([id, el]) => id + (el.held ? 'h' : el.streaming ? 's' : '')) } } catch (e) { state = { error: String(e) } }
        log.push({ k: 'slow', t, at: skip.t, state });
      }
      if (next) { log.push({ k: 'skip', t, ms: Math.round(t - skip.t), id: next.__id, held: skip.held.has(next.__id), presses: skip.presses, early: skip.early }); skip = null }
      else if (skip && t - skip.t > 60000) { log.push({ k: 'skip-lost', t, presses: skip.presses, early: skip.early }); skip = null }
    }, 50);
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('crash', () => errors.push('the page crashed'));
  await page.goto(ORIGIN + '/');
  await page.waitForFunction(() => typeof command === 'function' && typeof B === 'object');
  await page.evaluate(() => {
    const real = command;
    // Two presses can reach the page within one 50 ms look: the skip counts from the first, and the second joins it.
    command = function (c) {
      // The worker's late copy of a press the exe's window already handed over (#540) is no press of its own.
      if (c?.cmd === 'altx' && Number.isFinite(c.at) && KEY_TWINS.has(c.cmd + ':' + c.at)) return real.apply(this, arguments);
      if (c?.cmd === 'altx') window.__guard.push({ k: 'press', t: performance.now() });
      // A hold's skimstart skips too (#544): its own skip, or, while a track waits to sound, that track.
      if (c?.cmd === 'altx' || c?.cmd === 'next' || c?.cmd === 'skimstart') window.__cmds.push({ t: performance.now(), from: cur?.videoId, n: 1 });
      window.__inCommand = true;
      try { return real.apply(this, arguments) } finally { window.__inCommand = false }
    };
    // What the page did with each press, from its own worker log line (#479): every press must end in a skip.
    const record = keyRecord;
    // A kept press skips later, outside any command: that skip is timed from when it is taken, as a skip of its own.
    keyRecord = function (c, did) {
      if (!c?.skimStep) window.__guard.push({ k: 'key', did, t: performance.now() });   // a skim's step is no press (#544)
      if (did === 'skip' && !window.__inCommand) window.__cmds.push({ t: performance.now(), from: cur?.videoId, n: 1, kept: true });
      return record.apply(this, arguments);
    };
    // The guard never taps twice within 200 ms, so an undo means a skip was taken for a quick second tap (#445).
    const undo = restoreAltx;
    // A skim's release may take back a step that started after it was pressed (#544): no undo of a press.
    restoreAltx = function () {
      const skimmed = !!altxGesture?.skim;
      window.__guard.push({ k: skimmed ? 'skim-undo' : 'undo', t: performance.now() });
      // The step taken back will never sound: its skip is no longer awaited (the track left plays on, or comes back).
      if (skimmed) window.__cmds.push({ t: performance.now(), undo: true });
      return undo.apply(this, arguments);
    };
    const step = skimStep;
    skimStep = function () { if (skim) window.__guard.push({ k: 'skim-step', t: performance.now() }); return step.apply(this, arguments) };
  });
  await page.evaluate(() => { const b = document.getElementById('startbtn'); if (b && !b.hidden) b.click() });

  const end = Date.now() + MINUTES * 60000, burstAt = Date.now() + 60000;
  let presses = 0, burst = false, hold = null;
  while (Date.now() < end) {
    await sleep(rand() < 0.15 ? between(500, 1500) : between(2000, 25000));
    // Once a run, four presses a second apart, as a listener leafing through: they used every option of the worker's
    // last answer, and the fourth skip waited 15-20 s for its next one (#441). They come 2 s after the press before,
    // so that none of them is a quick second tap.
    if (!burst && Date.now() > burstAt) {
      burst = true; await sleep(2000);
      for (let i = 0; i < 4; i++) { const now = Date.now(); await standin.press('altx', { at: now, got: now }); presses++; await sleep(1000) }
      // Then the skip key held 7 s with the window open: keys.py sends skimstart 600 ms after the press (#545), and
      // the page skims (#544). After the release the track that sounds stays.
      await sleep(3000);
      const held = Date.now() - 600;
      await standin.press('skimstart', { at: held, got: Date.now() });
      await sleep(6400);
      await standin.press('skimstop', { at: Date.now(), got: Date.now() });
      await sleep(300);
      const kept = await page.evaluate(() => cur?.videoId);
      await sleep(3000);
      hold = { kept: (await page.evaluate(() => cur?.videoId)) === kept };
      continue;
    }
    if (rand() >= 0.7) continue;
    const now = Date.now();
    // Sometimes two presses 0.8 s apart reach the page together and in the wrong order, as when the worker was slow
    // (the owner's complaint of 2026-12-31): they are two skips, never a skip and an undo (#445).
    if (rand() < 0.2) { await standin.press('altx', { at: now + 800, got: now + 900 }); await standin.press('altx', { at: now, got: now + 900 }); presses += 2 }
    else { await standin.press('altx', { at: now, got: now }); presses++ }
  }
  // Then a track ends by itself: skip to a short one and let it play out, so the change of track at an end is measured
  // in every run (the silence check), not only when the random presses happen to leave a track alone (#452).
  // 2 s after the last random press, so that the first press here is no quick second tap of it.
  let endWaited = false;
  await sleep(2000);
  for (let i = 0; i < 12 && !endWaited; i++) {
    const left = await page.evaluate(() => { try { return handoff || !started ? null : X.dur() - X.pos() } catch { return null } });
    if (left > 0 && left < 55) { await sleep(left * 1000 + 3000); endWaited = true; break }
    // 5 s apart, so that the worker's answers keep up and the short track's next one is held by its end.
    const now = Date.now(); await standin.press('altx', { at: now, got: now }); presses++; await sleep(5000);
  }
  // Presses through the exe's key window (#540), each to a track whose file the page holds, so that the budget is the
  // page's own: from the press to the new card's first frame, and to the new track's 'playing'. The worker's copy of
  // each press comes 2 s later and must change nothing. Measured inside the page with its own clock.
  const windowPresses = [];
  for (let i = 0; i < WINDOW_PRESSES; i++) {
    await sleep(3000);
    const ready = await page.waitForFunction(() => { try {
      const next = shownQueue()[0];
      return !handoff && started && !altxGesture && next && next !== cur && B.local.files.get(next.videoId)?.held;
    } catch { return false } }, null, { timeout: 30000, polling: 100 }).then(() => true, () => false);
    if (!ready) { windowPresses.push({ held: false }); continue }
    const at = Date.now();
    const press = await page.evaluate((at) => new Promise((resolve) => {
      const from = cur, next = shownQueue()[0], title = document.getElementById('title'), t0 = performance.now();
      const out = { held: true, to: next.videoId, shownMs: null, soundMs: null };
      const done = () => { if (out.shownMs !== null && out.soundMs !== null) { observer.disconnect(); resolve(out) } };
      // On screen: the first frame after the card names the new track.
      const observer = new MutationObserver(() => {
        if (out.shownMs === null && title.textContent === next.title)
          requestAnimationFrame(() => { out.shownMs ??= Math.round(performance.now() - t0); done() });
      });
      observer.observe(title, { childList: true, characterData: true, subtree: true });
      // The sound: the new track's 'playing', or its clock moving where a warmed-up file never paused (#457).
      const el = B.local.files.get(next.videoId), start = el.currentTime;
      const sounded = () => { if (out.soundMs === null && B.local.audio === el && !el.paused) { out.soundMs = Math.round(performance.now() - t0); done() } };
      el.addEventListener('playing', sounded, { once: true });
      const moving = () => { if (out.soundMs !== null) return; if (el.currentTime > start + 0.001) sounded(); else requestAnimationFrame(moving) };
      window.__keyWindow({ cmd: 'altx', at, via: 'window' });
      requestAnimationFrame(moving);
      setTimeout(() => { observer.disconnect(); out.from = from.videoId; resolve(out) }, 3000);
    }), at);
    press.twinChanged = false;
    await sleep(2000);
    const before = await page.evaluate(() => cur?.videoId);
    await standin.press('altx', { at, got: Date.now() });   // the worker's copy, 2 s late
    await sleep(500);
    press.twinChanged = (await page.evaluate(() => cur?.videoId)) !== before;
    windowPresses.push(press);
  }
  await sleep(20000);
  const { log, origin } = await page.evaluate(() => { window.__guardClose(); return { log: window.__guard, origin: performance.timeOrigin } });
  await browser.close(); server.close();

  const of = (k) => log.filter((e) => e.k === k);
  const skips = of('skip'), first = of('first')[0];
  const failures = [];
  const still = (e) => e.open ? ' and had not recovered when the run ended' : '';
  for (const e of of('stall')) failures.push(`a playing track stalled for ${e.ms} ms${still(e)}`);
  for (const e of of('silence')) failures.push(`the music went silent for ${e.ms} ms${still(e)}${e.state ? ' ' + JSON.stringify(e.state) : ''}`);
  for (const e of skips.filter((s) => s.held && s.ms > LIMITS.heldSkipMs)) failures.push(`a skip to a held track took ${e.ms} ms`);
  for (const e of skips.filter((s) => !s.early && s.ms > LIMITS.anySkipMs)) failures.push(`a skip took ${e.ms} ms`);
  // What a slow skip waited for (#478): the page's state 2 s after the press, and the requests open then.
  const slow = of('slow').map((e) => {
    const at = origin + e.at, then = origin + e.t;
    return { ...e.state, open: requests.filter((r) => r.from <= then && (r.to === null || r.to > then))
      .map((r) => `${r.path} ${Math.round((then - r.from) / 100) / 10}s`), audio: requests.filter((r) => r.path.startsWith('/api/audio') && r.from >= at - 500)
      .map((r) => `${r.path} +${Math.round((r.from - at) / 100) / 10}s..${r.to === null ? 'open' : '+' + Math.round((r.to - at) / 100) / 10 + 's'}`) };
  });
  for (const e of of('skip-lost').filter((s) => !s.early)) failures.push('a skip never sounded');
  for (const e of of('skip-open').filter((s) => !s.early && s.ms > LIMITS.anySkipMs))
    failures.push(`a skip had not sounded ${e.ms} ms after its press when the run ended`);
  if (!first) failures.push('nothing ever sounded');
  else if (firstNamed !== null && origin + first.t - firstNamed > LIMITS.firstAfterNamedMs)
    failures.push(`the first track sounded ${Math.round(origin + first.t - firstNamed)} ms after the worker named it`);
  for (const e of of('undo')) failures.push('a skip was undone, although no two presses came within 200 ms');
  // The hold (#544): its steps are skips measured above; here only that it skimmed, and stayed after the release.
  if (!hold) failures.push('the run never held the skip key');
  else {
    if (of('skim-step').length < 2) failures.push(`a 7 s hold of the skip key skimmed ${of('skim-step').length} tracks`);
    if (!hold.kept) failures.push('the track changed after the hold of the skip key was released');
  }
  // A press kept while a skip waits for its track (did 'later') skips once that track sounds, with a 'skip' line of its
  // own; one that comes before any track is named ('empty') has nothing to skip. Any other press was lost (#479).
  const did = (d) => of('key').filter((e) => e.did === d).length;
  const lost = of('press').length - did('empty') - did('skip');
  if (lost > 0) failures.push(`${lost} press${lost > 1 ? 'es' : ''} never skipped (${of('key').map((e) => e.did).join(' ')})`);
  // The run let a track end by itself, and the page recorded that change of track (cause end, #452).
  const ends = standin.timings.filter((r) => r.cause === 'end');
  if (!ends.length) failures.push(`no track ended by itself${endWaited ? '' : ': none of the tracks skipped to was short'}`);
  for (const message of errors) failures.push(`page error: ${message}`);
  const measured = windowPresses.filter((w) => w.held);
  if (measured.length < 3) failures.push(`only ${measured.length} of ${WINDOW_PRESSES} presses through the exe's window found a held next track`);
  for (const w of measured) {
    if (w.shownMs === null || w.shownMs > LIMITS.windowShownMs) failures.push(`a press through the exe's window showed the new track after ${w.shownMs ?? 'over 3000'} ms`);
    if (w.soundMs === null || w.soundMs > LIMITS.windowSoundMs) failures.push(`a press through the exe's window started the new track's sound after ${w.soundMs ?? 'over 3000'} ms`);
    if (w.twinChanged) failures.push("the worker's late copy of a press through the exe's window changed the track");
  }
  const shown = measured.map((w) => w.shownMs ?? Infinity).sort((a, b) => a - b);
  if (shown.length && shown[Math.floor(shown.length / 2)] > LIMITS.windowShownMedianMs)
    failures.push(`presses through the exe's window showed the new track after ${shown[Math.floor(shown.length / 2)]} ms in the middle`);
  // A skip pressed before anything sounded waits for the worker's first answer, which the first-track limit covers.
  const sorted = skips.filter((s) => !s.early).map((s) => s.ms).sort((a, b) => a - b);
  const q = (p) => sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(p * sorted.length))] : null;
  return { presses, skimmed: of('skim-step').length, ends: ends.map((r) => r.silence_ms), skips: sorted.length, held: skips.filter((s) => s.held && !s.early).length,
    beforeFirstSound: skips.filter((s) => s.early).length,
    window: measured.map((w) => `${w.shownMs}/${w.soundMs}`).join(' '),
    skip_ms: { p50: q(0.5), p90: q(0.9), max: sorted.at(-1) ?? null }, failures, ...(slow.length ? { slow } : {}),
    // every skip in order, so a red run can be read: ms, h = to a file held at the press, xN = N presses in a burst
    each: skips.map((s) => `${s.ms}${s.held ? 'h' : ''}${s.presses > 1 ? 'x' + s.presses : ''}${s.early ? 'e' : ''}`).join(' ') };
}

const media = makeMedia();
const results = [];
for (const seed of SEEDS.length ? SEEDS : [11, 4]) {
  const result = { seed, ...(await run(media, seed)) };
  results.push(result);
  console.log(JSON.stringify(result));
}
const failed = results.filter((r) => r.failures.length);
const lines = ['### Playback guard', '', '| seed | skips (to held files) | skip p50 / p90 / max | exe window press: shown / sound ms | result |', '|---|---|---|---|---|',
  ...results.map((r) => `| ${r.seed} | ${r.skips} (${r.held}) | ${r.skip_ms.p50} / ${r.skip_ms.p90} / ${r.skip_ms.max} ms | ${r.window} | ${r.failures.length ? r.failures.join('; ') : 'ok'} |`)];
if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, lines.join('\n') + '\n');
console.log(failed.length ? `Playback guard FAILED: ${failed.flatMap((r) => r.failures).join('; ')}` : 'Playback guard passed');
process.exit(failed.length ? 1 : 0);
