// The test's view of the player: one page of the real player.html served by the stand-in worker. It can read
// what the window shows (only what a listener could see), measure what is heard, press the hotkeys the worker
// would pass on, and take the picture of a state.
import { test as base, expect } from '@playwright/test';
import { ORIGIN, StandIn, TRACKS } from './standin.mjs';
import { installEar, listen } from './sound.mjs';
import { judge } from './truth.mjs';
import { measureDrawn } from './sharp.mjs';

const VOLUME_STORE = 'adhd-player.volume-flow';

// Runs in the page: everything a listener can read in the window, and whether each text can really be read.
function readWindow() {
  const INK = 2;   // px an inline text draws below its box: ui/queue-view.js INK_PX
  const node = (id) => document.getElementById(id);
  const seen = (el) => {
    if (!el || !el.textContent.trim()) return 'no';
    if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return 'no';
    const box = el.getBoundingClientRect();
    if (box.width < 1 || box.height < 1) return 'no';
    if (box.right <= 0 || box.bottom <= 0 || box.left >= innerWidth || box.top >= innerHeight) return 'no';
    const own = getComputedStyle(el);
    if (own.display !== 'inline' && own.overflow !== 'visible' && (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1)) return 'cut';
    // An inline text draws the tails of g, j, p, q, y and the marks under letters below its box: an edge that cuts them
    // cuts the text. A block's box holds its lines whole.
    let bottom = box.bottom + (own.display === 'inline' ? INK : 0);
    for (let up = el.parentElement; up; up = up.parentElement) {
      const style = getComputedStyle(up);
      if (style.overflowX === 'visible' && style.overflowY === 'visible') continue;
      const frame = up.getBoundingClientRect();
      // A line clamp (the playlist's title and artist, #112) ends its last line with an ellipsis: text that starts
      // inside it is shown shortened, which reads, and ends where the clamp ends; text wholly past it is not shown.
      // Chromium draws the clamp only on a vertical -webkit-box, whose display it reports as flow-root.
      const clamped = style.getPropertyValue('-webkit-line-clamp') !== 'none' &&
        style.getPropertyValue('-webkit-box-orient') === 'vertical' && /^(flow-root|-webkit-box|-webkit-inline-box)$/.test(style.display);
      if (clamped) {
        if (box.top >= frame.bottom - 1) return 'no';
        bottom = Math.min(bottom, frame.bottom);
      }
      if (box.left < frame.left - 1 || box.right > frame.right + 1 || box.top < frame.top - 1 || bottom > frame.bottom + 1) return 'cut';
    }
    return 'yes';
  };
  const said = (id) => ({ text: node(id)?.textContent.trim() ?? '', seen: seen(node(id)) });
  // A text squeezed narrower than its longest word breaks inside words and reads as letters in a column (#268).
  const squeezed = (el) => {
    const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), range = document.createRange();
    for (let text; (text = walk.nextNode());) for (const word of text.data.matchAll(/\S+/g)) {
      range.setStart(text, word.index); range.setEnd(text, word.index + word[0].length);
      if (range.getClientRects().length > 1) return true;
    }
    return false;
  };
  const status = said('status');
  if (status.seen === 'yes' && squeezed(node('status'))) status.seen = 'cut';
  const clock = (text) => { const m = /^(\d+):(\d\d)$/.exec(text.trim()); return m ? Number(m[1]) * 60 + Number(m[2]) : null };
  const share = (part, whole) => { const w = whole?.getBoundingClientRect().width; return w ? 100 * part.getBoundingClientRect().width / w : 0 };
  const shell = node('player-shell'), meter = node('volume-meter'), bar = node('playback-bar'), start = node('startbtn');
  return {
    title: said('title'), artist: said('artist'), status, notice: said('notice'), buffer: said('buffer'),
    elapsed: clock(node('elapsed').textContent), duration: clock(node('duration').textContent),
    progress: Number(bar.getAttribute('aria-valuenow')), fill: share(node('progress-fill'), bar),
    playing: shell.dataset.playing ?? null,
    layout: shell.dataset.layout ?? 'timeline',
    // The current track's card on the timeline (#268): whether it shows at all, whether it has turned into the
    // vertical sliver of its last seconds, which has no room for a line of text, and its size.
    card: (() => { const c = node('track-current'); if (!c) return null; const box = c.getBoundingClientRect();
      return { shown: !c.hidden && box.width >= 1 && box.height >= 1, sliver: c.dataset.orient === 'vertical', width: Math.round(box.width), height: Math.round(box.height) } })(),
    tab: document.title,
    start: { text: start.textContent.trim(), seen: start.hidden ? 'no' : seen(start) },
    volume: meter.hidden ? null : {
      heard: Number(meter.getAttribute('aria-valuenow')),
      windows: share(node('volume-windows'), node('volume-track')),
      gain: share(node('volume-heard'), node('volume-ours')),
      mine: node('volume-mine').hidden ? null : parseFloat(node('volume-mine').style.left),
      // How the scale sits in the window (#329): its height, how far its bottom is from the window's bottom edge, and
      // where the centre of the 50% mark is on its axis, in % of the axis.
      height: meter.getBoundingClientRect().height,
      edge: innerHeight - meter.getBoundingClientRect().bottom,
      home: (() => {
        const axis = node('volume-track').getBoundingClientRect(), mark = node('volume-home')?.getBoundingClientRect();
        return mark && axis.width ? 100 * (mark.left + mark.width / 2 - axis.left) / axis.width : null;
      })() },
    queue: [...document.querySelectorAll('#track-list .track-row:not(#track-current) .track-title')].map((el) => el.textContent.trim()),
    // The playlist card of the current track: its height, and where its title's row and its clock's row end,
    // measured from its top edge (issue #112: a row goes whole when the card is lower than its end). A name the clamp
    // shortens is one row: its title ends where the clamp does. Otherwise the title's text ends INK px lower than its
    // box (the tails of g, j, p, q, y and the marks under letters), at most at the clamp's edge.
    room: shell.dataset.layout !== 'list' || !node('track-current') ? null : (() => {
      const card = node('track-current'), top = card.getBoundingClientRect().top, line = node('track-line');
      const end = (el) => (el ? el.getBoundingClientRect().bottom - top : Infinity);
      const shortened = !!line && [...line.children].some((part) => part.textContent.trim() && end(part) > end(line) + 0.5);
      return { height: card.hidden ? 0 : card.getBoundingClientRect().height,
        title: shortened ? end(line) : Math.min(end(node('title')) + INK, end(line)), clock: end(card.querySelector('.position')) };
    })(),
    // Every text of the playlist's cards that shows only in part (issue #112): a row there goes whole or stays. A
    // clamped line that has lost its title or its artist must not keep its ellipsis: alone, it is a cut text too.
    cut: shell.dataset.layout !== 'list' ? [] : [...document.querySelectorAll('#track-list .track-row:not([hidden]) ' +
      ':is(.track-title, .track-artist, .position, .track-reasons, .track-components)')]
      .filter((el) => seen(el) === 'cut').map((el) => el.textContent.trim()).concat(
        [...document.querySelectorAll('#track-list .track-row:not([hidden]) .track-line')]
          .filter((line) => {
            const parts = [...line.children].filter((part) => part.textContent.trim());
            const shown = parts.filter((part) => part.checkVisibility({ checkVisibilityCSS: true }));
            if (!line.checkVisibility({ checkVisibilityCSS: true }) || line.scrollHeight <= line.clientHeight + 1 || shown.length === parts.length) return false;
            // The ellipsis stands for the text past the clamp: it is a shown part's only while that part runs past it.
            const edge = line.getBoundingClientRect().bottom;
            return !shown.some((part) => part.getBoundingClientRect().bottom > edge + 0.5);
          })
          .map((line) => '… (the ellipsis of "' + [...line.children].map((part) => part.textContent.trim()).filter(Boolean).join(' · ') + '")')),
    overflow: { x: document.documentElement.scrollWidth - innerWidth, y: document.documentElement.scrollHeight - innerHeight },
  };
}

