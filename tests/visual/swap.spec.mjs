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

  // The player moves the system volume in small steps by itself. A step on its way when the code is replaced must not
  // look like the listener's hand to the newer page: that would be reported as a raise and change the listener's level.
  test('a volume step of the player is not taken for the listener\'s hand', async ({ player, standin, page }) => {
    standin.setWindows(30);                       // below the home level: the player raises the system volume itself
    await player.open();
    await player.untilHeard('amber');
    await hostKnowsVersion(standin);
    standin.holdVolumeSet();
    await until('a volume step is on its way', () => standin.held.volumeSet.length >= 1, 15_000);
    standin.editPage(nextVersion);
    await page.waitForTimeout(1500);              // the host waits for the step before it swaps
    await standin.releaseVolumeSet();
    await untilVersion(page, 2);
    await page.waitForTimeout(2000);
    expect(standin.asked.get('/api/volume-event') ?? 0, 'no raise is reported: the listener did not touch the volume').toBe(0);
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
