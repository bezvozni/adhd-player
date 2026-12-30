// The states of the player window. Each test brings the real page to one state with the stand-in worker, judges
// every claim of support/truth.mjs from what is heard and what is shown, and compares the picture with its
// baseline. `known` marks a claim that does not hold today and names its issue: the test then fails when the
// claim starts to hold, so the mark goes away in the same change that fixes the page.
import { test, expect } from './support/player.mjs';
import { MEDIA } from './support/standin.mjs';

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

// The media screens of the track card (#266): the song's position picks the large one. The docked playlist's card has
// no room for them, so there it stays as it is.
test.describe('media screens', () => {
  const show = async ({ player, standin, page }, info, large, at, media = MEDIA) => {
    standin.findMedia('amber', media);
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await page.evaluate((seconds) => window.__ear.jump(seconds), at);
    await expect.poll(() => standin.asked.get('/api/track-media') ?? 0, { message: 'the page asked for the media' }).toBeGreaterThan(0);
    const docked = info.project.name === 'docked';
    await expect(page.locator('.track-screen')).toHaveCount(docked ? 0 : 4);
    if (docked) return;
    await expect(page.locator(`.track-screen[data-screen="${large}"]`)).toHaveAttribute('data-focus', 'true');
    await expect(page.locator('.track-screen[data-playing]'), 'both videos play').toHaveCount(2);
    const videos = page.frames().filter((frame) => frame.url().includes('/embed/'));
    expect(videos).toHaveLength(2);
    for (const video of videos) expect(await video.evaluate(() => commands), 'the video is muted').toContain('mute');
  };

  test('the lyrics are large while a line is sung', async ({ player, standin, page }, info) => {
    await show({ player, standin, page }, info, 'lyrics', 4);
    await player.check('media-lyrics', { hold: 4 });
  });

  test('the music video is large', async ({ player, standin, page }, info) => {
    await show({ player, standin, page }, info, 'clip', 42);
    await player.check('media-clip', { hold: 42 });
  });

  test('the live performance is large', async ({ player, standin, page }, info) => {
    await show({ player, standin, page }, info, 'live', 76);
    await player.check('media-live', { hold: 76 });
  });

  test('a Genius note is large while its line is sung', async ({ player, standin, page }, info) => {
    await show({ player, standin, page }, info, 'genius', 64);
    await player.check('media-genius', { hold: 64 });
  });

  test('a Genius note longer than its screen ends with an ellipsis', async ({ player, standin, page }, info) => {
    const ru = 'Поезд идёт на север, и каждая остановка кажется домом, пока он снова не трогается. '.repeat(14).trim();
    const notes = MEDIA.genius.notes.map((note) => ({ ...note, ru }));
    await show({ player, standin, page }, info, 'genius', 64, { ...MEDIA, genius: { ...MEDIA.genius, notes } });
    if (info.project.name !== 'docked') {
      const inside = await page.locator('.track-screen[data-screen="genius"]').evaluate((screen) => {
        const box = screen.getBoundingClientRect(), note = screen.querySelector('.genius-note'), quote = screen.querySelector('.genius-fragment');
        return { bottom: note.getBoundingClientRect().bottom <= box.bottom, top: quote.getBoundingClientRect().top >= box.top,
          quoteWhole: quote.scrollHeight <= quote.clientHeight + 1, lines: note.clientHeight / parseFloat(getComputedStyle(note).lineHeight) };
      });
      expect(inside).toMatchObject({ bottom: true, top: true, quoteWhole: true });
      expect(Math.abs(inside.lines - Math.round(inside.lines)), 'whole lines').toBeLessThan(0.1);
      expect(inside.lines).toBeGreaterThan(0.9);
    }
    await player.check('media-genius-long', { hold: 64 });
  });
});

// The card's background is the track's own cover (#264): its grey text (#aaa) stays readable on the brightest covers,
// wherever in the card it stands.
for (const fill of ['#ffffff', '#ffff00', '#00ffff', '#ff2020', '#2040ff', 'spots']) {
  test('the card text is readable over a cover of ' + fill, async ({ player, standin, page }) => {
    standin.coverFill = fill;
    await player.open();
    await player.untilHeard('amber');
    await expect(page.locator('#track-ambient')).toHaveAttribute('data-cover', 'shown');
    await expect(page.locator('.track-ambient-image')).toHaveCSS('opacity', '0.9');
    await page.addStyleTag({ content: '#track-current .track-info{visibility:hidden}' });
    const picture = (await page.locator('#track-current').screenshot({ animations: 'disabled' })).toString('base64');
    const { brightest, contrast } = await page.evaluate(async (data) => {
      const image = new Image(); image.src = 'data:image/png;base64,' + data; await image.decode();
      const canvas = document.createElement('canvas'); canvas.width = image.width; canvas.height = image.height;
      const context = canvas.getContext('2d'); context.drawImage(image, 0, 0);
      const light = (rgb) => [...rgb].map((v) => v / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
        .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
      const edge = 8, { data: pixels } = context.getImageData(edge, edge, image.width - 2 * edge, image.height - 2 * edge);   // without the outline
      let brightest = [0, 0, 0];
      for (let i = 0; i < pixels.length; i += 4) {
        const rgb = pixels.subarray(i, i + 3);
        if (light(rgb) > light(brightest)) brightest = [...rgb];
      }
      return { brightest, contrast: (light([170, 170, 170]) + 0.05) / (light(brightest) + 0.05) };
    }, picture);
    expect(contrast, `grey text on rgb(${brightest})`).toBeGreaterThanOrEqual(4.5);
  });
}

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
    await player.check('skips-nothing-prepared');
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

  test('the listener presses Like while the page waits for a track', async ({ player, standin, page }) => {
    standin.ready(1);
    await player.open();
    await player.untilHeard('amber');
    await player.untilShown('buffer', 'Now playing');
    standin.holdNext();
    await standin.press('altx');
    await player.untilShown('status', 'Waiting for a track…');
    await standin.press('altc');
    await page.waitForTimeout(2000);   // long enough for a track to start, if the key started one
    await player.check('like-while-waiting');
  });

  // Started as walk 1193093553 (issue #143): a pause while the page waits for the next track brought back the title of
  // the track the listener had just skipped, and Resume played that track again.
  test('the listener pauses while the page waits for a track', async ({ player, standin }) => {
    standin.ready(1);
    await player.open();
    await player.untilHeard('amber');
    await player.untilShown('buffer', 'Now playing');
    standin.holdNext();
    await standin.press('altx');
    await player.untilShown('status', 'Waiting for a track…');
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