export class Player {
  constructor(page, worker, info) {
    this.page = page; this.worker = worker; this.info = info;
    this.errors = [];
    this.allowed = [];
    page.on('pageerror', (error) => this.errors.push(String(error)));
    page.on('console', (message) => { if (message.type() === 'error') this.errors.push(message.text()) });
  }

  // Open the player. `stored` is what an earlier run left in the browser (the player's own gain survives a restart).
  async open({ stored } = {}) {
    await this.page.addInitScript(installEar);
    if (stored) await this.page.addInitScript(([key, value]) => localStorage.setItem(key, value), [VOLUME_STORE, JSON.stringify(stored)]);
    await this.page.goto(ORIGIN + '/', { waitUntil: 'domcontentloaded' });
  }

  expectError(pattern) { this.allowed.push(pattern) }

  async sound() { return listen(this.page, TRACKS) }
  async shows() { return this.page.evaluate(readWindow) }

  // Tracks the listener has left (skipped or heard to the end) and that have not started again.
  left() {
    const over = new Set();
    for (const event of this.worker.events) {
      if (event.kind === 'start') over.delete(event.videoId);
      else if (['early', 'alt_x', 'end'].includes(event.kind)) over.add(event.videoId);
    }
    return TRACKS.filter((t) => over.has(t.videoId)).map((t) => t.title);
  }

