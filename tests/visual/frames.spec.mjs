// Smooth frames (#491). The owner, 2027-01-01: the window's motion must be smooth, not jerky. While a track plays with
// its music video, its live video, its lyrics and its notes, and the screens glide to new places, the window keeps
// drawing 60 frames a second, also on a busy machine (the CPU is slowed 4×). The run counts, inside the page, every
// frame that came later than its turn, and lists the scripts of the long frames (Long Animation Frames) when it fails.
// It runs alone on its machine (the Frames job of visual.yml): other tests beside it would take its frames.
//   FRAMES=1 npx playwright test --project=frames            (from tests/visual)
import { writeFileSync } from 'node:fs';
import { test, expect } from './support/player.mjs';
import { MEDIA } from './support/standin.mjs';

const SLOWER = 4;          // CPU slowdown: the owner's machine also downloads and fingerprints the archive meanwhile
const SECONDS = 16;        // from 0:08 to 0:24 of the track: the large screen changes at 0:12 and at 0:24, so a glide is in it
// The share of frames that may come late, and how many may take over 100 ms (one pause of a shared CI machine is no finding).
// A GitHub runner draws slower than a desk: there the wide window had 28% of its frames late before #491 and 8% after it
// (locally 20% and under 1%), so the limit stands between the two.
const LIMITS = { dropped: 0.15, longMs: 100, long: 2 };

// Runs in the page before its scripts: the time of every frame, and the long frames with the scripts that made them.
function installFrameClock() {
  window.__frames = { on: false, gaps: [], long: [] };
  let last = 0;
  const tick = (t) => { if (window.__frames.on && last) window.__frames.gaps.push(t - last); last = t; requestAnimationFrame(tick) };
  requestAnimationFrame(tick);
  try {
    new PerformanceObserver((list) => {
      if (!window.__frames.on) return;
      for (const e of list.getEntries()) window.__frames.long.push({ ms: Math.round(e.duration), blocking: Math.round(e.blockingDuration),
        scripts: e.scripts.map((s) => `${s.invoker || '?'} ${s.sourceFunctionName || ''} (${(s.sourceURL || '').split('/').pop()}) ${Math.round(s.duration)} ms`) });
    }).observe({ type: 'long-animation-frame' });
  } catch { /* an older browser: frames are still counted */ }
}

// Runs in the page: every element whose look the compositor makes again on each frame it draws.
function redrawnEachFrame() {
  const found = [];
  for (const el of document.querySelectorAll('*')) {
    const style = getComputedStyle(el);
    for (const name of ['filter', 'backdrop-filter']) {
      if (style.getPropertyValue(name) !== 'none' && el.checkVisibility({ checkVisibilityCSS: true })) {
        found.push(`${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''}${el.className && typeof el.className === 'string' ? '.' + el.className.trim().replace(/\s+/g, '.') : ''}: ${name} ${style.getPropertyValue(name)}`);
      }
    }
  }
  return found;
}

const WINDOWS = { wide: { width: 1400, height: 900 }, docked: { width: 400, height: 1040 } };
for (const [name, viewport] of Object.entries(WINDOWS)) {
  test.describe(name, () => {
    test.use({ viewport });
    test('a track with its videos and screens plays at a steady 60 frames a second', async ({ player, standin, page, context }, info) => {
      test.setTimeout(90_000);
      standin.findMedia('amber', MEDIA);
      await page.addInitScript(installFrameClock);
      await player.open();
      await player.untilHeard('amber');
      await player.untilDrawn();
      await page.evaluate(() => window.__ear.jump(8));
      await expect(page.locator('.track-screen[data-screen="clip"]'), 'the music video plays').toHaveAttribute('data-playing', /.*/, { timeout: 15_000 });
      await expect(page.locator('#track-ambient'), 'the cover is behind the card').toHaveAttribute('data-cover', 'shown');
      expect.soft(await page.evaluate(redrawnEachFrame), 'nothing in the window carries a CSS filter, which is drawn again on every frame').toEqual([]);

      const cdp = await context.newCDPSession(page);
      await cdp.send('Emulation.setCPUThrottlingRate', { rate: SLOWER });
      await page.evaluate(() => { window.__frames.on = true });
      await page.waitForTimeout(SECONDS * 1000);
      const { gaps, long } = await page.evaluate(() => { window.__frames.on = false; return window.__frames });
      await cdp.send('Emulation.setCPUThrottlingRate', { rate: 1 });

      const turn = 1000 / 60, expected = gaps.reduce((sum, gap) => sum + gap, 0) / turn;
      const late = gaps.reduce((sum, gap) => sum + Math.max(0, Math.round(gap / turn) - 1), 0);
      const longest = Math.max(0, ...gaps), over = gaps.filter((gap) => gap > LIMITS.longMs);
      const measured = { frames: gaps.length, expected: Math.round(expected), late, share: +(late / expected).toFixed(4), longestMs: +longest.toFixed(1), long };
      const file = info.outputPath('frames.json');
      writeFileSync(file, JSON.stringify(measured, null, 2));
      await info.attach('frames.json', { path: file, contentType: 'application/json' });
      info.annotations.push({ type: 'frames', description: `${late} of ${Math.round(expected)} frames late, longest ${longest.toFixed(0)} ms` });
      const culprits = long.slice(0, 8).map((frame) => `${frame.ms} ms: ${frame.scripts.join('; ') || 'drawing, no script'}`).join(' | ');
      expect(late / expected, `frames that came late (${late} of ${Math.round(expected)}); long frames: ${culprits || 'none'}`).toBeLessThanOrEqual(LIMITS.dropped);
      expect(over.length, `frames over ${LIMITS.longMs} ms (${over.map((gap) => gap.toFixed(0)).join(', ') || 'none'}); long frames: ${culprits || 'none'}`).toBeLessThanOrEqual(LIMITS.long);
    });
  });
}
