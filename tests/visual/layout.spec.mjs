// How well the window uses its room at many sizes (issue #378, support/layout.mjs). Every state below is opened in a
// sweep of window sizes, each on a screen of its own, so the timeline and the playlist are both judged: the largest
// empty area, texts over texts, texts cut off, the page wider than the window, black bars of a video. A pull request
// repeats the fixed sizes; a scheduled run adds LAYOUT_SIZES new ones drawn from LAYOUT_SEED.
//   npx playwright test layout                                     # the fixed sizes
//   LAYOUT_SEED=7 LAYOUT_SIZES=4 npx playwright test layout        # and four new ones
//   npx playwright test layout -g "1100×620 on 1920×1080"          # one size
import { writeFileSync } from 'node:fs';
import { test, expect, TRACKS } from './support/player.mjs';
import { MEDIA } from './support/standin.mjs';
import { dice } from './support/walk.mjs';
import { LIMITS, readLayout, judgeLayout, score } from './support/layout.mjs';

// Window sizes, each with the screen it stands on. A window as tall as its screen and narrower than it is docked at
// the screen's edge and shows the playlist (ui/queue-view.js listLayout); the rest show the timeline.
const FIXED = [
  { width: 1400, height: 900, screen: [1920, 1080] },     // the visual tests' wide window
  { width: 1100, height: 620, screen: [1920, 1080] },     // the small one
  { width: 1920, height: 1040, screen: [1920, 1080] },    // maximised above the taskbar
  { width: 1280, height: 720, screen: [1920, 1080] },
  { width: 800, height: 560, screen: [1920, 1080] },      // a small window in a corner
  { width: 2560, height: 1400, screen: [2560, 1440] },    // maximised on a large screen
  { width: 400, height: 1040, screen: [1920, 1080] },     // docked: the visual tests' docked window
  { width: 560, height: 1040, screen: [1920, 1080] },     // docked, wider
  { width: 340, height: 728, screen: [1366, 768] },       // docked on a laptop
  // Dense screens (#407): a 4K screen at 200 % and a laptop at 150 % show every picture with more pixels.
  { width: 1920, height: 1040, screen: [1920, 1080], scale: 2 },
  { width: 400, height: 1040, screen: [1920, 1080], scale: 2 },
  { width: 1280, height: 720, screen: [1280, 800], scale: 1.5 },
];

// New sizes for a scheduled run: a free window, a docked one or a maximised one on one of the usual screens.
export function drawSizes(seed, count) {
  const roll = dice(seed), pick = (list) => list[Math.floor(roll() * list.length)];
  const between = (lo, hi) => Math.round(lo + roll() * (hi - lo));
  return Array.from({ length: count }, () => {
    const [sw, sh] = pick([[1920, 1080], [2560, 1440], [1366, 768], [1536, 864], [1440, 900]]);
    const kind = pick(['window', 'window', 'docked', 'full']);
    if (kind === 'docked') return { width: between(300, Math.round(sw * 0.4)), height: sh - 40, screen: [sw, sh] };
    if (kind === 'full') return { width: sw, height: sh - 40, screen: [sw, sh] };
    const height = between(480, sh - 80);
    return { width: between(Math.max(height + 1, 640), sw - 60), height, screen: [sw, sh] };   // wider than tall: a timeline
  }).map((size) => ({ ...size, scale: pick([1, 1, 1.25, 1.5, 2]) }));   // the screen's density, drawn after the size
}

const seed = Number(process.env.LAYOUT_SEED) || 0;
const keyOf = (size) => `${size.width}×${size.height}@${size.screen.join('×')}@${size.scale ?? 1}`;
const count = Number(process.env.LAYOUT_SIZES) || 4;
const SIZES = [...FIXED, ...(seed ? drawSizes(seed, count).map((size) => ({ ...size, drawn: `LAYOUT_SEED=${seed} LAYOUT_SIZES=${count}` })) : [])]
  .filter((size, i, all) => all.findIndex((other) => keyOf(other) === keyOf(size)) === i);   // a size drawn twice is judged once