  async facts() {
    await this.settle();
    const sound = await this.sound(), shows = await this.shows();
    const windows = this.worker.windows?.level ?? null;
    const drawn = await measureDrawn(this.page, this.worker);
    return { sound, shows, drawn, windows, left: this.left(), track: TRACKS.find((t) => t.videoId === sound.track) ?? null };
  }

  // Wait until the window has drawn what it knows: fonts in, two frames painted.
  async settle() {
    await this.page.evaluate(async () => {
      await document.fonts.ready;
      await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
    });
  }

  // The parts that fill in by themselves (the status rows, the algorithm panel, the volume scale) are drawn.
  async untilDrawn() {
    await expect(this.page.locator('#jev-spend'), 'the status rows are drawn').toBeVisible();
    await expect(this.page.locator('#algo-recent table'), 'the algorithm panel has its numbers').toBeAttached();
    if (this.worker.windows) await expect(this.page.locator('#volume-meter'), 'the volume scale is drawn').toBeVisible();
  }
  // Silence that has lasted: a moment without sound between two tracks is not yet a state.
  async untilSilentFor(seconds = 2) {
    await this.untilSilent();
    const until = Date.now() + seconds * 1000;
    while (Date.now() < until) {
      expect((await this.sound()).audible, 'the silence lasts').toBe(false);
      await this.page.waitForTimeout(200);
    }
  }
  async untilHeard(videoId) {
    await expect.poll(async () => (await this.sound()).track, { message: 'the track ' + videoId + ' is heard', timeout: 10_000 }).toBe(videoId);
  }
  async untilSilent() {
    await expect.poll(async () => (await this.sound()).audible, { message: 'nothing is heard', timeout: 10_000 }).toBe(false);
  }
  async untilShown(id, text) {
    await expect(this.page.locator('#' + id), 'the window shows it').toHaveText(text, { timeout: 10_000 });
  }

  // Hold the sounding track at one position, so that two pictures of the same state are the same picture. The
  // track stays unpaused: only its clock stops.
  async holdAt(seconds) {
    expect(await this.page.evaluate((position) => window.__ear.hold(position), seconds), 'a track plays and can be held').toBe(true);
  }

  // The facts, the verdict on every claim, and the picture of the state.
  async check(name, { known = {}, hold = null } = {}) {
    const facts = await this.facts();
    const verdicts = judge(facts);
    await this.info.attach(name + '-facts.json', { body: JSON.stringify({ facts, verdicts }, null, 2), contentType: 'application/json' });
    if (hold != null) await this.holdAt(hold);
    await this.settle();
    await expect.soft(this.page, 'the picture of the state "' + name + '"').toHaveScreenshot(name + '.png');
    const wrong = [];
    for (const verdict of verdicts) {
      const issue = known[verdict.claim];
      if (issue && verdict.ok) wrong.push(`${verdict.claim}: holds now, so issue #${issue} looks fixed. Remove its mark from this state.`);
      if (!issue && !verdict.ok) wrong.push(`${verdict.claim}: ${verdict.why}`);
    }
    for (const claim of Object.keys(known)) {
      if (!verdicts.some((v) => v.claim === claim)) wrong.push(`${claim}: marked as a known issue, but there is no such claim`);
    }
    const brief = (said) => said.text ? `"${said.text}"${said.seen === 'yes' ? '' : ' (' + (said.seen === 'cut' ? 'cut off' : 'not visible') + ')'}` : 'nothing';
    const summary = `heard: ${facts.sound.audible ? `"${facts.sound.title ?? facts.sound.hz + ' Hz'}" at ${facts.sound.position.toFixed(1)} s, volume ${facts.sound.volume.toFixed(3)}` : 'nothing'}` +
      ` | shown: title ${brief(facts.shows.title)}, status ${brief(facts.shows.status)}, notice ${brief(facts.shows.notice)}, queue line ${brief(facts.shows.buffer)},` +
      ` marked playing: ${facts.shows.playing}, button: ${facts.shows.start.seen === 'yes' ? facts.shows.start.text : 'none'}`;
    expect(wrong, `the window "${name}" tells the truth about the sound (${summary})`).toEqual([]);
    return facts;
  }

  async finish() {
    const unexpected = this.errors.filter((text) => !this.allowed.some((pattern) => pattern.test(text)));
    expect(unexpected, 'the page reported no errors').toEqual([]);
    expect(this.worker.unknown, 'the page asked only for what the worker serves').toEqual([]);
  }
}

export const test = base.extend({
  standin: async ({ context }, use) => {
    const standin = new StandIn();
    await standin.attach(context);
    await use(standin);
    await standin.close();
  },
  player: async ({ page, standin }, use, info) => {
    const player = new Player(page, standin, info);
    await use(player);
    standin.closed = true;
    await player.finish();
  },
});
export { expect, TRACKS };
