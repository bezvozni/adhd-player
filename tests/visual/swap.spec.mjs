// The page code replaced in place (an update from main, or a local edit) while requests of the old code are still
// on their way. The old code is retired: only the newer page may act on the sound. These run the real #live-host
// script and the real page code in Chromium against the stand-in worker; they take no pictures, and the sound does
// not depend on the window shape, so they run in one window.
import { test, expect } from './support/player.mjs';
import { judge } from './support/truth.mjs';

const untilVersion = (page, generation) => expect.poll(() => page.evaluate(() => playerLive.generations),
  { message: 'the page code was replaced in place' }).toBe(generation);
const nextVersion = (html) => html.replace("const APP_NAME='ADHD Player';", "const APP_NAME='ADHD Player';  /* the next version */");
const until = (what, check, timeout = 10_000) => expect.poll(check, { message: what, timeout }).toBe(true);
// The host learns the version it runs from its first answer; a new version before that would just be its own.
const hostKnowsVersion = (standin) => until('the host knows the version it runs', () => (standin.asked.get('/api/ui-version') ?? 0) >= 2);
const starts = (standin) => standin.events.filter((e) => e.kind === 'start').map((e) => e.videoId);

// What is heard, for `seconds`: always the same single track, and the window tells the truth about it.
async function keepsPlaying(player, videoId, seconds) {
  const end = Date.now() + seconds * 1000;
  do {
    const facts = await player.facts();
    expect(facts.sound.track, `"${videoId}" is still heard`).toBe(videoId);
    expect(facts.sound.voices, 'one track at a time').toBe(1);
    expect(judge(facts).filter((v) => !v.ok).map((v) => `${v.claim}: ${v.why}`), 'the window tells the truth').toEqual([]);
    await player.page.waitForTimeout(300);
  } while (Date.now() < end);
}

test.beforeEach(({}, info) => { test.skip(info.project.name !== 'wide', 'one window shape is enough for the sound') });