// Claims that do not hold today, each with its issue. `when` tells the weak spot from the measured facts and the
// state, wherever it shows, so a drawn size that meets it files no second issue. `fixed` names the fixed sizes and
// states where it shows today: there the test fails once the claim holds, so the mark leaves with the fix.
const WAITING = 'waiting for the first track';
const KNOWN = [
  // A media screen shows YouTube's 480×360 still until its video plays, and for good when it cannot play.
  { claim: 'no picture is shown larger than its detail', issue: 416,
    when: ({ blurred }, state) => state === 'the music video cannot play' && blurred.every((b) => b.picture === '#track-screens' && b.natural === '480×360'),
    fixed: (where, state) => state === 'the music video cannot play' && ['1280×720 on 1280×800 at 1.5×', '1400×900 on 1920×1080',
      '1920×1040 on 1920×1080', '1920×1040 on 1920×1080 at 2×', '2560×1400 on 2560×1440', '400×1040 on 1920×1080 at 2×'].includes(where) },
  // A very tall docked window: the panel or the media under the cards run out of content and leave the bottom empty.
  // At a fixed size only on the 2× screen, where the cover is kept at its own detail and so is half as tall (#407).
  { claim: 'the window has no large empty area', issue: 413,
    when: ({ layout, empty, size }, state) => layout === 'list' && state !== WAITING && size.height >= 1000 && empty.box.top >= size.height * 0.6,
    fixed: (where, state) => where === '400×1040 on 1920×1080 at 2×' && ['a track plays', 'the listener pauses', 'a track with a long title plays'].includes(state) },
  // The block above a lower current card: it starts at the chart's top, ends inside the chart, and is not most of it.
  { claim: 'the window has no large empty area', issue: 403,
    when: ({ layout, empty, regions }, state) => layout === 'timeline' && state !== WAITING && !!regions.chart && empty.share < 0.2 &&
      empty.box.top <= regions.chart.top + LIMITS.margin && empty.box.bottom <= regions.chart.bottom,
    fixed: (where, state) => where === '2560×1400 on 2560×1440' && /long title/.test(state) },
  { claim: 'the window has no large empty area', issue: 385, when: (facts, state) => state === WAITING,
    fixed: (where, state) => state === WAITING },
];

// The states: how to bring the page there. Each one plays early in a track, before the current card starts to slide out.
const STATES = {
  'a track plays': async ({ player, page }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(42));
  },
  'the music video is large': async ({ player, standin, page }) => {
    standin.findMedia('amber', MEDIA);
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(42));
    await expect.poll(() => standin.asked.get('/api/track-media') ?? 0, { message: 'the page asked for the media' }).toBeGreaterThan(0);
    if (await page.locator('.track-screen').count()) {   // the docked playlist shows no screens
      await expect(page.locator('.track-screen[data-screen="clip"]')).toHaveAttribute('data-focus', 'true');
      // The large video plays once its screen is big enough for a player (ui/track-screens.js placeFrame).
      const clip = page.locator('.track-screen[data-screen="clip"]'), box = await clip.boundingBox();
      if (box.width >= 120 && box.height >= 50) await expect(clip, 'the music video plays').toHaveAttribute('data-playing', /.*/);
    }
    await page.waitForTimeout(800);   // the screens glide into place in 0.6 s
  },
  // #407: a video that may not be embedded keeps its still in its screen, large and unblurred.
  'the music video cannot play': async ({ player, standin, page }) => {
    standin.findMedia('amber', { ...MEDIA, clip: { ...MEDIA.clip, fails: true }, live: { ...MEDIA.live, fails: true } });
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(42));
    await expect.poll(() => standin.asked.get('/api/track-media') ?? 0, { message: 'the page asked for the media' }).toBeGreaterThan(0);
    const clip = page.locator('.track-screen[data-screen="clip"]');
    if (await clip.count()) await expect(clip).toHaveAttribute('data-focus', 'true');
    await page.waitForTimeout(500);   // the frame answers its error and is dropped
  },
  'the listener pauses': async ({ player, standin, page }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(42));
    await standin.press('pausetoggle');
    await player.untilSilent();
  },
  'a track with a long title plays': async ({ player, standin, page }) => {
    const long = TRACKS.find((track) => track.videoId === 'jasper');
    standin.catalog = [long, ...TRACKS.filter((track) => track !== long)];
    await player.open();
    await player.untilHeard('jasper');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(30));
  },
  'waiting for the first track': async ({ player, standin }) => {
    standin.holdNext();
    await player.open();
    await player.untilShown('status', /waiting/i);
  },
};

