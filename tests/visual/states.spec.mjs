// The states of the player window. Each test brings the real page to one state with the stand-in worker, judges
// every claim of support/truth.mjs from what is heard and what is shown, and compares the picture with its
// baseline. `known` marks a claim that does not hold today and names its issue: the test then fails when the
// claim starts to hold, so the mark goes away in the same change that fixes the page.
import { test, expect } from './support/player.mjs';

// Claims that do not hold today, by issue: none at the moment (a mark goes here as `const NAME = <issue>;`).

const untilVersion = (page, generation) => expect.poll(() => page.evaluate(() => playerLive.generations),
  { message: 'the page code was replaced in place' }).toBe(generation);
const nextVersion = (html) => html.replace("const APP_NAME='ADHD Player';", "const APP_NAME='ADHD Player';  /* the next version */");

test.describe('sound', () => {
  test('a track plays', async ({ player }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await player.check('playing', { hold: 42 });
  });

  test('a quiet track: the saved gain is low and the system volume is about half', async ({ player, standin }) => {
    standin.setWindows(51);
    await player.open({ stored: { gainDb: -25, ceilingDb: -36.7 } });
    await player.untilHeard('amber');
    await player.untilDrawn();
    const facts = await player.check('quiet', { hold: 42 });
    expect(facts.sound.volume, 'the saved gain is the gain of the sound').toBeCloseTo(10 ** (-25 / 20), 3);
  });

  test('the next track after a skip', async ({ player, standin }) => {
    await player.open();
    await player.untilHeard('amber');
    await standin.press('altx');
    await player.untilHeard('basalt');
    // The worker logs the silence before this start too, not only before the first one (issue #287).
    await expect.poll(() => standin.timings.at(-1)?.v, { message: 'the page sent the record of the silence' }).toBe('basalt');
    expect(standin.timings.map((record) => [record.cause, record.ended, record.v])).toEqual([['first', 'playing', 'amber'], ['alt_x', 'playing', 'basalt']]);
    await player.untilDrawn();
    await player.check('after-a-skip', { hold: 42 });
  });

  test('a track ends and the next one starts by itself', async ({ player, page }) => {
    await player.open();
    await player.untilHeard('amber');
    await page.evaluate(() => window.__ear.jump(182.5));
    await player.untilHeard('basalt');
    await player.untilDrawn();
    await player.check('next-by-itself', { hold: 42 });
  });

  test('the file of the first track is missing: the next one plays', async ({ player, standin }) => {
    standin.loseAudio('amber');
    player.expectError(/404/);
    await player.open();
    await player.untilHeard('basalt');
    await player.untilDrawn();
    await player.check('file-missing', { hold: 42 });
  });

  test('the page is replaced in place while a track plays', async ({ player, standin, page }) => {
    await player.open();
    await player.untilHeard('amber');
    standin.editPage(nextVersion);
    await untilVersion(page, 2);
    await player.untilHeard('amber');
    await player.untilDrawn();
    await player.check('replaced-in-place', { hold: 42 });
  });
});

