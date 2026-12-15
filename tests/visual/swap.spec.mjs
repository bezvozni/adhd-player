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

  // Issue #93, case 2: the old code waited for its first track when it was replaced. Its answer comes later.
  test('the old code that waited for its first track starts nothing', async ({ player, standin, page }) => {
    standin.holdNext();
    await player.open();
    await until('the old code asks for its first track', () => standin.held.next.length === 1);
    await hostKnowsVersion(standin);
    standin.editPage(nextVersion);
    await untilVersion(page, 2);
    const first = standin.held.next.shift();
    await standin.json(first, standin.next(first));   // the answer reaches the old code only
    await page.waitForTimeout(3000);
    expect(starts(standin), 'the old code started no track').toEqual([]);
    expect((await player.sound()).audible, 'and nothing the window does not show is heard').toBe(false);
  });
});