test.describe('the replaced page code', () => {
  // Issue #93, case 1: a queue refresh of the old code is answered after the newer code moved on to another track.
  // The answer does not list that track; the old code used to unload every file its own state did not want.
  test('a late answer to the old code leaves the newer page\'s track playing', async ({ player, standin, page }) => {
    await player.open();
    await player.untilHeard('amber');
    standin.holdNext();
    await until('the old code asks for the queue', () => standin.held.next.length >= 1);
    await hostKnowsVersion(standin);
    standin.editPage(nextVersion);
    await untilVersion(page, 2);
    await standin.press('next');                  // the newer page skips to the next track it already has
    await player.untilHeard('basalt');
    await until('the worker heard that "basalt" started', () => starts(standin).includes('basalt'));
    await standin.releaseNext();                  // the old request is answered first: "cinder" next, no "basalt"
    await keepsPlaying(player, 'basalt', 4);
  });

  // Another window took over while the old code still asked whether it had (its report of a Like was on its way).
  test('a window that was told to give way gives way after the update', async ({ player, standin, page }) => {
    await player.open();
    await player.untilHeard('amber');
    await hostKnowsVersion(standin);
    await until('the start of "amber" reached the worker', () => starts(standin).includes('amber'));
    standin.mode.event = 'hold';
    await standin.press('altc');                  // Like: its report waits at the worker
    await until('the report of the Like waits', () => standin.held.event.length >= 1);
    standin.active = 'another-window';
    await standin.press('yield');                 // the old code waits for the report before it asks
    await page.waitForTimeout(300);
    standin.editPage(nextVersion);
    await untilVersion(page, 2);
    standin.mode.event = 'answer';
    await standin.flush('event', (route) => standin.json(route, {}));
    await player.untilSilent();
    await player.untilShown('status', 'Playing in another window · This window is paused');
  });

  // The worker's volume owner leads the gain (#285). The replaced code tells it that it leaves, the newer code
  // reports as a new generation of the same page, and the owner leads it with the gain it plays: nothing is heard
  // change, and no page sets the system volume or reports a raise.
  test('a page swap keeps the gain and the worker keeps leading', async ({ player, standin, page }) => {
    await player.open({ stored: { gainDb: -12, ceilingDb: -20 } });
    await player.untilHeard('amber');
    await until('the worker leads the page', () => standin.owner.lead);
    const before = (await player.sound()).volume;
    expect(before, 'the stored gain is heard').toBeCloseTo(10 ** (-12 / 20), 3);
    const first = standin.owner.reports.find((r) => !r.leaving);
    await hostKnowsVersion(standin);
    standin.editPage(nextVersion);
    await untilVersion(page, 2);
    await until('the newer code reports', () => standin.owner.reports.some((r) => !r.leaving && r.gen !== first.gen));
    for (let i = 0; i < 10; i++) {
      expect(Math.abs((await player.sound()).volume - before), 'the gain heard stays through the swap').toBeLessThanOrEqual(0.001);
      await page.waitForTimeout(200);
    }
    const leaving = standin.owner.reports.filter((r) => r.leaving);
    expect(leaving.map((r) => [r.pid, r.gen]), 'the replaced code says once that it leaves').toEqual([[first.pid, first.gen]]);
    const newer = standin.owner.reports.filter((r) => !r.leaving && r.gen !== first.gen);
    expect(newer.every((r) => r.pid === first.pid && r.protocol === 2), 'the newer code reports as the same page').toBe(true);
    // The hello: the newer code reports at the end of its code, not with the 5 s heartbeat. The owner keeps leading
    // only that long, and adopts it with the sounding it reports in one step (dev/volume-flow.md "A swap in place").
    const at = (r) => standin.owner.arrived[standin.owner.reports.indexOf(r)];
    expect(at(newer[0]) - at(leaving[0]), 'the newer code says hello within a second of the leaving').toBeLessThan(1000);
    expect([newer[0].sounding, newer[0].moment?.videoId], 'and its hello says the handed track sounds').toEqual([true, 'amber']);
    expect(newer.length > 0 && newer.every((r) => r.sounding && r.moment?.videoId === 'amber'),
      'the newer code says the same track sounds on: it took over the track that sounds').toBe(true);
    expect(standin.owner.lead && standin.owner.gen === newer[0].gen, 'the worker leads the newer code').toBe(true);
    expect(standin.asked.get('/api/volume-event') ?? 0, 'no raise is reported: the listener did not touch the volume').toBe(0);
    expect(standin.asked.get('/api/volume') ?? 0, 'no page sets or reads the system volume itself').toBe(0);
  });

  // The worker keeps leading between the leaving and the hello, and a gain it publishes in that gap (a tap's, a return
  // step's make-up) reaches the newer code: it plays that gain, and the worker leads it with it. Lost, the music
  // would stay that much quieter, or the tap would raise nothing.
  test('a gain the worker publishes between the leaving and the hello is heard after the swap', async ({ player, standin, page }) => {
    await player.open({ stored: { gainDb: -12, ceilingDb: -6 } });
    await player.untilHeard('amber');
    await until('the worker leads the page', () => standin.owner.lead);
    expect((await player.sound()).volume, 'the stored gain is heard').toBeCloseTo(10 ** (-12 / 20), 3);
    const first = standin.owner.reports.find((r) => !r.leaving);
    await hostKnowsVersion(standin);
    standin.atLeaving = () => standin.setGain(-9);
    standin.editPage(nextVersion);
    await untilVersion(page, 2);
    await until('the worker leads the newer code', () => standin.owner.lead && standin.owner.gen !== first.gen);
    await expect.poll(async () => (await player.sound()).volume, { message: 'the newer code plays the gain published in the gap' })
      .toBeCloseTo(10 ** (-9 / 20), 3);
    expect(standin.owner.gainDb, 'and the worker leads it with that gain').toBe(-9);
    expect(standin.owner.reports.filter((r) => r.leaving).length, 'the replaced code said once that it leaves').toBe(1);
    await keepsPlaying(player, 'amber', 2);
    expect((await player.sound()).volume, 'nothing takes it back').toBeCloseTo(10 ** (-9 / 20), 3);
  });

  // Issue #93, case 2, and issue #92: the old code waited for its first track when it was replaced. Its answer comes
  // later and starts nothing; the newer page asks for itself and plays the track it is given.
  test('the old code that waited for its first track starts nothing, the newer page starts it', async ({ player, standin, page }) => {
    standin.holdNext();
    await player.open();
    await until('the old code asks for its first track', () => standin.held.next.length === 1);
    await hostKnowsVersion(standin);
    standin.editPage(nextVersion);
    await untilVersion(page, 2);
    await until('the newer page asks for the track itself', () => standin.held.next.length === 2);
    const first = standin.held.next.shift();
    await standin.json(first, standin.next(first));   // the answer reaches the old code only
    await page.waitForTimeout(1500);
    expect(starts(standin), 'the old code started no track').toEqual([]);
    expect((await player.sound()).audible, 'and nothing the window does not show is heard').toBe(false);
    await standin.releaseNext();
    await player.untilHeard('amber');
    await keepsPlaying(player, 'amber', 3);
    expect(starts(standin), 'one start, from the newer page').toEqual(['amber']);
  });
});

