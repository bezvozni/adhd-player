// The page and the worker's volume owner (#285, ADR-0009): the page plays the gain the owner publishes, says that
// it plays it, and draws the scale from the owner's state; against a worker from before the owner it plays its
// stored gain on its own. These take no pictures (the states keep theirs) and run in one window: the sound and the
// requests do not depend on the window's shape.
import { test, expect } from './support/player.mjs';

const until = (what, check, timeout = 10_000) => expect.poll(check, { message: what, timeout }).toBe(true);

test.beforeEach(({}, info) => { test.skip(info.project.name !== 'wide', 'one window shape is enough for the sound') });

test.describe('the volume owner', () => {
  test('an older worker: the page plays its stored gain and draws the scale from /api/volume', async ({ player, standin }) => {
    player.expectError(/Failed to load resource/);   // the older worker answers the owner's routes with 404
    standin.oldWorker();
    await player.open({ stored: { gainDb: -12, ceilingDb: -20 } });
    await player.untilHeard('amber');
    expect((await player.sound()).volume, 'the stored gain is heard').toBeCloseTo(10 ** (-12 / 20), 3);
    await until('the scale is drawn', async () => (await player.shows()).volume !== null);
    const scale = (await player.shows()).volume;
    expect(scale.windows, 'the scale shows the system volume that GET /api/volume gave').toBeCloseTo(50, 0);
    expect(scale.gain, 'and the gain heard').toBeCloseTo(100 * 10 ** (-12 / 20), 0);
    expect(standin.owner.reports, 'no report reached an owner').toEqual([]);
    expect(standin.asked.get('/api/volume-wait') ?? 0, 'the page does not wait on the system volume itself').toBe(0);
  });

  test('the gain the worker publishes is the gain heard, and the page says it plays it', async ({ player, standin }) => {
    await player.open();
    await player.untilHeard('amber');
    await until('the worker leads the page', () => standin.owner.lead);
    standin.setGain(-9);
    await expect.poll(async () => (await player.sound()).volume, { message: 'the new gain is heard', timeout: 1000 })
      .toBeCloseTo(10 ** (-9 / 20), 3);
    await until('the page reports that it plays it', () => standin.owner.reports.some((r) => r.appliedGainDb === -9));
    const facts = await player.facts();
    expect(facts.sound.level, 'what is measured is that much quieter').toBeGreaterThan(0);
    expect(facts.shows.volume.gain, 'and the scale shows it').toBeCloseTo(100 * 10 ** (-9 / 20), 0);
  });

  test('a page the worker does not lead keeps its gain', async ({ player, standin, page }) => {
    await player.open({ stored: { gainDb: -6, ceilingDb: -18 } });
    await player.untilHeard('amber');
    await until('the worker leads the page', () => standin.owner.lead);
    standin.lead(false);
    standin.setGain(-30);
    await page.waitForTimeout(1500);
    expect((await player.sound()).volume, 'a gain the worker does not lead with is not played').toBeCloseTo(10 ** (-6 / 20), 3);
  });
});