test.describe('silence', () => {
  test('the worker has not answered yet: waiting for the first track', async ({ player, standin }) => {
    standin.holdNext();
    await player.open();
    await player.untilDrawn();
    await player.untilSilentFor(2);
    await player.check('first-track-waiting');
  });

  test('the worker has been silent for minutes', async ({ player, standin, page }) => {
    standin.holdNext();
    await page.clock.install();
    await player.open();
    await player.untilShown('status', 'Waiting for a track…');
    await page.clock.fastForward('03:30');
    await player.untilShown('status', 'Waiting for a track · 3 min');
    await player.untilDrawn();
    await player.untilSilentFor(1);
    await player.check('first-track-waiting-minutes');
  });

  test('the worker has nothing ready: the queue is empty', async ({ player, standin }) => {
    standin.ready(0);
    await player.open();
    await player.untilShown('title', 'No track ready');
    await player.untilDrawn();
    await player.untilSilentFor(2);
    await player.check('queue-empty');
  });

  test('a track is chosen and its audio has not arrived', async ({ player, standin }) => {
    standin.holdAudio('amber');
    await player.open();
    await player.untilShown('title', 'Amber Lines');
    await player.untilDrawn();
    await player.untilSilentFor(2);
    await player.check('track-chosen-no-audio');
  });

  // Issue #100: with nothing prepared the skipped track plays on, and stays on show, until the next one sounds.
  test('skips until nothing is prepared, and the worker does not answer', async ({ player, standin, page }) => {
    standin.ready(3);
    await player.open();
    await player.untilHeard('amber');
    await player.untilShown('buffer', 'Up next');
    standin.holdNext();
    await standin.press('altx');
    await player.untilHeard('basalt');
    await standin.press('altx');
    await player.untilHeard('cinder');
    const left = Date.now();
    await standin.press('altx');
    await player.untilShown('status', 'Next track is not ready yet');
    await page.waitForTimeout(2000);
    await player.untilHeard('cinder');
    await player.untilDrawn();
    await player.check('skips-nothing-prepared', { hold: 7 });

    // The worker answers 4 s after the skip: "dune" starts, "cinder" stops in that moment, and the record of the start
    // says that the listener heard no silence (issue #287).
    await page.waitForTimeout(Math.max(0, 4000 - (Date.now() - left)));
    standin.ready(4);
    await standin.releaseNext();
    await player.untilHeard('dune');
    await expect.poll(() => standin.timings.at(-1)?.v, { message: 'the page sent the record of the start' }).toBe('dune');
    const record = standin.timings.at(-1);
    expect([record.cause, record.ended]).toEqual(['alt_x', 'playing']);
    expect(record.silence_ms, 'the skipped track played until the next one sounded').toBeLessThan(100);
    expect(standin.events.filter((event) => ['early', 'alt_x'].includes(event.kind)).map((event) => event.videoId),
      'each skip is reported once').toEqual(['amber', 'basalt', 'cinder']);
  });

  test('a track ends, nothing is prepared, and the worker does not answer', async ({ player, standin, page }) => {
    standin.ready(1);
    await player.open();
    await player.untilHeard('amber');
    await player.untilShown('buffer', 'Now playing');
    standin.holdNext();
    await page.evaluate(() => window.__ear.jump(182.5));
    await player.untilSilentFor(2);
    await player.check('track-ends-nothing-prepared');
  });

  // The skipped track plays on while the page waits (issue #100); Like does not rate it.
  test('the listener presses Like while the page waits for a track', async ({ player, standin, page }) => {
    standin.ready(1);
    await player.open();
    await player.untilHeard('amber');
    await player.untilShown('buffer', 'Now playing');
    standin.holdNext();
    await standin.press('altx');
    await player.untilShown('status', 'Next track is not ready yet');
    await standin.press('altc');
    await page.waitForTimeout(2000);   // long enough for a track to start, if the key started one
    await player.untilHeard('amber');
    await player.check('like-while-waiting', { hold: 42 });
    expect(standin.events.filter((event) => event.kind === 'like'), 'nothing is rated').toEqual([]);
  });

  // Started as walk 1193093553 (issue #143): a pause while the page waits for the next track brought back the title of
  // the track the listener had just skipped, and Resume played that track again. The skipped track, which plays on
  // until then (issue #100), stops with the pause.
  test('the listener pauses while the page waits for a track', async ({ player, standin }) => {
    standin.ready(1);
    await player.open();
    await player.untilHeard('amber');
    await player.untilShown('buffer', 'Now playing');
    standin.holdNext();
    await standin.press('altx');
    await player.untilShown('status', 'Next track is not ready yet');
    await standin.press('pausetoggle');
    await player.untilShown('status', 'Emergency pause · Resume when ready');
    await player.untilSilentFor(2);
    await player.untilDrawn();
    await player.check('paused-while-waiting');

    // Resume asks the worker for the next track: the skipped one is not heard again.
    await standin.press('pausetoggle');
    await player.untilShown('status', 'Waiting for a track…');
    await player.untilSilentFor(2);
    standin.ready(2);
    await standin.releaseNext();
    await player.untilHeard('basalt');
    expect(standin.events.filter((event) => event.kind === 'start').map((event) => event.videoId),
      'the worker hears of the next track starting').toEqual(['amber', 'basalt']);
  });

  test('the listener pauses', async ({ player, standin }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await player.holdAt(42);
    await standin.press('pause');
    await player.untilSilentFor(1);
    await player.check('paused');
  });

  test('the listener pauses the only track there is', async ({ player, standin }) => {
    standin.ready(1);
    await player.open();
    await player.untilHeard('amber');
    await player.untilShown('buffer', 'Now playing');
    await player.holdAt(42);
    await standin.press('pausetoggle');
    await player.untilSilent();
    await player.untilShown('status', 'Emergency pause · Resume when ready');
    await player.untilDrawn();
    await player.check('paused-nothing-queued');
  });

  test('the only track there is has been chosen and its audio has not arrived', async ({ player, standin }) => {
    standin.ready(1);
    standin.holdAudio('amber');
    await player.open();
    await player.untilShown('title', 'Amber Lines');
    await player.untilDrawn();
    await player.untilSilentFor(2);
    await player.check('single-track-no-audio');
  });

  test('the page is replaced in place during a pause', async ({ player, standin, page }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await player.holdAt(42);
    await standin.press('pause');
    await player.untilSilentFor(1);
    standin.editPage(nextVersion);
    await untilVersion(page, 2);
    await player.untilDrawn();
    await player.check('paused-replaced-in-place');
  });
});