// Issue #92: the page replaced while it waited for the worker to name a track. The music starts once a track is
// ready, with no key pressed.
test.describe('the page replaced while it waits for a track', () => {
  test('for the first one, and the old request is gone with the old worker', async ({ player, standin, page }) => {
    player.expectError(/Failed to load resource/);   // the old request, cut off
    standin.holdNext();
    await player.open();
    await until('the page asks for its first track', () => standin.held.next.length === 1);
    await hostKnowsVersion(standin);
    standin.editPage(nextVersion);
    await untilVersion(page, 2);
    await until('the newer page asks for the track itself', () => standin.held.next.length === 2);
    await standin.held.next.shift().abort();
    await standin.releaseNext();
    await player.untilHeard('amber');
    await keepsPlaying(player, 'amber', 3);
  });

  test('with "No track ready" on show', async ({ player, standin, page }) => {
    standin.ready(0);
    await player.open();
    await player.untilShown('title', 'No track ready');
    await hostKnowsVersion(standin);
    standin.editPage(nextVersion);
    await untilVersion(page, 2);
    standin.ready(3);
    await player.untilHeard('amber');
    await keepsPlaying(player, 'amber', 3);
  });

  for (const [how, leave] of [
    ['after a track ended', async (page) => { await page.evaluate(() => window.__ear.jump(182.5)) }],
    // After a skip the skipped track plays on until the next one sounds (issue #100), and the page code is not replaced
    // meanwhile: only one generation may stop that track. Once it has run out, the page waits as after a track ended.
    ['after a skip', async (page, standin, player) => {
      await standin.press('next');
      await player.untilShown('status', 'Next track is not ready yet');
      standin.editPage(nextVersion);
      await page.waitForTimeout(2500);   // the host would have swapped by now
      expect(await page.evaluate(() => playerLive.generations), 'no swap while the skipped track plays on').toBe(1);
      await player.untilHeard('amber');
      await page.evaluate(() => window.__ear.jump(182.5));
      return true;   // the page code is edited already
    }],
  ]) {
    test(how, async ({ player, standin, page }) => {
      standin.ready(1);
      await player.open();
      await player.untilHeard('amber');
      await player.untilShown('buffer', 'Now playing');   // nothing prepared after "amber"
      await hostKnowsVersion(standin);
      standin.holdNext();
      const edited = await leave(page, standin, player);
      await player.untilSilentFor(1);
      await until('the page waits for the worker', () => standin.held.next.length >= 1);
      if (!edited) standin.editPage(nextVersion);
      await untilVersion(page, 2);
      // While the worker still says nothing, the newer page shows the wait and offers nothing to press.
      await player.untilShown('title', 'Picking the next track…');
      const facts = await player.facts();
      expect(facts.shows.start.seen, 'no button: the music comes by itself').toBe('no');
      expect(judge(facts).filter((v) => !v.ok).map((v) => `${v.claim}: ${v.why}`), 'the window tells the truth while it waits').toEqual([]);
      standin.ready(2);
      await standin.releaseNext();
      await player.untilHeard('basalt');
      await keepsPlaying(player, 'basalt', 3);
      // "amber" is reported once as left. After a skip its later end is not a second report: the browser fires
      // 'pause' and then 'ended' as it runs out, and the page must not take that for the end of a track heard to the end.
      expect(standin.events.filter((e) => e.videoId === 'amber' && ['start', 'early', 'alt_x', 'end'].includes(e.kind)).map((e) => e.kind),
        'amber is reported once as started and once as left').toEqual(['start', edited ? 'early' : 'end']);
    });
  }
});