for (const size of SIZES) {
  const where = `${size.width}×${size.height} on ${size.screen.join('×')}` + ((size.scale ?? 1) !== 1 ? ` at ${size.scale}×` : '');
  const name = where + (size.drawn ? ` (drawn: ${size.drawn})` : '');
  test.describe(name, () => {
    test.use({ viewport: { width: size.width, height: size.height }, deviceScaleFactor: size.scale ?? 1,
      contextOptions: { screen: { width: size.screen[0], height: size.screen[1] } } });
    for (const [state, reach] of Object.entries(STATES)) {
      test(state, async ({ player, standin, page }, info) => {
        await reach({ player, standin, page });
        await player.settle();
        await page.waitForTimeout(300);
        const facts = await page.evaluate(readLayout, LIMITS);
        const verdicts = judgeLayout(facts);
        info.annotations.push({ type: 'layout', description: score(facts) });
        const measured = info.outputPath('layout.json');
        writeFileSync(measured, JSON.stringify({ facts, verdicts }, null, 2));
        await info.attach('layout.json', { path: measured, contentType: 'application/json' });
        const wrong = [];
        for (const verdict of verdicts) {
          const marks = KNOWN.filter((k) => k.claim === verdict.claim);
          const expected = size.drawn ? null : marks.find((k) => k.fixed(where, state));
          if (verdict.ok && expected) wrong.push(`${verdict.claim}: holds now, so issue #${expected.issue} looks fixed. Remove its mark from layout.spec.mjs.`);
          if (!verdict.ok && !marks.some((k) => k.when(facts, state))) wrong.push(`${verdict.claim}: ${verdict.why}`);
        }
        if (wrong.length) {
          const picture = info.outputPath('layout.png');
          await page.screenshot({ path: picture });
          await info.attach('layout.png', { path: picture, contentType: 'image/png' });
        }
        expect(wrong, `the layout of "${state}" in a window of ${where} (${facts.layout}) uses its room well (${score(facts)})`).toEqual([]);
      });
    }
  });
}

// #382: the current track's cover and media screens stand under the cards in the docked playlist and go back into its
// card on the timeline, in their place, with the track's colour, and stay put while the layout stays.
test.describe('the current track\'s media follows the layout', () => {
  test.use({ viewport: { width: 400, height: 1040 }, contextOptions: { screen: { width: 1920, height: 1080 } } });
  test('docked, timeline, docked again', async ({ player, standin, page }) => {
    standin.findMedia('amber', MEDIA);
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    const where = () => page.evaluate(() => ({
      layout: document.getElementById('player-shell').dataset.layout ?? 'timeline',
      cover: document.getElementById('track-current-artwork').parentElement.id || document.getElementById('track-current-artwork').parentElement.className,
      screens: document.getElementById('track-screens').parentElement.id || document.getElementById('track-screens').parentElement.className,
      order: [...document.querySelector('#track-current .track-info').children].map((el) => el.id || el.className),
    }));
    const docked = { layout: 'list', cover: 'list-stage', screens: 'list-stage' };
    await expect.poll(where).toMatchObject(docked);
    await expect(page.locator('#list-stage .track-screen')).toHaveCount(4);
    const accent = await page.evaluate(() => [getComputedStyle(document.getElementById('list-stage')).getPropertyValue('--track-accent'),
      getComputedStyle(document.getElementById('track-current')).getPropertyValue('--track-accent')]);
    expect(accent[0], 'the screens under the cards have the track\'s colour').not.toBe('');
    expect(accent[0]).toBe(accent[1]);
    // Nothing moves while the layout stays: a moved video would load again.
    await page.evaluate(() => { for (const frame of document.querySelectorAll('#list-stage iframe')) frame.dataset.kept = 'yes' });
    await page.waitForTimeout(1500);
    await expect(page.locator('#list-stage iframe[data-kept="yes"]').first()).toBeAttached();
    // Playwright's setViewportSize makes the screen as large as the window: keep the screen the page reads.
    await page.evaluate(() => {
      for (const [key, value] of Object.entries({ width: 1920, height: 1080, availWidth: 1920, availHeight: 1080 })) Object.defineProperty(screen, key, { configurable: true, get: () => value });
    });
    await page.setViewportSize({ width: 1400, height: 900 });
    await expect.poll(where).toMatchObject({ layout: 'timeline', cover: 'track-info', screens: 'track-info',
      order: ['track-identity', 'track-current-artwork', 'track-screens', 'track-secondary'] });
    await expect(page.locator('#track-current .track-screen')).toHaveCount(4);
    await page.setViewportSize({ width: 400, height: 1040 });
    await expect.poll(where).toMatchObject(docked);
  });
});
