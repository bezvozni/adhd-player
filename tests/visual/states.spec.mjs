// The states of the player window. Each test brings the real page to one state with the stand-in worker, judges
// every claim of support/truth.mjs from what is heard and what is shown, and compares the picture with its
// baseline. `known` marks a claim that does not hold today and names its issue: the test then fails when the
// claim starts to hold, so the mark goes away in the same change that fixes the page.
import { test, expect, TRACKS } from './support/player.mjs';
import { MEDIA, SHAPES } from './support/standin.mjs';
import { measureDrawn, stretched } from './support/sharp.mjs';

// Claims that do not hold today, by issue: none at the moment (a mark goes here as `const NAME = <issue>;`).

// #268: the longest statuses the player writes (all in Russian since #559), and card sizes from statusRoom up
// (support/truth.mjs): a compact card (narrower than 140 px) from 150 px tall, a wider one from 118 px.
const LONG_STATUSES = [
  'Играет из твоей библиотеки · Новые треки скачиваются',
  'Прошлый трек возвращён · на 30% остатка вперёд',
  'Пауза после обновления · Можно продолжить',
  'Играет в другом окне · Это окно на паузе',
  'Не удалось загрузить очередь · Пробую снова…',
  'Не удалось загрузить очередь · 59 мин',
];
const CARD_SIZES = [[80, 150], [100, 150], [139, 150], [80, 240], [139, 240],
  [150, 118], [200, 118], [300, 118], [150, 160], [300, 240]];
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

  // Issue #112: with 43% of the track left the playlist card is lower than two lines. It keeps the title's line, whole.
  test('a track plays past its middle', async ({ player, page }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(104));
    await expect.poll(async () => (await player.shows()).elapsed, { message: 'the clock has moved on' }).toBeGreaterThanOrEqual(104);
    await player.check('past-the-middle', { hold: 104 });
  });

  // Issue #112: a title and an artist too long for one line wrap; in the playlist no row of the card is cut.
  test('a track with a long title and artist plays', async ({ player, standin, page }) => {
    const long = TRACKS.find((track) => track.videoId === 'ivory');
    standin.catalog = [long, ...TRACKS.filter((track) => track !== long)];
    await player.open();
    await player.untilHeard('ivory');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(42));
    await expect.poll(async () => (await player.shows()).elapsed, { message: 'the clock has moved on' }).toBeGreaterThanOrEqual(42);
    await player.check('long-title', { hold: 42 });
  });

  // Issue #112: a title longer than the two lines the playlist gives the title and the artist ends with an ellipsis;
  // past a third of the track the card is lower than those two lines, and they go with the ellipsis.
  const playJasperTo = async ({ player, standin, page }, at) => {
    const long = TRACKS.find((track) => track.videoId === 'jasper');
    standin.catalog = [long, ...TRACKS.filter((track) => track !== long)];
    await player.open();
    await player.untilHeard('jasper');
    await player.untilDrawn();
    await page.evaluate((s) => window.__ear.jump(s), at);
    await expect.poll(async () => (await player.shows()).elapsed, { message: 'the clock has moved on' }).toBeGreaterThanOrEqual(at);
  };
  test('a track with a title too long for two lines plays', async ({ player, standin, page }) => {
    await playJasperTo({ player, standin, page }, 42);
    await player.check('very-long-title', { hold: 42 });
  });
  test('a track with a title too long for two lines plays past a third', async ({ player, standin, page }) => {
    await playJasperTo({ player, standin, page }, 80);
    await player.check('very-long-title-late', { hold: 80 });
  });

  // Issue #112: a short title with an artist that wraps past the two lines, so the clamp shortens the name and ends it
  // with an ellipsis. The name is one row: past 44% of the track the card is lower than the clamp, and the title, the
  // artist and the ellipsis go together. Before, the artist went alone and the ellipsis stayed under the title.
  test('a track with a short title and a long artist plays past the name\'s row', async ({ player, standin, page }) => {
    const kestrel = TRACKS.find((track) => track.videoId === 'kestrel');
    standin.catalog = [kestrel, ...TRACKS.filter((track) => track !== kestrel)];
    await player.open();
    await player.untilHeard('kestrel');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(92));
    await expect.poll(async () => (await player.shows()).elapsed, { message: 'the clock has moved on' }).toBeGreaterThanOrEqual(92);
    const facts = await player.check('long-artist-gone', { hold: 92 });
    if (facts.shows.layout === 'list') {
      expect(facts.shows.title.seen, 'the title goes with its shortened artist').toBe('no');
      expect(facts.shows.artist.seen, 'the artist has gone').toBe('no');
    }
  });
  // The same with a title on two lines whose second line the artist shares: the clamp's ellipsis ends the title's own
  // line, so the title has to go with the artist, not 2 px after it (at 1:17 of 3:20 the card is 52 px, between
  // where the title's text ends and where the clamp does).
  test('a track with a two-line title and a long artist plays past the name\'s row', async ({ player, standin, page }) => {
    const linden = TRACKS.find((track) => track.videoId === 'linden');
    standin.catalog = [linden, ...TRACKS.filter((track) => track !== linden)];
    await player.open();
    await player.untilHeard('linden');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(77));
    await expect.poll(async () => (await player.shows()).elapsed, { message: 'the clock has moved on' }).toBeGreaterThanOrEqual(77);
    const facts = await player.check('long-name-gone', { hold: 77 });
    if (facts.shows.layout === 'list') {
      expect(facts.shows.title.seen, 'the title goes with its shortened artist').toBe('no');
      expect(facts.shows.artist.seen, 'the artist has gone').toBe('no');
    }
  });

  // Issue #112: the tails of g, j, p, y and the marks under ș, ţ, ç are drawn up to 2 px below the title's text box.
  // At 2:10 of 3:20 the card is 29 px (until 2:12): the box ends at 28 px and the tails at 30, so the title has gone
  // whole rather than lose the bottom of its tails to the edge (1 px of room would keep it and cut the comma under Ș).
  test('a track whose title has tails below the letters plays late', async ({ player, standin, page }) => {
    const mistral = TRACKS.find((track) => track.videoId === 'mistral');
    standin.catalog = [mistral, ...TRACKS.filter((track) => track !== mistral)];
    await player.open();
    await player.untilHeard('mistral');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(130));
    await expect.poll(async () => (await player.shows()).elapsed, { message: 'the clock has moved on' }).toBeGreaterThanOrEqual(130);
    const facts = await player.check('tails-late', { hold: 130 });
    if (facts.shows.layout === 'list') expect(facts.shows.title.seen, 'the title has gone whole').toBe('no');
  });

  // Issue #112: undoing a skip turns the restored name back in (the page flip). A turned line measures larger than it
  // lies (held here where it starts); the name must not be hidden while it turns. The skip comes early, at 0:14, and
  // the undo moves the restored track on by 30% of the time left, to 1:10: there the card is 55 px without a status
  // (74 px while the status the undo writes lasts, #113), and the turned line would end at about 61 px. Everything,
  // the picture included, is judged at 1:10.
  test('the listener undoes a skip early in a track with a long artist', async ({ player, standin, page }) => {
    const kestrel = TRACKS.find((track) => track.videoId === 'kestrel');
    standin.catalog = [kestrel, ...TRACKS.filter((track) => track !== kestrel)];
    await player.open();
    await player.untilHeard('kestrel');
    await player.untilDrawn();
    await page.evaluate(() => window.__ear.jump(14.3));
    await expect.poll(async () => (await player.shows()).elapsed, { message: 'the clock has moved on' }).toBeGreaterThanOrEqual(14);
    // A second tap of the skip key within 200 ms undoes the skip, and the flip that turns the restored name in lasts
    // 280 ms. A loaded machine can deliver the tap later or look too late, so the test keeps the undo window open
    // from the first tap and holds the flip where it starts on the second.
    await page.evaluate(() => {
      const tap = altx;
      window.altx = () => {
        const undo = !!altxGesture;
        tap();
        if (altxGesture) clearTimeout(altxGesture.timer);
        if (undo && pageFlip) { pageFlip.pause(); pageFlip.currentTime = 0; }
      };
    });
    await standin.press('altx');
    await page.waitForFunction(() => cur && cur.videoId !== 'kestrel' && flippedTrack === (cur.queue_id ?? cur.videoId));
    await standin.press('altx');
    await page.waitForFunction(() => cur?.videoId === 'kestrel' && pageFlip?.playState === 'paused');
    // Let the restored card take its height at 1:10 before the rows are fitted. The status the undo writes keeps the
    // clock's row (#113), which would also make room for the turned line, so the check empties it and judges the
    // name's own row, as it lies when the status is gone.
    await page.waitForFunction(() => document.getElementById('player-shell').dataset.layout !== 'list' ||
      parseFloat(document.getElementById('track-current').style.height) < 84);
    const turning = await page.evaluate(() => {
      const status = document.getElementById('status'), said = status.textContent;
      status.textContent = ''; updateListProgress();
      const list = document.getElementById('player-shell').dataset.layout === 'list';
      const card = parseFloat(document.getElementById('track-current').style.height);
      // The clock runs on (55 px until about 1:10.2, then 54 px): the card only has to be lower than the turned line.
      const result = { lowerThanTurnedLine: !list || card < 60,
        room: document.getElementById('title').dataset.room ?? null,
        shown: document.getElementById('track-line').checkVisibility({ checkVisibilityCSS: true }) };
      status.textContent = said; updateListProgress();
      return result;
    });
    expect(turning, 'the name shows while it turns back in, on the card at 1:10')
      .toEqual({ lowerThanTurnedLine: true, room: null, shown: true });
    await page.evaluate(() => pageFlip.finish());
    await player.untilHeard('kestrel');
    await player.check('undo-long-artist', { hold: 70 });
  });

  test('the next track after a skip', async ({ player, standin }) => {
    await player.open();
    await player.untilHeard('amber');
    await standin.press('altx');
    await player.untilHeard('basalt');
    // The worker logs the silence before this start too, not only before the first one (issue #287).
    await expect.poll(() => standin.timings.at(-1)?.v, { message: 'the page sent the record of the silence' }).toBe('basalt');
    expect(standin.timings.map((record) => [record.cause, record.ended, record.v])).toEqual([['first', 'playing', 'amber'], ['alt_x', 'playing', 'basalt']]);
    // How the window drew the change (#569): one frames record 2 s after it, with Long Animation Frames in Chromium.
    await expect.poll(() => standin.otherRecords.find((r) => r.kind === 'frames' && r.v === 'basalt'),
      { message: 'the page sent the frames record of the change', timeout: 8000 }).toBeTruthy();
    const drawn = standin.otherRecords.find((r) => r.kind === 'frames' && r.v === 'basalt');
    expect([drawn.cause, drawn.shown, drawn.frames > 20, Number.isFinite(drawn.first_ms), Number.isFinite(drawn.busy_ms),
      /^\d+x\d+$/.test(drawn.size)]).toEqual(['skip', true, true, true, true, true]);
    // #587: its long frames and what it loaded, as the worker's line takes them (an empty list: none)
    expect(drawn.long, 'the long frames of the change').toMatch(/^$|^-?\d+\+\d+r-?\d+s\d+b\d+(,-?\d+\+\d+r-?\d+s\d+b\d+)*$/);
    expect(drawn.loads, 'the frames and pictures it loaded').toMatch(/^$|^[fi]-?\d+(\+\d+)?(,[fi]-?\d+(\+\d+)?)*$/);
    await player.untilDrawn();
    await player.check('after-a-skip', { hold: 42 });
  });

  // #520: at a skip the card does not jump to the new track's height; it slides there in 0.3 s, transform only.
  for (const reduced of [false, true]) {
    test(reduced ? 'with reduced motion the card takes its new height at once' : 'at a skip the card slides to its new height', async ({ player, standin, page }) => {
      if (reduced) await page.emulateMedia({ reducedMotion: 'reduce' });
      await player.open();
      await player.untilHeard('amber');
      await player.untilDrawn();
      test.skip(await page.evaluate(() => document.getElementById('player-shell').dataset.layout === 'list'), 'the docked playlist keeps the card in place');
      await page.evaluate(() => {
        const card = document.getElementById('track-current'), seen = window.__glide = [];
        const tick = () => { seen.push({ key: card.dataset.key, top: parseFloat(card.style.top), shift: new DOMMatrix(getComputedStyle(card).transform).f }); requestAnimationFrame(tick) };
        requestAnimationFrame(tick);
      });
      await expect.poll(() => page.evaluate(() => window.__glide.length), { message: 'frames are watched' }).toBeGreaterThan(0);
      const before = await page.evaluate(() => window.__glide.at(-1));
      await standin.press('altx');
      await player.untilHeard('basalt');
      await page.waitForTimeout(600);
      const after = (await page.evaluate(() => window.__glide)).filter((frame) => frame.key !== before.key);
      expect(Math.abs(after[0].top - before.top), 'the new track\'s card stands at another height').toBeGreaterThan(30);
      if (reduced) expect(after.map((frame) => frame.shift).filter((shift) => shift !== 0), 'no frame is moved').toEqual([]);
      else {
        const moved = after[0].top - before.top;
        expect(-after[0].shift / moved, 'the first frame of the new track shows its card near the old height').toBeGreaterThan(0.5);
        expect(after.at(-1).shift, 'the card has arrived').toBe(0);
      }
    });
  }

  // #517: the next track's bar starts at 0 px after each track change and widens as the track plays; its chip under
  // the timeline keeps one height all along, so nothing under the chart moves.
  test('the next track\'s chip under the timeline keeps its height as its bar widens', async ({ player, page }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    test.skip(await page.evaluate(() => document.getElementById('player-shell').dataset.layout === 'list'), 'the docked playlist has no timeline');
    const bar = () => page.evaluate(() => Number(document.querySelector('.bet-bar:not([data-phase="current"]) .bet-column')?.getAttribute('width') ?? -1));
    const chip = page.locator('#track-list > .track-row:not(#track-current)').first();
    await page.evaluate(() => window.__ear.jump(0));   // back to the start, where the next track's bar is a sliver
    await expect.poll(async () => { const width = await bar(); return width > 0 && width < 16 && await chip.isVisible() },
      { message: 'the next track\'s bar is a sliver at the start, with its chip shown' }).toBe(true);
    const before = (await chip.boundingBox()).height;   // the first chip is the next track's: the bars' order
    await expect.poll(bar, { message: 'the next track\'s bar widened', timeout: 15_000 }).toBeGreaterThan(24);
    expect(await bar(), 'the bar is still too narrow for a card inside the chart').toBeLessThan(126);
    expect((await chip.boundingBox()).height, 'the chip kept its height').toBe(before);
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

  // Issue #112: the only track there is cannot play. In the playlist the card that says "Нет готового трека" holds the
  // status and the notice whole, however many lines they take; on the timeline the card fills the room of the cards
  // (#385), so the notice reads there too (#296).
  test('the file of the only track is missing: no track ready', async ({ player, standin }) => {
    standin.ready(1).loseAudio('amber');
    player.expectError(/404/);
    await player.open();
    await player.untilShown('title', 'Нет готового трека');
    await player.untilShown('status', 'Скачиваю следующие треки…');
    await player.untilDrawn();
    await player.check('only-file-missing');
  });

  // #296: the notice names the failed track; a long name wraps in the card's room instead of running off its edges.
  test('the file of the only track, with a long title, is missing: no track ready', async ({ player, standin }) => {
    const long = TRACKS.find((track) => track.videoId === 'jasper');
    standin.catalog = [long, ...TRACKS.filter((track) => track !== long)];
    standin.ready(1).loseAudio('jasper');
    player.expectError(/404/);
    await player.open();
    await player.untilShown('title', 'Нет готового трека');
    await player.untilShown('status', 'Скачиваю следующие треки…');
    await player.untilDrawn();
    await player.check('only-long-file-missing');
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
    // The docked playlist shows them too, in one column under the cards (#382).
    await expect(page.locator('.track-screen')).toHaveCount(4);
    await expect(page.locator(`.track-screen[data-screen="${large}"]`)).toHaveAttribute('data-focus', 'true');
    await expect(page.locator('.track-screen[data-playing]'), 'both videos play').toHaveCount(2);
    const videos = page.frames().filter((frame) => frame.url().includes('/embed/'));
    expect(videos).toHaveLength(2);
    for (const video of videos) expect(await video.evaluate(() => commands), 'the video is muted').toContain('mute');
  };

  // #497: the worker log gets one line per video: how long it took to be shown in the window, or how it went.
  test('each video tells the worker how long it took to be shown', async ({ player, standin, page }, info) => {
    await show({ player, standin, page }, info, 'clip', 42);
    const videos = () => standin.otherRecords.filter((r) => r.kind === 'video');
    await expect.poll(() => videos().map((r) => r.screen + ' ' + r.ended).sort(), { message: 'a line per video' }).toEqual(['clip shown', 'live shown']);
    for (const r of videos()) {
      expect(r.v).toBe('amber');
      expect(r.at_s, 'where in the song the screens were built').toBeLessThanOrEqual(42);
      expect(r.ready_ms).toBeGreaterThanOrEqual(0);
      expect(r.playing_ms).toBeGreaterThanOrEqual(r.ready_ms);
      expect(r.end_ms, 'shown after it played').toBeGreaterThanOrEqual(r.playing_ms);
      expect(r.frame).toBe(1);
      expect(r.lines).toBeGreaterThanOrEqual(360);
    }
    // Shown once is one line: later glides and sharper streams add none.
    await page.waitForTimeout(1500);
    expect(videos()).toHaveLength(2);
  });
  test('a video the track left before it was shown says so', async ({ player, standin, page }, info) => {
    const late = { slow: 8000 };   // its stills come late, and a video waits up to 5 s for its measurement before it is shown
    standin.findMedia('amber', { ...MEDIA, clip: { ...MEDIA.clip, ...late }, live: { ...MEDIA.live, ...late } });
    await player.open();
    await player.untilHeard('amber');
    await page.evaluate(() => window.__ear.jump(42));
    await expect(page.locator('.track-screen .screen-frame')).toHaveCount(2);
    expect(await page.locator('.track-screen[data-playing]').count(), 'not shown yet').toBe(0);
    await standin.press('altx');
    await expect.poll(() => standin.otherRecords.filter((r) => r.kind === 'video').map((r) => r.screen + ' ' + r.ended).sort(),
      { message: 'a line per video that went' }).toEqual(['clip left', 'live left']);
    for (const r of standin.otherRecords.filter((r) => r.kind === 'video')) expect(r.end_ms, 'how long it had').toBeGreaterThanOrEqual(0);
  });

  // #500: the next track's video frames are made while the track before it plays, and moved into its screens at the
  // change: the frame that plays after the skip is the one that waited, not a new one, and it plays at once.
  test('the next track\'s videos wait ready and play at the change', async ({ player, standin, page }, info) => {
    test.skip(info.project.name === 'small', 'the small window shows one screen at a track\'s start, its lyrics: no clip to move into');
    standin.findMedia('amber', MEDIA);
    const own = (part, tag) => ({ ...part, id: ('basalt' + tag).padEnd(11, '0') });
    standin.findMedia('basalt', { ...MEDIA, clip: own(MEDIA.clip, 'Clip'), live: own(MEDIA.live, 'Live') });
    await player.open();
    await player.untilHeard('amber');
    await page.evaluate(() => window.__ear.jump(8));
    const waiting = page.locator('.screen-warm iframe');
    await expect(waiting, 'the next track\'s clip and live video wait').toHaveCount(2, { timeout: 15_000 });
    await expect(page.locator('.screen-warm')).not.toBeInViewport();
    const sizes = await waiting.evaluateAll((frames) => frames.map((frame) => frame.offsetWidth * devicePixelRatio));
    expect(Math.min(...sizes), 'as large as a screen\'s player, so YouTube picks a sharp stream').toBeGreaterThanOrEqual(1280);
    await page.evaluate(() => { for (const frame of document.querySelectorAll('.screen-warm iframe')) frame.dataset.waited = frame.src });
    await page.waitForTimeout(1500);   // YouTube's player is ready meanwhile
    await standin.press('altx');
    await player.untilHeard('basalt');
    const clip = page.locator('.track-screen[data-screen="clip"] iframe');
    await expect(clip, 'the clip is the frame that waited').toHaveAttribute('data-waited', /video\?v=basaltClip0&start=0/);
    await expect(page.locator('.track-screen[data-screen="clip"][data-playing]'), 'and it plays within a second').toHaveCount(1, { timeout: 1000 });
    await expect(waiting).toHaveCount(0);
    const embed = page.frames().find((frame) => frame.url().includes('/embed/basaltClip0'));
    const commands = await embed.evaluate(() => commands.map((c) => c.func ?? c));
    expect(commands.indexOf('pauseVideo'), 'it waited paused').toBeGreaterThanOrEqual(0);
    expect(commands.lastIndexOf('playVideo'), 'then played').toBeGreaterThan(commands.indexOf('pauseVideo'));
    expect(commands, 'muted').toContain('mute');
  });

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

  // The owner 2026-12-31: a video never shows black bars, whatever its shape and wherever its file has bars. Read from
  // the picture: no edge of a video's screen is black, for the video and for its still, settled and half-way a glide.
  // The stills come late here: a video waits for its measurement before it is shown. Without stills it counts as 16:9.
  for (const [name, video] of [...Object.keys(SHAPES).map((shape) => [shape, { shape, slow: 2500 }]), ['without stills', { stills: false }]]) {
    test('no black bars: ' + name, async ({ player, standin, page }, info) => {
      if (video.stills === false) player.expectError(/Failed to load resource.* 404/);
      const media = { ...MEDIA, clip: { ...MEDIA.clip, ...video }, live: { ...MEDIA.live, ...video } };
      await show({ player, standin, page }, info, 'live', 83, media);
      await page.addStyleTag({ content: `.screen-label,.screen-caption{visibility:hidden!important}.track-screen{outline:0!important;border-radius:0!important}
        .screen-body{opacity:1!important}` });
      const blackEdges = async (what) => {
        const found = [];
        for (const name of ['clip', 'live']) {
          const picture = (await page.locator(`.track-screen[data-screen="${name}"]`).screenshot()).toString('base64');
          found.push(...await page.evaluate(async ([data, name]) => {
            const image = new Image(); image.src = 'data:image/png;base64,' + data; await image.decode();
            const canvas = document.createElement('canvas'), w = canvas.width = image.width, h = canvas.height = image.height;
            const context = canvas.getContext('2d'); context.drawImage(image, 0, 0);
            const { data: px } = context.getImageData(0, 0, w, h), black = (x, y) => Math.max(...px.slice((y * w + x) * 4, (y * w + x) * 4 + 3)) <= 16;
            const share = (n, at) => Array.from({ length: n }, (_, i) => black(...at(i))).filter(Boolean).length / n;
            // 2 px in from the edge: the screen's own edge may fall between two pixels of the picture.
            return Object.entries({ top: share(w, (i) => [i, 2]), bottom: share(w, (i) => [i, h - 3]), left: share(h, (i) => [2, i]), right: share(h, (i) => [w - 3, i]) })
              .filter(([, dark]) => dark > 0.5).map(([side]) => name + ' ' + side);
          }, [picture, name]));
        }
        expect(found, what).toEqual([]);
      };
      const settled = () => page.evaluate(() => Promise.all(document.querySelector('#track-screens').getAnimations({ subtree: true }).map((a) => a.finished)));
      await settled();
      await blackEdges('the videos');
      // Half-way a glide: the next slot makes the clip large and the live video small.
      await page.evaluate(() => {
        const real = Element.prototype.animate;
        Element.prototype.animate = function (...args) {
          const made = real.apply(this, args);
          if (this.closest('#track-screens')) { made.pause(); made.currentTime = args[1].duration / 2 }
          return made;
        };
      });
      // Held there, or the card would grow narrower under the frozen glide.
      await player.holdAt(84.5);
      await expect(page.locator('.track-screen[data-screen="clip"]')).toHaveAttribute('data-focus', 'true');
      await blackEdges('the videos half-way a glide');
      await page.addStyleTag({ content: '.screen-frame{visibility:hidden!important}' });
      await blackEdges('the still pictures half-way a glide');
      await page.evaluate(() => document.querySelector('#track-screens').getAnimations({ subtree: true }).forEach((a) => a.finish()));
      await blackEdges('the still pictures');
    });
  }

  // The owner 2026-12-31: no pixelated media. What is drawn is measured against its source by the claim of check() and
  // of layout.spec.mjs; here are the sources that are poor, late or unknown.
  const drawnNow = async ({ player, standin, page }) => { await player.settle(); return measureDrawn(page, standin) };
  const settled = (page) => page.evaluate(() => Promise.all(document.querySelector('#track-screens').getAnimations({ subtree: true }).map((a) => a.finished)));
  const screenOf = (page, name) => page.locator(`.track-screen[data-screen="${name}"]`);

  test('an old video of 240 lines is shown in its own size', async ({ player, standin, page }, info) => {
    test.setTimeout(60_000);
    player.expectError(/Failed to load resource.* 404/);
    const old = { shape: 'old', lines: 240, quality: 'small' };
    standin.findMedia('amber', { ...MEDIA, clip: { ...MEDIA.clip, ...old }, live: { ...MEDIA.live, ...old } });
    await player.open();
    await player.untilHeard('amber');
    await page.evaluate(() => window.__ear.jump(37));
    await expect(screenOf(page, 'clip')).toHaveAttribute('data-focus', 'true');
    await expect(screenOf(page, 'clip').locator('.screen-poster'), 'its still, before the video plays').toBeVisible();
    await settled(page);
    expect(stretched(await drawnNow({ player, standin, page }))).toBeUndefined();
    await expect(screenOf(page, 'clip'), 'it never gets sharper and is shown all the same').toHaveAttribute('data-playing', /.*/, { timeout: 15_000 });
    await settled(page);
    const drawn = await drawnNow({ player, standin, page }), box = await screenOf(page, 'clip').boundingBox();
    expect(stretched(drawn)).toBeUndefined();
    expect(box.width, 'close to its own 320×240').toBeGreaterThan(290);
    expect(box.height).toBeLessThanOrEqual(240);
    expect(drawn.some((each) => each.video === MEDIA.clip.id)).toBe(true);
  });

  test('a video waits until its stream is sharp, and gives way to the still when it drops', async ({ player, standin, page }) => {
    test.setTimeout(60_000);
    const quality = [[0, 'tiny'], [2500, 'hd1080'], [6000, 'tiny'], [9000, 'medium']];
    standin.findMedia('amber', { ...MEDIA, clip: { ...MEDIA.clip, quality } });
    await player.open();
    await player.untilHeard('amber');
    await page.evaluate(() => window.__ear.jump(37));
    const clip = screenOf(page, 'clip'), frame = () => page.frames().find((each) => each.url().includes('/embed/' + MEDIA.clip.id));
    await expect.poll(() => frame()?.evaluate(() => window.quality)).toBe('tiny');
    await expect(screenOf(page, 'live')).toHaveAttribute('data-playing', /.*/);
    expect(await frame().evaluate(() => window.quality)).toBe('tiny');
    await expect(clip, 'too low for its screen: the sharp still stays').not.toHaveAttribute('data-playing', /.*/);
    await expect(clip.locator('.screen-poster')).toBeVisible();
    await expect(clip).toHaveAttribute('data-playing', /.*/);
    expect(await frame().evaluate(() => window.quality)).toBe('hd1080');
    await expect(clip, 'the stream dropped').not.toHaveAttribute('data-playing', /.*/, { timeout: 10_000 });
    await expect(clip.locator('.screen-poster')).toBeVisible();
    for (let i = 0; i < 12; i++) {   // on the way as well
      expect(stretched(await drawnNow({ player, standin, page }))).toBeUndefined();
      await page.waitForTimeout(250);
    }
  });

  test('a video that never names its quality is shown as one of 360 lines', async ({ player, standin, page }) => {
    test.setTimeout(60_000);
    standin.findMedia('amber', { ...MEDIA, clip: { ...MEDIA.clip, quality: null } });
    await player.open();
    await player.untilHeard('amber');
    await page.evaluate(() => window.__ear.jump(37));
    await expect(screenOf(page, 'clip')).toHaveAttribute('data-playing', /.*/, { timeout: 15_000 });
    await settled(page);
    const box = await screenOf(page, 'clip').boundingBox();
    expect(box.width).toBeLessThanOrEqual(640);
    expect(box.height).toBeLessThanOrEqual(360);
  });

  test('YouTube is asked for a sharp stream: its player is large and stays so', async ({ player, standin, page }, info) => {
    await show({ player, standin, page }, info, 'clip', 45);
    const sizes = async () => (await drawnNow({ player, standin, page })).filter((each) => each.video).map((each) => [each.video, each.laidOut]).sort();
    await settled(page);
    const before = await sizes();
    expect(before).toHaveLength(2);
    for (const [, width] of before) expect(width).toBeGreaterThanOrEqual(1280);
    await expect(screenOf(page, 'clip'), 'the next screen is large').toHaveAttribute('data-focus', 'false');
    await settled(page);
    expect(await sizes(), 'a change of the large screen does not resize it').toEqual(before);
  });

  // A small wide cover without a large file: the docked playlist cuts it to 4:3, and must not stretch it for that.
  for (const size of [[320, 180], [400, 225], [120, 90]]) {
    test('a cover of ' + size.join('×') + ' is not stretched', async ({ player, standin, page }) => {
      standin.largeCovers = false; standin.coverSize = size;
      player.expectError(/Failed to load resource.* 404/);
      await player.open();
      await player.untilHeard('amber');
      if (!await page.locator('#track-current-artwork').isVisible()) return;
      await expect.poll(() => page.locator('#track-current-artwork img').first().evaluate((img) => img.naturalWidth)).toBe(size[0]);
      expect(stretched(await drawnNow({ player, standin, page }))).toBeUndefined();
    });
  }

  test('a cover without a large file falls back to the one the worker names', async ({ player, standin, page }) => {
    standin.largeCovers = false;
    player.expectError(/Failed to load resource.* 404/);
    await player.open();
    await player.untilHeard('amber');
    const cover = page.locator('#track-current-artwork img').first();
    if (!await page.locator('#track-current-artwork').isVisible()) return;   // the small window has no room for a cover
    await expect(cover).toHaveAttribute('src', /hqdefault/);
    expect(stretched(await drawnNow({ player, standin, page }))).toBeUndefined();
  });

  test('a Genius note is large while its line is sung', async ({ player, standin, page }, info) => {
    await show({ player, standin, page }, info, 'genius', 64);
    await player.check('media-genius', { hold: 64 });
  });

  test('a Genius note longer than its screen ends with an ellipsis', async ({ player, standin, page }, info) => {
    const ru = 'Поезд идёт на север, и каждая остановка кажется домом, пока он снова не трогается. '.repeat(14).trim();
    const notes = MEDIA.genius.notes.map((note) => ({ ...note, ru }));
    await show({ player, standin, page }, info, 'genius', 64, { ...MEDIA, genius: { ...MEDIA.genius, notes } });
    {
      // Measured once the screens have glided into their places (0.6 s).
      await page.evaluate(() => Promise.all(document.querySelector('#track-screens').getAnimations({ subtree: true }).map((a) => a.finished)));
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

// A low window has room for one screen: a video whose stream would leave most of it empty keeps its sharp still, and the
// card does not go back and forth between the video and a text.
test.describe('one screen', () => {
  test.use({ viewport: { width: 1700, height: 480 } });
  test('a video of 360 lines keeps its still and its player', async ({ player, standin, page }) => {
    test.setTimeout(60_000);
    // A silent stretch and no notes: only the video has the turn.
    const lyrics = { ...MEDIA.lyrics, lines: MEDIA.lyrics.lines.slice(-1) };
    standin.findMedia('amber', { ...MEDIA, live: null, genius: null, lyrics, clip: { ...MEDIA.clip, quality: 'medium' } });
    await player.open();
    await player.untilHeard('amber');
    await page.evaluate(() => window.__ear.jump(12));
    await expect(page.locator('.track-screen')).toHaveCount(1);
    await expect(page.locator('.screen-frame')).toHaveCount(1);
    await page.evaluate(() => { window.focuses = []; document.querySelector('.screen-frame').dataset.kept = '';
      setInterval(() => window.focuses.push([...document.querySelectorAll('.track-screen')].map((s) => s.dataset.screen).join() + (document.querySelector('.screen-frame[data-kept]') ? '' : ' anew')), 20) });
    await page.waitForTimeout(12_000);
    expect(await page.evaluate(() => [...new Set(window.focuses)])).toEqual(['clip']);
    await expect(page.locator('.screen-poster')).toBeVisible();
    expect(stretched(await measureDrawn(page, standin))).toBeUndefined();
  });
});

// A display with two pixels for every CSS pixel needs sources twice as large (#408).
test.describe('a dense display', () => {
  test.use({ deviceScaleFactor: 2 });
  for (const [large, at] of [['clip', 42], ['live', 76], ['lyrics', 4]]) {
    test('nothing is stretched while the ' + large + ' screen is large', async ({ player, standin, page }) => {
      standin.findMedia('amber', MEDIA);
      await player.open();
      await player.untilHeard('amber');
      await page.evaluate((seconds) => window.__ear.jump(seconds), at);
      await expect(page.locator(`.track-screen[data-screen="${large}"]`)).toHaveAttribute('data-focus', 'true');
      await expect(page.locator('.track-screen[data-playing]')).toHaveCount(2);
      await page.evaluate(() => Promise.all(document.querySelector('#track-screens').getAnimations({ subtree: true }).map((a) => a.finished)));
      await player.settle();
      const drawn = await measureDrawn(page, standin);
      expect(drawn.filter((each) => each.video)).toHaveLength(2);
      expect(stretched(drawn)).toBeUndefined();
    });
  }
  // An upright video with only the usual still: too small for a screen here, but the video itself is sharp.
  test('a video with a poor still is shown once it plays', async ({ player, standin, page }) => {
    player.expectError(/Failed to load resource.* 404/);
    standin.findMedia('amber', { ...MEDIA, clip: { ...MEDIA.clip, shape: 'upright', stills: false } });
    await player.open();
    await player.untilHeard('amber');
    await page.evaluate(() => window.__ear.jump(37));
    const clip = page.locator('.track-screen[data-screen="clip"]');
    await expect(clip).toHaveAttribute('data-playing', /.*/, { timeout: 10_000 });
    await page.waitForTimeout(1500);
    await expect(clip, 'and stays').toHaveAttribute('data-playing', /.*/);
    await player.settle();
    expect(stretched(await measureDrawn(page, standin))).toBeUndefined();
    expect((await clip.boundingBox()).width, 'at a size its stream can fill').toBeGreaterThan(200);
  });
  // Neither the still nor the stream can fill the smallest screen: the video leaves, once and for all.
  test('a video that is poor in every way leaves its room to the others', async ({ player, standin, page }) => {
    test.setTimeout(60_000);
    player.expectError(/Failed to load resource.* 404/);
    standin.findMedia('amber', { ...MEDIA, clip: { ...MEDIA.clip, shape: 'upright', stills: false, quality: 'tiny' } });
    await player.open();
    await player.untilHeard('amber');
    await page.evaluate(() => window.__ear.jump(37));
    await expect(page.locator('.track-screen')).toHaveCount(4);
    await expect(page.locator('.track-screen')).toHaveCount(3, { timeout: 15_000 });
    await page.waitForTimeout(2000);
    await expect(page.locator('.track-screen')).toHaveCount(3);
    expect(stretched(await measureDrawn(page, standin))).toBeUndefined();
  });
  test('nothing is stretched while a track without media plays', async ({ player, standin, page }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.settle();
    expect(stretched(await measureDrawn(page, standin))).toBeUndefined();
  });
});

// The card's background is the track's own cover (#264): its grey text (#aaa) stays readable on the brightest covers,
// wherever in the card it stands. A cover whose host refuses CORS cannot be read, and is darkened by a filter drawn into
// its copy (#491): both are a canvas drawn once, with no CSS filter.
for (const [fill, readable] of [...['#ffffff', '#ffff00', '#00ffff', '#ff2020', '#2040ff', 'spots'].map((fill) => [fill, true]),
  ['#ffffff', false], ['spots', false]]) {
  test('the card text is readable over a cover of ' + fill + (readable ? '' : ' that cannot be read'), async ({ player, standin, page }) => {
    standin.coverFill = fill;
    if (!readable) { standin.coversReadable = false; player.expectError(/Failed to load resource.* 404/) }
    await player.open();
    await player.untilHeard('amber');
    await expect(page.locator('#track-ambient')).toHaveAttribute('data-cover', 'shown');
    await expect(page.locator('.track-ambient-image')).toHaveCSS('opacity', '0.9');
    expect(await page.locator('.track-ambient-image').evaluate((el) => [el.tagName, getComputedStyle(el).filter]), 'a copy drawn once').toEqual(['CANVAS', 'none']);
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
    await player.untilShown('status', 'Жду трек…');
    await page.clock.fastForward('03:30');
    await player.untilShown('status', 'Жду трек · 3 мин');
    await player.untilDrawn();
    await player.untilSilentFor(1);
    await player.check('first-track-waiting-minutes');
  });

  test('the worker has nothing ready: the queue is empty', async ({ player, standin }) => {
    standin.ready(0);
    await player.open();
    await player.untilShown('title', 'Нет готового трека');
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
    await player.untilShown('buffer', 'Дальше');
    standin.holdNext();
    await standin.press('altx');
    await player.untilHeard('basalt');
    await standin.press('altx');
    await player.untilHeard('cinder');
    const left = Date.now();
    await standin.press('altx');
    await player.untilShown('status', 'Следующий трек ещё не готов');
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
    await player.untilShown('buffer', 'Сейчас играет');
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
    await player.untilShown('buffer', 'Сейчас играет');
    standin.holdNext();
    await standin.press('altx');
    await player.untilShown('status', 'Следующий трек ещё не готов');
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
    await player.untilShown('buffer', 'Сейчас играет');
    standin.holdNext();
    await standin.press('altx');
    await player.untilShown('status', 'Следующий трек ещё не готов');
    await standin.press('pausetoggle');
    await player.untilShown('status', 'Экстренная пауза · Можно продолжить');
    await player.untilSilentFor(2);
    await player.untilDrawn();
    await player.check('paused-while-waiting');

    // Resume asks the worker for the next track: the skipped one is not heard again.
    await standin.press('pausetoggle');
    await player.untilShown('status', 'Жду трек…');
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

  // Issue #113: late in a track the playlist card has slid nearly out, and the reason for the silence still shows.
  test('the listener pauses late in a track', async ({ player, standin }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await player.holdAt(150);
    await standin.press('pause');
    await player.untilSilentFor(1);
    await player.untilShown('status', 'Экстренная пауза · Можно продолжить');
    await player.check('paused-late');
  });

  // Issue #268: in its last seconds the card is compact, under 140 px wide; the status takes its width and stays whole.
  test('the listener pauses in the last seconds of a track', async ({ player, standin }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await player.holdAt(172);
    await standin.press('pause');
    await player.untilSilentFor(1);
    await player.untilShown('status', 'Экстренная пауза · Можно продолжить');
    await player.check('paused-last-seconds');
  });

  // Issue #268: whatever size the timeline gives the current card, from statusRoom up, the longest statuses the player
  // writes (in either language) read whole, without a word broken across lines. The player redraws its card while it
  // is paused, so each size is set again until the card has it.
  test('the status reads in a current card of every size', async ({ player, standin }) => {
    await player.open();
    await player.untilHeard('amber');
    await player.untilDrawn();
    await player.holdAt(120);
    await standin.press('pause');
    await player.untilSilentFor(1);
    await player.untilShown('status', 'Экстренная пауза · Можно продолжить');
    if ((await player.facts()).shows.layout === 'list') return;
    const unread = [];
    for (const said of LONG_STATUSES) for (const [width, height] of CARD_SIZES) {
      let status;
      for (let tries = 0; ; tries++) {
        const held = await player.page.evaluate(async ([width, height, said]) => {
          const card = document.getElementById('track-current');
          card.style.setProperty('width', width + 'px', 'important');
          card.style.setProperty('height', height + 'px', 'important');
          card.dataset.compact = String(width < 140);
          document.getElementById('status').textContent = said;
          await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
          const box = card.getBoundingClientRect();
          return Math.round(box.width) === width && Math.round(box.height) === height && card.dataset.compact === String(width < 140);
        }, [width, height, said]);
        status = (await player.facts()).shows.status;
        const still = await player.page.evaluate(([width, height]) => {
          const box = document.getElementById('track-current').getBoundingClientRect();
          return Math.round(box.width) === width && Math.round(box.height) === height;
        }, [width, height]);
        if (held && still && status.text === said) break;
        expect(tries, `the card keeps ${width}×${height} long enough to be read`).toBeLessThan(20);
      }
      if (status.seen !== 'yes') unread.push(`"${said}" at ${width}×${height}: ${status.seen === 'cut' ? 'cut off' : 'not visible'}`);
    }
    expect(unread, 'the status reads in every card').toEqual([]);
  });

  // Issue #113: a long title wraps to two rows and pushes the status down; the card still stops where the status ends.
  test('the listener pauses late in a track with a long title', async ({ player, standin }) => {
    const long = TRACKS.find((track) => track.videoId === 'ivory');
    standin.catalog = [long, ...TRACKS.filter((track) => track !== long)];
    await player.open();
    await player.untilHeard('ivory');
    await player.untilDrawn();
    await player.holdAt(150);
    await standin.press('pause');
    await player.untilSilentFor(1);
    await player.untilShown('status', 'Экстренная пауза · Можно продолжить');
    await player.check('paused-late-long-title');
  });

  // The same with a name the clamp shortens, which is one row (#112): the floor is the clock row under it.
  test('the listener pauses late in a track with a long artist', async ({ player, standin }) => {
    const long = TRACKS.find((track) => track.videoId === 'kestrel');
    standin.catalog = [long, ...TRACKS.filter((track) => track !== long)];
    await player.open();
    await player.untilHeard('kestrel');
    await player.untilDrawn();
    await player.holdAt(170);
    await standin.press('pause');
    await player.untilSilentFor(1);
    await player.untilShown('status', 'Экстренная пауза · Можно продолжить');
    await player.check('paused-late-long-artist');
  });

  test('the listener pauses the only track there is', async ({ player, standin }) => {
    standin.ready(1);
    await player.open();
    await player.untilHeard('amber');
    await player.untilShown('buffer', 'Сейчас играет');
    await player.holdAt(42);
    await standin.press('pausetoggle');
    await player.untilSilent();
    await player.untilShown('status', 'Экстренная пауза · Можно продолжить');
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