// Issue #178: the safety paths of an update in place. New page code that throws must not stop the music: the #live-host
// script runs the previous code again on the same state, says so, and the next good version swaps in as usual.
test.describe('new page code that fails', () => {
  const broken = (where) => (html) => where === 'start'
    ? html.replace("const APP_NAME='ADHD Player';", "const APP_NAME='ADHD Player'; throw new Error('broken update at the start');")
    : html.replace('applyMode();\n</script>', "applyMode();\nthrow new Error('broken update at the end');\n</script>");
  const fixed = (html) => html.replace("const APP_NAME='ADHD Player';", "const APP_NAME='ADHD Player';  /* the fixed version */");

  // At the start the new code fails before it takes over; at the end it has taken the playing track over (liveAdopt)
  // and must give it back without a second voice.
  for (const [where, generations] of [['start', 2], ['end', 3]]) {
    test(`at the ${where}: the previous code plays on, the keys work, and a fixed version swaps in`, async ({ player, standin, page }) => {
      player.expectError(/live update failed/);
      player.expectError(new RegExp(`broken update at the ${where}`));
      await player.open();
      await player.untilHeard('amber');
      await hostKnowsVersion(standin);
      standin.editPage(broken(where));
      await untilVersion(page, generations);
      expect(await page.evaluate(() => playerLive.lastError), 'the host keeps the error').toContain(`broken update at the ${where}`);
      await player.untilShown('notice', `Update failed: Error: broken update at the ${where}`);
      await keepsPlaying(player, 'amber', 3);
      await standin.press('next');                 // the previous code, run again, still takes the keys
      await player.untilHeard('basalt');
      standin.pageEdits.length = 0;                 // the next commit fixes it
      standin.editPage(fixed);
      await untilVersion(page, generations + 1);
      expect(await page.evaluate(() => playerLive.lastError), 'a good version clears the error').toBeNull();
      await keepsPlaying(player, 'basalt', 3);
    });
  }
});

// Issue #178: a changed UI block (ui/<name>.js) is loaded and mounted with the state of the block it replaces, and the
// page code is not replaced. A new block version that fails to mount leaves the previous one in place.
test.describe('a changed UI block', () => {
  const asked = (standin, name) => standin.asked.get(`/ui/${name}.js`) ?? 0;

  test('is mounted with the old block\'s state while the music plays on', async ({ player, standin, page }) => {
    await player.open();
    await player.untilHeard('amber');
    await until('the page loaded the blocks', () => asked(standin, 'track-stage') >= 1 && asked(standin, 'queue-view') >= 1);
    const queueViewLoads = asked(standin, 'queue-view');
    standin.editBlock('track-stage', (code) => code.replace('export function mount(host, saved){',
      'export function mount(host, saved){ globalThis.__trackStageV2 = { saved };'));
    await until('the new block is mounted', () => page.evaluate(() => !!globalThis.__trackStageV2));
    const saved = await page.evaluate(() => globalThis.__trackStageV2.saved);
    expect(saved && typeof saved === 'object' && 'covers' in saved, 'it got the old block\'s state()').toBe(true);
    expect(await page.evaluate(() => playerLive.generations), 'the page code was not replaced').toBe(1);
    expect(asked(standin, 'queue-view'), 'the other blocks were not loaded again').toBe(queueViewLoads);
    await keepsPlaying(player, 'amber', 3);
  });

  test('that fails to mount leaves the previous version drawing', async ({ player, standin, page }) => {
    player.expectError(/UI block track-stage failed to mount/);
    await player.open();
    await player.untilHeard('amber');
    await until('the page loaded the block', () => asked(standin, 'track-stage') >= 1);
    // The track stage draws the cover behind the current track; mounting a new version first disposes the old one.
    const covers = () => page.evaluate(() => document.getElementById('track-ambient').children.length);
    await until('the track stage draws the cover', async () => (await covers()) > 0);
    standin.editBlock('track-stage', (code) => code.replace('export function mount(host, saved){',
      "export function mount(host, saved){ globalThis.__trackStageTried = true; throw new Error('broken block');"));
    await until('the new block was tried', () => page.evaluate(() => !!globalThis.__trackStageTried));
    await until('the previous version draws the cover again', async () => (await covers()) > 0);
    await page.waitForTimeout(2500);   // past the next block check (every 2 s): the previous version stays
    expect(await covers(), 'the cover is still drawn').toBeGreaterThan(0);
    await keepsPlaying(player, 'amber', 2);
    expect(await page.evaluate(() => playerLive.generations), 'the page code was not replaced').toBe(1);
  });
});
