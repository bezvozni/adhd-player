// How well the window uses its room (issue #378). The owner, 2026-12-31: the window should keep getting better at
// every size: less empty space, nothing laid over anything else, nothing cut off. readLayout() runs in the page and
// measures only what can be seen; LAYOUT_CLAIMS judge those measures against the limits below. layout.spec.mjs
// judges them in several states at a sweep of window sizes.

// The limits in one place. A fix that makes the window better tightens its limit in the same change, so the
// window can only get better.
export const LIMITS = {
  // The largest empty rectangle may cover at most this share of the window. Every text, picture, video and bar
  // keeps MARGIN px of breathing room around it, which does not count as empty.
  empty: 0.12,
  margin: 12,
  // Two texts lay over each other when their boxes share more than this many px in both directions.
  overlap: 2,
  // A playing video may leave at most this share of its screen uncovered (#376, fixed by #380).
  bars: 0.02,
  // A picture may be painted at most this many screen pixels per pixel of its own (#407): above it, it looks
  // blurred or blocky. Pictures smaller than `icon` px are icons and are left out.
  zoom: 1.15,
  icon: 24,
};

// Runs in the page. `limits` is LIMITS (a function sent to the page cannot see this module).
export function readLayout(limits) {
  const W = innerWidth, H = innerHeight;
  // Decoration under the content: the cover drawn as the current card's background (#264) colours the card but
  // shows nothing to read, so it does not fill the room.
  const DECOR = '#track-ambient';
  const shown = (el) => el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) && !el.closest(DECOR);
  const cut = (a, b) => {
    const left = Math.max(a.left, b.left), top = Math.max(a.top, b.top), right = Math.min(a.right, b.right), bottom = Math.min(a.bottom, b.bottom);
    return right > left && bottom > top ? { left, top, right, bottom } : null;
  };
  // What of a box can be seen: its part inside the window and inside every ancestor that clips.
  const frames = new Map();
  const clipOf = (el) => {
    if (!el || el === document.documentElement) return { left: 0, top: 0, right: W, bottom: H };
    if (frames.has(el)) return frames.get(el);
    let frame = clipOf(el.parentElement);
    const style = getComputedStyle(el);
    if (frame && (style.overflowX !== 'visible' || style.overflowY !== 'visible')) frame = cut(frame, el.getBoundingClientRect());
    frames.set(el, frame);
    return frame;
  };
  const visible = (rect, el) => { const frame = clipOf(el); return frame ? cut(rect, frame) : null };
  const plain = (r) => ({ left: Math.round(r.left), top: Math.round(r.top), right: Math.round(r.right), bottom: Math.round(r.bottom) });

  // 1. What fills the window: every line of text, every picture as it is painted (object-fit), every video frame,
  // every drawn shape of the charts, every bar.
  const ink = [], texts = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const el = node.parentElement;
    if (!node.textContent.trim() || !el || el.closest('script,style,svg,title') || !shown(el)) continue;
    const range = document.createRange(); range.selectNodeContents(node);
    for (const rect of range.getClientRects()) {
      if (rect.width < 1 || rect.height < 1) continue;
      const seen = visible(rect, el);
      if (seen) { ink.push(seen); texts.push({ el, rect, seen, text: node.textContent.trim() }) }
    }
  }
  // How large a picture is painted (object-fit), and how many CSS px each of its own pixels takes.
  const paint = (img) => {
    const box = img.getBoundingClientRect(), fit = getComputedStyle(img).objectFit;
    const nw = img.naturalWidth, nh = img.naturalHeight;
    if (!nw || !nh) return { rect: box, scale: 0 };
    if (fit === 'fill') return { rect: box, scale: Math.max(box.width / nw, box.height / nh) };
    if (fit === 'cover') return { rect: box, scale: Math.max(box.width / nw, box.height / nh) };
    let scale = Math.min(box.width / nw, box.height / nh);
    if (fit === 'none') scale = 1; else if (fit === 'scale-down') scale = Math.min(scale, 1);
    const w = nw * scale, h = nh * scale;
    const left = box.left + (box.width - w) / 2, top = box.top + (box.height - h) / 2;
    return { rect: { left, top, right: left + w, bottom: top + h }, scale };
  };
  const painted = (img) => paint(img).rect;
  for (const el of document.querySelectorAll('img, video, iframe, canvas')) {
    if (!shown(el)) continue;
    const seen = visible(el.tagName === 'IMG' ? painted(el) : el.getBoundingClientRect(), el);
    if (seen) ink.push(seen);
  }
  for (const el of document.querySelectorAll('svg :is(rect, line, path, circle, polyline, polygon, text)')) {
    if (!shown(el)) continue;
    const style = getComputedStyle(el);
    if ((style.fill === 'none' || style.fillOpacity === '0') && (style.stroke === 'none' || style.strokeWidth === '0px')) continue;
    const seen = visible(el.getBoundingClientRect(), el);
    if (seen && (seen.right - seen.left >= 1 || seen.bottom - seen.top >= 1)) ink.push(seen);
  }
  const page = getComputedStyle(document.body).backgroundColor;
  for (const el of document.body.querySelectorAll('*')) {
    // A bar: a coloured strip at most 12 px thin (the playback line, the progress, the volume scale, the bars of the
    // algorithm panel). A coloured area larger than that is a card or a panel, and a card is filled by what is in it.
    const box = el.getBoundingClientRect();
    if (Math.min(box.width, box.height) > 12 || box.width < 1 || box.height < 1) continue;
    const bg = getComputedStyle(el).backgroundColor;
    if (bg === page || /rgba\(.*, 0\)$/.test(bg) || bg === 'transparent' || !shown(el)) continue;
    const seen = visible(box, el);
    if (seen) ink.push(seen);
  }

  // 2. The largest empty rectangle: a grid of 4 px cells, each full when a box (with its margin) touches it, and the
  // largest rectangle of empty cells (the histogram method, one pass per row).
  const CELL = 4, cols = Math.ceil(W / CELL), rows = Math.ceil(H / CELL), full = new Uint8Array(cols * rows);
  for (const r of ink) {
    const c0 = Math.max(0, Math.floor((r.left - limits.margin) / CELL)), c1 = Math.min(cols - 1, Math.ceil((r.right + limits.margin) / CELL) - 1);
    const r0 = Math.max(0, Math.floor((r.top - limits.margin) / CELL)), r1 = Math.min(rows - 1, Math.ceil((r.bottom + limits.margin) / CELL) - 1);
    for (let y = r0; y <= r1; y++) full.fill(1, y * cols + c0, y * cols + c1 + 1);
  }
  const heights = new Int32Array(cols);
  let best = { area: 0 };
  for (let y = 0; y < rows; y++) {
    for (let x = 0; x < cols; x++) heights[x] = full[y * cols + x] ? 0 : heights[x] + 1;
    const stack = [];
    for (let x = 0; x <= cols; x++) {
      const h = x < cols ? heights[x] : 0;
      let start = x;
      while (stack.length && stack.at(-1)[1] >= h) {
        const [at, height] = stack.pop();
        if (height * (x - at) > best.area) best = { area: height * (x - at), left: at, right: x, top: y + 1 - height, bottom: y + 1 };
        start = at;
      }
      stack.push([start, h]);
    }
  }
  const emptyCells = full.reduce((n, v) => n + (v ? 0 : 1), 0);
  const empty = best.area ? {
    share: (best.area * CELL * CELL) / (cols * rows * CELL * CELL),
    box: { left: best.left * CELL, top: best.top * CELL, right: Math.min(W, best.right * CELL), bottom: Math.min(H, best.bottom * CELL) },
    total: emptyCells / (cols * rows),
  } : { share: 0, box: null, total: 0 };

  // 3. Texts laid over each other: two lines of different elements whose visible parts share a box larger than the
  // limit in both directions. Lines of one element are one text.
  const overlaps = [];
  for (let i = 0; i < texts.length && overlaps.length < 10; i++) {
    for (let j = i + 1; j < texts.length; j++) {
      const a = texts[i], b = texts[j];
      if (a.el === b.el || a.el.contains(b.el) || b.el.contains(a.el)) continue;
      const both = cut(a.seen, b.seen);   // glyph boxes: lines set tighter than their font would count, none are today
      if (both && both.right - both.left > limits.overlap && both.bottom - both.top > limits.overlap) {
        overlaps.push({ a: a.text.slice(0, 60), b: b.text.slice(0, 60), box: plain(both) });
        break;
      }
    }
  }

  // 4. Texts cut off: a line whose visible part is smaller than the line, unless the cut ends with an ellipsis (a
  // text-overflow: ellipsis or a line clamp on the way up says the text goes on).
  const shortened = (el) => {
    for (let up = el; up && up !== document.body; up = up.parentElement) {
      const style = getComputedStyle(up);
      if (style.textOverflow === 'ellipsis' && style.whiteSpace === 'nowrap') return true;
      if (style.getPropertyValue('-webkit-line-clamp') !== 'none' && style.getPropertyValue('-webkit-box-orient') === 'vertical') return true;
    }
    return false;
  };
  const cuts = [];
  for (const t of texts) {
    const lost = (t.rect.right - t.rect.left) - (t.seen.right - t.seen.left) > 1.5 || (t.rect.bottom - t.rect.top) - (t.seen.bottom - t.seen.top) > 1.5;
    if (lost && !shortened(t.el) && !cuts.some((c) => c.text === t.text)) cuts.push({ text: t.text.slice(0, 80), box: plain(t.seen), panel: !!t.el.closest('#algo-panel') });
  }
  // A text that is laid out but wholly outside what can be seen is gone, not cut: the window decides what to show.

  // 5. Black bars of a video (#376): what of a playing video's screen its frame leaves uncovered, where the dimmed
  // poster shows around the picture. Since #380 a frame covers its screen and is cut at the edges; bars inside a
  // video's own picture are pushed out by the page itself (ui/track-screens.js barsOf, coverBox), which reads the
  // picture: from outside the frame they cannot be seen.
  const bars = [];
  const area = (r) => (r ? (r.right - r.left) * (r.bottom - r.top) : 0);
  for (const room of document.querySelectorAll('.track-screen')) {
    const frame = room.querySelector('iframe');
    if (!frame || !shown(frame)) continue;
    const screenSeen = visible(room.getBoundingClientRect(), room), frameSeen = visible(frame.getBoundingClientRect(), frame);
    if (!screenSeen || area(screenSeen) < 1) continue;
    const share = 1 - area(frameSeen && cut(frameSeen, screenSeen)) / area(screenSeen);
    bars.push({ screen: room.dataset.screen ?? 'video', focus: room.dataset.focus === 'true', share, box: plain(screenSeen) });
  }
  // 6. Pictures shown larger than their detail (#407): the screen pixels each pixel of a picture takes, at this
  // screen's density. The cover under the current card (DECOR) and a still under a playing video are blurred on
  // purpose. A video's own quality cannot be read from outside its frame (and the stand-in's videos have none).
  const blurred = [];
  const density = devicePixelRatio || 1;
  for (const img of document.querySelectorAll('img')) {
    if (!shown(img) || !img.complete || !img.naturalWidth) continue;
    const { rect, scale } = paint(img), seen = visible(rect, img);
    if (!seen || seen.right - seen.left < limits.icon || seen.bottom - seen.top < limits.icon) continue;
    // A picture blurred on purpose (a screen's still under its playing video) shows no detail to lose.
    if (/blur\(/.test(getComputedStyle(img).filter)) continue;
    const zoom = scale * density;
    if (zoom > limits.zoom) {
      const where = img.closest('[id]');
      blurred.push({ picture: (where ? '#' + where.id : 'a picture'), natural: `${img.naturalWidth}×${img.naturalHeight}`,
        zoom: Math.round(zoom * 100) / 100, box: plain(seen) });
    }
  }

  // Where the parts of the window are, so that a known weak spot can be told from a new one (layout.spec.mjs KNOWN).
  const regionOf = (id) => { const el = document.getElementById(id); return el && shown(el) ? plain(el.getBoundingClientRect()) : null };
  const regions = { algo: regionOf('algo-panel'), chart: regionOf('bet-chart') };   // #track-list has no height: its cards are placed absolutely

  return {
    size: { width: W, height: H, screen: { width: screen.width, height: screen.height } },
    layout: document.getElementById('player-shell')?.dataset.layout ?? 'timeline',
    empty: { ...empty, box: empty.box && plain(empty.box) },
    overlaps, cut: cuts, bars, blurred, regions, density,
    overflow: { x: document.documentElement.scrollWidth - W, y: document.documentElement.scrollHeight - H },
  };
}

