// Nothing in the window is drawn larger than its source (#408; the owner, 2026-12-31: "no pixelated media"). One claim,
// judged in every state (truth.mjs) and at every size (layout.mjs): each picture and each playing video is measured in
// the pixels of the screen, which are more than CSS pixels on a dense display, against the pixels its source has.
import { SHAPES } from './standin.mjs';

// Runs in the page: every picture as it is painted (object-fit), and every video's frame. The current card's background
// is a cover blurred on purpose until no pixel of it can be seen: it is judged by its blur (states.spec.mjs).
export function readDrawn() {
  const drawn = [];
  for (const el of document.querySelectorAll('img, iframe')) {
    if (el.closest('#track-ambient') || !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
    const box = el.getBoundingClientRect(), what = el.className || el.parentElement.id || el.parentElement.className;
    if (box.width < 1 || box.height < 1) continue;
    const width = box.width * devicePixelRatio, height = box.height * devicePixelRatio;
    if (el.tagName === 'IFRAME') {
      drawn.push({ what, video: new URL(el.src).searchParams.get('v'), width, height, laidOut: el.offsetWidth * devicePixelRatio });
      continue;
    }
    if (!el.naturalWidth) continue;
    const fit = getComputedStyle(el).objectFit, scales = [width / el.naturalWidth, height / el.naturalHeight];
    const scale = fit === 'none' ? devicePixelRatio : fit === 'scale-down' ? Math.min(devicePixelRatio, ...scales)
      : fit === 'contain' ? Math.min(...scales) : Math.max(...scales);
    drawn.push({ what, src: el.src, source: el.naturalWidth, scale });
  }
  return drawn;
}

const LINES = { tiny: 144, small: 240, medium: 360, large: 480, hd720: 720, hd1080: 1080, hd1440: 1440 };

// What is drawn, the videos with the stream that YouTube's stand-in sends right now.
export async function measureDrawn(page, standin) {
  const drawn = await page.evaluate(readDrawn);
  for (const each of drawn) {
    if (!each.video) continue;
    const player = page.frames().find((frame) => frame.url().includes('/embed/' + each.video));
    const quality = await player?.evaluate(() => window.quality).catch(() => null);
    const [w, h] = SHAPES[standin.video(each.video)?.shape ?? 'wide'], lines = LINES[quality] ?? 0;
    // The file of a 16:9 video has 16/9 of its lines in width; a wider one keeps that width, others keep their lines.
    each.quality = quality; each.source = w >= h ? Math.min(lines * 16 / 9, lines * w / h) : Math.min(lines, lines * 16 / 9 * w / h);
    each.scale = Math.min(each.width, each.height * w / h) / each.source;   // the file is fitted into its frame
  }
  return drawn;
}

export const SHARP_CLAIM = 'no picture or video is drawn larger than its source';
export function stretched(drawn) {
  const worst = drawn.filter((each) => each.scale > 1.01);
  if (worst.length) return worst.map((each) => `${each.what} (${each.src ?? each.video + ' in ' + each.quality}) is drawn ${each.scale.toFixed(2)} times larger than its source, ${Math.round(each.source)} px wide`).join('; ');
}
