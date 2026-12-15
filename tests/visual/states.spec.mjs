// The states of the player window. Each test brings the real page to one state with the stand-in worker, judges
// every claim of support/truth.mjs from what is heard and what is shown, and compares the picture with its
// baseline. `known` marks a claim that does not hold today and names its issue: the test then fails when the
// claim starts to hold, so the mark goes away in the same change that fixes the page.
import { test, expect } from './support/player.mjs';

// Claims that do not hold today, by issue.
const WAITING = 76;   // nothing says that the page waits for the worker
const NO_TRACK = 77;  // with no track the title is cut off and the status line is hidden
const NO_AUDIO = 78;  // a chosen track without audio says nothing for six seconds
const REPLACED = 79;  // a page replaced in place loses the playing mark and the pause status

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
    await player.check('replaced-in-place', { hold: 42, known: { 'sound is called playing': REPLACED } });
  });
});

test.describe('silence', () => {
  test('the worker has not answered yet: waiting for the first track', async ({ player, standin }) => {
    standin.holdNext();
    await player.open();
    await player.untilDrawn();
    await player.untilSilentFor(2);
    await player.check('first-track-waiting', { known: { 'silence has a reason in the window': WAITING, 'what the window says can be read': NO_TRACK } });
  });

  test('the worker has nothing ready: the queue is empty', async ({ player, standin }) => {
    standin.ready(0);
    await player.open();
    await player.untilShown('title', 'No track ready');
    await player.untilDrawn();
    await player.untilSilentFor(2);
    await player.check('queue-empty', { known: { 'silence has a reason in the window': NO_TRACK, 'what the window says can be read': NO_TRACK } });
  });

  test('a track is chosen and its audio has not arrived', async ({ player, standin }) => {
    standin.holdAudio('amber');
    await player.open();
    await player.untilShown('title', 'Amber Lines');
    await player.untilDrawn();
    await player.untilSilentFor(2);
    await player.check('track-chosen-no-audio', { known: { 'silence has a reason in the window': NO_AUDIO } });
  });

  test('skips until nothing is prepared, and the worker does not answer', async ({ player, standin }) => {
    standin.ready(3);
    await player.open();
    await player.untilHeard('amber');
    await player.untilShown('buffer', 'Up next');
    standin.holdNext();
    await standin.press('altx');
    await player.untilHeard('basalt');
    await standin.press('altx');
    await player.untilHeard('cinder');
    await player.holdAt(7);
    await standin.press('altx');
    await player.untilSilentFor(2);
    await player.check('skips-nothing-prepared', {
      known: { 'silence has a reason in the window': WAITING, 'a silent window does not show a track the listener left': WAITING } });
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
    await player.check('paused-replaced-in-place', { known: { 'silence has a reason in the window': REPLACED } });
  });
});