const pct = (share) => (100 * share).toFixed(1) + '%';
const at = (box) => `${box.right - box.left}×${box.bottom - box.top} px at (${box.left}, ${box.top})`;

export const LAYOUT_CLAIMS = {
  'the window has no large empty area': ({ empty }) => {
    if (empty.share > LIMITS.empty) return `an empty area of ${at(empty.box)} covers ${pct(empty.share)} of the window, more than ${pct(LIMITS.empty)}`;
  },
  'no text lies over another text': ({ overlaps }) => {
    if (overlaps.length) return overlaps.slice(0, 3).map((o) => `"${o.a}" lies over "${o.b}" (${at(o.box)})`).join('; ');
  },
  'no text is cut off without an ellipsis': ({ cut }) => {
    if (cut.length) return cut.slice(0, 4).map((c) => `"${c.text}"`).join(', ') + (cut.length > 1 ? ' are' : ' is') + ' cut off';
  },
  'the page fits the window': ({ overflow }) => {
    if (overflow.x > 1 || overflow.y > 1) return `the page is ${Math.max(0, overflow.x)} px wider and ${Math.max(0, overflow.y)} px taller than the window`;
  },
  'a video shows no black bars': ({ bars }) => {
    const worst = bars.filter((b) => b.share > LIMITS.bars);
    if (worst.length) return worst.map((b) => `the ${b.screen} video leaves ${pct(b.share)} of its ${at(b.box)} screen to bars`).join('; ');
  },
  'no picture is shown larger than its detail': ({ blurred }) => {
    if (blurred?.length) return blurred.slice(0, 3).map((b) => `${b.picture} paints its ${b.natural} picture at ${b.zoom} screen px per px (${at(b.box)}), more than ${LIMITS.zoom}`).join('; ');
  },
};

export function judgeLayout(facts) {
  return Object.entries(LAYOUT_CLAIMS).map(([claim, check]) => {
    const why = check(facts);
    return { claim, ok: !why, why: why ?? null };
  });
}

// One line for the run's summary, so the score can be followed from run to run.
export const score = (facts) => `${facts.layout} · empty ${pct(facts.empty.share)} (all empty ${pct(facts.empty.total)}) · ` +
  `overlaps ${facts.overlaps.length} · cut ${facts.cut.length}` + (facts.bars.length ? ` · bars ${facts.bars.map((b) => pct(b.share)).join('/')}` : '') +
  (facts.blurred?.length ? ` · blurred ${facts.blurred.length}` : '');
