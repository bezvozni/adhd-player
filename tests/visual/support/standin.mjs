// A scripted stand-in for the player's worker. The real page (player.html and ui/*.js from this checkout) is
// served to a headless browser, and every request the page makes is answered here, in the test's own process:
// no port is opened, nothing leaves the machine, and any number of pages can run side by side. A test tells the
// stand-in how the worker behaves (answers at once, keeps a request waiting, has nothing ready, loses a file)
// and then looks at what the page shows and what is heard.
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { toneWav } from './sound.mjs';

export const ORIGIN = 'http://127.0.0.1:18791';   // never the live player's port (8791)
const VIDEO_ORIGIN = ORIGIN.replace('127.0.0.1', 'localhost');
const ROOT = fileURLToPath(new URL('../../../', import.meta.url));
const COVER_HOST = 'i.ytimg.com';                 // the page shows covers only from the platforms' own hosts
const EMBED_HOST = 'www.youtube-nocookie.com';    // the embedded video player of the track card's screens

// Synthetic tracks. Each one sounds as a pure tone of its own pitch (see sound.mjs).
export const TRACKS = [
  ['amber', 'Amber Lines', 'Northern Relay', 'youtube', 184, 330, 0.42, 'calm'],
  ['basalt', 'Basalt', 'Mira Holt Trio', 'soundcloud', 201, 440, 0.18, 'dark'],
  ['cinder', 'Cinder Bloom', 'The Quiet Fuses', 'spotify', 157, 550, -0.12, 'bright'],
  ['dune', 'Dune Runner', 'Okta Vale', 'youtube', 223, 660, 0.31, 'intense'],
  ['ember', 'Ember Street', 'Lumen and Co', 'soundcloud', 176, 770, 0.05, 'calm'],
  ['fjord', 'Fjord Lights', 'Sable North', 'youtube', 192, 880, 0.27, 'bright'],
  ['gale', 'Gale Warning', 'Kite Assembly', 'spotify', 168, 990, -0.2, 'intense'],
  ['harbor', 'Harbor Glass', 'Nine Lanterns', 'youtube', 210, 1100, 0.12, 'sad'],
  // A title and an artist too long for one line of a playlist card (issue #112). The long names go last: they play only
  // in a test that asks for them, or after many skips.
  ['ivory', 'Ivory Tower Lights (Extended Night Drive Version)', 'Northern Relay feat. Mira Holt Trio', 'spotify', 196, 1210, 0.22, 'calm'],
  // A title too long for the two lines a playlist card gives the title and the artist: it ends with an ellipsis (#112).
  ['jasper', 'Jasper Coast Suite No. 3 in D Minor, Op. 41: IV. Finale – Allegro assai (Live at the Old Exchange Hall, 2019 Remaster, Extended Night Edit)',
    'Okta Vale', 'youtube', 205, 1320, 0.09, 'calm'],
  // A short title and an artist that wraps past the two lines: the artist's row goes before the title's (#112).
  ['kestrel', 'Kestrel', 'The Northern Relay Ensemble with the Mira Holt Trio, Okta Vale, Sable North, the Quiet Fuses and the Old Exchange Hall Choir',
    'soundcloud', 200, 1430, 0.14, 'bright'],
  // A title on two lines whose second line the same long artist shares: the ellipsis ends the title's own line (#112).
  ['linden', 'Linden Hall Lights (Extended Night Drive Version) Two Three', 'The Northern Relay Ensemble with the Mira Holt Trio, Okta Vale, Sable North, the Quiet Fuses and the Old Exchange Hall Choir',
    'youtube', 200, 1540, 0.11, 'calm'],
  // Tails below the letters (g, j, p, y) and marks under them (ș, ţ, ç): a card edge at the text's box would cut them (#112).
  ['mistral', 'Gypsy Jig, Șoaptă', 'Ştefan Çağlar', 'spotify', 200, 1650, 0.08, 'calm'],
].map(([videoId, title, artists, platform, duration_s, hz, bet_score, bet_mood], index) => ({
  videoId, queue_id: index + 1, title, artists, platform, duration_s, hz, bet_score, bet_mood,
  audio_url: '/api/audio?v=' + videoId,
  bet_contributions: { experience: bet_score * 0.5, game: 0.08 - index * 0.03, similarity: bet_score * 0.3, novelty: 0.02 * (index % 3) },
  bet_components: { experience: bet_score, game: 0.1, similarity: bet_score / 2, account: -0.4 },
  sources: [{ platform, kind: index % 2 ? 'playlist' : 'radio', key: 'fixture-' + videoId, title: index % 2 ? 'Night drive' : 'Station ' + title }],
  artwork_urls: [`https://${COVER_HOST}/vi/${videoId}/hqdefault.jpg`],
}));

const PROFILE = { selection_trust: 62, selection_depth: 1, selection_metrics:
  { catalog_size: 1280, listen_count: 46, listened_percent: 61.5, bet_count: 31, bet_accuracy_percent: 58.1 } };
const STATS = { counts: { pool: 1280, liked: 212, disliked: 96 }, candidates: 340, ready: 18, prepared: 6, library: 940,
  health: { state: 'holding', recent: 0.21, before: 0.17, fast_skips: 0.2, moves: 46 },
  selection_metrics: PROFILE.selection_metrics, worker_log: [],
  // As many rated plays as the worker sends (player.py: the last 15), oldest first.
  bet_history: [['Past One', 0.4, 0.6], ['Past Two', -0.1, -0.8], ['Past Three', 0.3, 0.9], ['Past Four', 0.1, -0.3],
    ['Past Five', 0.2, 0.5], ['Past Six', -0.3, -0.6], ['Past Seven', 0.5, 0.7], ['Past Eight', 0, 0.2], ['Past Nine', 0.6, -0.4],
    ['Past Ten', -0.2, 0.1], ['Past Eleven', 0.35, 0.8], ['Past Twelve', 0.15, -0.9], ['Past Thirteen', -0.4, -0.2],
    ['Past Fourteen', 0.45, 0.3], ['Past Fifteen', 0.25, 0.65]]
    .map(([title, bet_score, reward], i) => ({ videoId: 'past-' + i, title, bet_score, reward })),
  // #538: the same plays as the listener made them, newest first, with how long each was held before the skip key.
  listening: [['Past Fifteen', 'early', 2.61], ['Past Fourteen', 'alt_x', 0.43], ['Past Thirteen', 'done', 212],
    ['Past Twelve', 'early', 1.27], ['Past Eleven', 'unheard', 0], ['Past Ten', 'early', 8.4], ['Past Nine', 'alt_x', 0.91],
    ['Past Eight', 'done', 187], ['Past Seven', 'early', 14], ['Past Six', 'early', 1.66], ['Past Five', 'alt_x', 0.58],
    ['Past Four', 'early', 3.2], ['Past Three', 'done', 240], ['Past Two', 'early', 0.77], ['Past One', 'early', 5.9]]
    .map(([title, outcome, held], i) => ({ queue_id: 100 + i, videoId: 'past-' + (14 - i), title, artists: 'Fixture', outcome,
      dwell_s: held, length_s: 240, reaction_ms: ['early', 'alt_x'].includes(outcome) ? Math.round(held * 1000) : null,
      reward: outcome === 'done' ? 1 : outcome === 'unheard' ? null : Math.max(-1, -0.9 + held / 20) })),
  sound: { measured: 23104 },
  sources: [['youtube', 'YouTube Music: радио Amber Lines', 9, 41, 12, 60], ['soundcloud', 'SoundCloud: похожие на Basalt', 6, 17, 9, 30],
    ['spotify', 'Spotify: плейлист Night drive', 3, 22, 4, 28], ['youtube', 'YouTube Music: микс Calm focus', 2, 14, 6, 24],
    ['soundcloud', 'SoundCloud: лайки Mira Holt Trio', 2, 9, 3, 15], ['spotify', 'Spotify: радио Northern Relay', 1, 6, 2, 11]]
    .map(([platform, source, ready, liked, skipped, played]) => ({ platform, source, ready, liked, skipped, played, found: played * 3, passed: played * 2 })) };
const USAGE = { input_tokens: 184200, last_minute_input_tokens: 0, pending_requests: 0, drive_tracks: 54120,
  drive_archive: { tracks: 54120, auth: 'ok', mbps: 11.4, tracks_per_second: 0.31, window_seconds: 60 },
  codex: null, ffmpeg: { state: 'ok', version: '7.1' } };

// A track's cover: 480x360, and the same picture as the 1280x720 maxresdefault, cropped as YouTube's is.
const cover = (track, fill, large) => `<svg xmlns="http://www.w3.org/2000/svg" ${large ? 'width="1280" height="720" viewBox="0 45 480 270"' : 'width="480" height="360" viewBox="0 0 480 360"'}>` + (fill
  ? `<rect width="480" height="360" fill="${fill === 'spots' ? '#101010' : fill}"/>${fill === 'spots' ? '<path fill="#fff" d="M20 20h80v80h-80zM60 250h300v40h-300zM380 60h40v40h-40z"/>' : ''}</svg>`
  : `<rect width="480" height="360" fill="hsl(${track.hz % 360} 35% 22%)"/><circle cx="${120 + track.queue_id * 30}" cy="180" r="90" fill="hsl(${(track.hz + 140) % 360} 45% 55%)"/>
<rect x="40" y="290" width="400" height="14" fill="hsl(${(track.hz + 220) % 360} 40% 70%)"/></svg>`);

// What the worker found about a track (/api/track-media): synthetic videos, lyrics written for this test, and notes.
const SUNG = [
  [2, 6, 'Amber lines across the winter glass', 'Янтарные линии на зимнем стекле'],
  [6, 10, 'Every window hums a different town', 'Каждое окно гудит своим городом'],
  [10, 14, 'I count the lamps until they pass', 'Я считаю фонари, пока они не пройдут'],
  [14, 19, 'And let the quiet turn me round', 'И даю тишине развернуть меня'],
  [24, 29, 'Hold the signal, hold it low', 'Держи сигнал, держи его тихо'],
  [29, 34, 'North is only where we slow', 'Север там, где мы замедляемся'],
  [40, 45, 'Amber lines, carry me through', 'Янтарные линии, проведите меня'],
  [45, 50, 'Every signal leads to you', 'Каждый сигнал ведёт к тебе'],
  [50, 56, 'Leave a light on in the snow', 'Оставь свет гореть в снегу'],
  [62, 68, 'North is only where we slow', 'Север там, где мы замедляемся'],
];
export const MEDIA = {
  clip: { id: 'amberClip01', title: 'Amber Lines (Official Video)', channel: 'Northern Relay' },
  live: { id: 'amberLive01', title: 'Amber Lines (Live at the Lighthouse)', channel: 'Northern Relay' },
  lyrics: { source: 'LRCLIB', credit: 'LRCLIB', timed: true, language: 'other', words_estimated: true,
    lines: SUNG.map(([start, end, text, ru]) => ({ start, end, text, ru,
      words: text.split(' ').map((word, i, all) => ({ text: word, start: start + (end - start) * i / all.length, end: start + (end - start) * (i + 1) / all.length })) })) },
  genius: { url: 'https://genius.com/fixture', about: 'A song about a night train.', about_ru: 'Песня о ночном поезде.',
    notes: [{ fragment: 'Amber lines across the winter glass', line: 0, text: 'Station lamps seen from a moving train.', ru: 'Огни станций из окна идущего поезда: они сливаются в линии.' },
      { fragment: 'North is only where we slow', line: 9, text: 'Home is wherever the train finally slows down.', ru: 'Север здесь не сторона света, а дом: место, где поезд наконец замедляет ход.' }] },
};
// A still scene in place of a video, and a player page that keeps the commands it is sent. `shape` is what a video's
// file looks like: [width, height, the width and height of its picture], the rest of the file being black bars.
export const SHAPES = { wide: [480, 270, 480, 270], pillars: [480, 270, 360, 270], cinema: [480, 270, 480, 200], old: [360, 270, 360, 270],
  upright: [270, 480, 270, 480], inlaid: [480, 270, 152, 270] };
const drawing = (id) => id.includes('Live')
  ? `<rect width="480" height="270" fill="#1b1030"/>
<path d="M90 0L10 270H190Z" fill="#7a4dd8" opacity=".5"/><path d="M390 0L290 270H470Z" fill="#d84d8e" opacity=".5"/><circle cx="240" cy="120" r="16" fill="#0a0612"/><rect x="224" y="136" width="32" height="70" fill="#0a0612"/>
<path d="M0 270V225Q30 200 60 225T120 225T180 225T240 225T300 225T360 225T420 225T480 225V270Z" fill="#2a1840"/>`
  : `<rect width="480" height="270" fill="#12283a"/><circle cx="350" cy="80" r="34" fill="#f0b45a"/>
<path d="M0 200L120 110L210 180L320 90L480 200V270H0Z" fill="#0b1a26"/><path d="M0 235H480M0 250H480" stroke="#f0b45a" stroke-width="4"/>`;
const scene = ({ id, shape = 'wide' }) => {
  const [width, height, w, h] = SHAPES[shape];
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" width="100%" height="100%"><rect width="${width}" height="${height}"/>
<svg x="${(width - w) / 2}" y="${(height - h) / 2}" width="${w}" height="${h}" viewBox="0 0 480 270" preserveAspectRatio="xMidYMid slice">${drawing(id)}</svg></svg>`;
};
// YouTube's stills are 480x360 with the whole video fitted inside, on black, or on a blurred picture for an upright one.
// oar1 has the video's own shape, and maxresdefault is up to 1280x720 of it. A still that does not exist is a 404 with a
// small grey picture: with `stills: false` all but hqdefault, with `lines` (an old video that has only so many lines)
// the large ones.
const picture = (width, height, inside, fill = '#000') => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}"><rect width="${width}" height="${height}" fill="${fill}"/>${inside}</svg>`;
const stillOf = (video, name) => {
  const [width, height] = SHAPES[video.shape ?? 'wide'];
  if (video.stills === false && name !== 'hqdefault' || video.lines && /^(maxres|sd)default$/.test(name)) return { status: 404, body: picture(120, 90, '', '#666') };
  const own = (scale) => ({ status: 200, body: picture(Math.round(width * scale), Math.round(height * scale), scene(video)) });
  if (name === 'maxresdefault') return own(Math.min(1280 / width, 720 / height));
  if (name === 'oar1') return own(video.lines ? video.lines / Math.min(width, height) : 2);
  if (name === 'sddefault') return { status: 200, body: picture(640, 480, scene(video)) };
  return { status: 200, body: picture(480, 360, scene(video), video.shape === 'upright' && name !== 'hqdefault' ? '#456' : '#000') };
};
// It speaks the messages of YouTube's player: it says it is ready, that it plays once it is told to, and how sharp its
// stream is, as an event or, for the live video, among its facts: YouTube does both. `quality` is that, or a list of [ms after the start, quality] for a stream that climbs or drops; null: it
// never says. A video that `fails` answers error 150 instead, as a label's video does when it may not be embedded.
const streams = (quality = 'hd1080') => quality === null ? [] : Array.isArray(quality) ? quality : [[0, quality]];
const embedPage = (video) => `<!doctype html><style>html,body{margin:0;height:100%;overflow:hidden;background:#000}</style>${scene(video)}
<script>window.commands=[];const plan=${JSON.stringify(streams(video.quality))};let begun=false;
onmessage=(e)=>{let m;try{m=JSON.parse(e.data)}catch{return}commands.push(m.func||m.event);
const say=(event,info)=>e.source.postMessage(JSON.stringify({event,info}),e.origin);
if(m.event==='listening'&&${!!video.fails})return say('onError',150);
if(m.event==='listening'){say('initialDelivery',{playbackQuality:'unknown'});say('onReady',null)}if(m.func==='playVideo'){say('onStateChange',1);if(!begun){begun=true;for(const [after,quality] of plan)setTimeout(()=>{window.quality=quality;${video.id.includes('Live') ? "say('infoDelivery',{currentTime:1,playbackQuality:quality})" : "say('onPlaybackQualityChange',quality)"}},after)}}if(m.func==='pauseVideo')say('onStateChange',2)}</script>`;

const wavs = new Map();
function wav(track) {
  if (!wavs.has(track.videoId)) wavs.set(track.videoId, toneWav(track.duration_s, track.hz));
  return wavs.get(track.videoId);
}

export class StandIn {
  constructor() {
    this.catalog = TRACKS;
    this.readyCount = TRACKS.length;   // how many tracks the worker has ready to play
    this.started = new Set();          // tracks the page reported as started: the worker does not offer them again
    this.mode = { next: 'answer', event: 'answer' };
    this.audio = new Map();            // videoId -> 'hold' | 'missing'
    this.media = new Map();            // videoId -> what the worker found about the track; nothing by default
    this.largeCovers = true;           // whether the covers' 1280x720 files exist
    this.coverSize = null;             // [width, height] of the covers the worker names, instead of 480x360
    this.coverFill = null;             // one colour for every cover instead of the synthetic pictures; 'spots': white on black
    this.coversReadable = true;        // false: a cover asked for with CORS is refused (404), as by a host that does not allow it
    this.windows = { level: 50 };      // the system volume, or null when the worker cannot read it
    // The worker's volume owner (volume/owner.py), as far as the page sees it: it leads the page that reports
    // protocol 2, adopts the gain the page plays and its stored level, and publishes them. At an in-place swap it
    // keeps leading from the leaving until the newer generation's hello (1 s at most), and then keeps its own level
    // and the higher of the gain it published and the one the hello plays. No drain, so the
    // pictures stay still. `old`: a worker from before the owner (its state and report routes are 404).
    this.owner = { old: false, follows: false, lead: false, leadPid: null, lastLeadPid: null, gen: null, gainDb: null,
      levelDb: null, n: 0, since: Date.now(), reports: [], arrived: [], timers: new Set(), waiting: null, kept: null };
    this.atLeaving = null;             // called when the owner hears the leaving: a test publishes something in the gap
    this.events = [];                  // what the page reported to /api/event
    this.reports = [];                 // the reports the page sent with its polls (#596)
    this.startPaused = false;          // what the worker answers as start_paused (U19): false until stage 5 of #330
    this.timings = [];                 // the page's records of the silence before each track start (/api/start-timing)
    this.otherRecords = [];            // its other records there: stalls (#371) and skip key commands (#445)
    this.asked = new Map();            // path -> how many times the page asked
    this.unknown = [];                 // requests no real worker route answers, or that left 127.0.0.1
    this.held = { next: [], event: [], cmd: [], volume: [], audio: [], state: [] };
    this.active = null;                // the page the worker names as the one that plays (/api/alive)
    this.commands = [];
    this.pageEdits = [];
    this.pageVersion = 1;
    this.blockVersion = 1;
    this.blockEdits = new Map();       // block name -> changes to its ui/<name>.js, in order (editBlock)
    this.closed = false;
  }

  async attach(context) {
    await context.route('**/*', (route) => this.answer(route).catch((error) => {
      if (!this.closed) throw error;   // a page that is being closed drops its requests
    }));
  }

  // ---- what a test scripts ----
  ready(count) { this.readyCount = count; return this }
  holdNext() { this.mode.next = 'hold'; return this }          // the worker takes its time over /api/next
  async releaseNext() { this.mode.next = 'answer'; await this.flush('next', (route) => this.json(route, this.next(route))) }
  holdAudio(videoId) { this.audio.set(videoId, 'hold'); return this }
  async releaseAudio(videoId) { this.audio.delete(videoId); await this.flush('audio', (route) => this.sendAudio(route)) }
  findMedia(videoId, media = MEDIA) { this.media.set(videoId, media); return this }   // clip, live, lyrics, Genius notes
  video(id) { return [...this.media.values()].flatMap((m) => [m.clip, m.live]).find((v) => v?.id === id) }
  loseAudio(videoId) { this.audio.set(videoId, 'missing'); return this }
  setWindows(level) {
    this.windows = level == null ? null : { level };
    this.flush('volume', (route) => this.json(route, this.volume()));
    this.publish();
    return this;
  }
  // The volume owner publishes another gain (its drain or a tap); `lead(false)`: it follows the page
  // whatever the page reports, as it follows a page it does not lead (another window plays, or an older page).
  setGain(db) { this.owner.gainDb = db; this.publish(); return this }
  lead(on) { this.owner.follows = !on; this.owner.lead = on && this.owner.leadPid != null; this.publish(); return this }
  oldWorker(on = true) { this.owner.old = on; return this }
  // A hotkey: the worker hands the command to the page that waits on /api/cmd. stamps: the key's press time `at` and
  // the worker's receipt time `got`, as a current keys.py and worker send them (#445); without them, an older pair.
  async press(cmd, stamps) {
    const waiting = this.held.cmd.shift(), body = { ...(stamps ? { cmd, ...stamps } : { cmd }), start_paused: this.startPaused };
    if (waiting) await this.json(waiting, body); else this.commands.push(body);
  }
  // A new version of the page arrives (an update, or a local edit): the page swaps it in without a reload.
  editPage(change) { this.pageEdits.push(change); this.pageVersion++; return this }
  // One new page version whose only edit is `change`: the earlier edits are gone, as a later commit that fixes them.
  replacePage(change) { this.pageEdits = [change]; this.pageVersion++; return this }
  // A new version of one UI block (ui/<name>.js): the worker names it in /api/ui-blocks, and the page loads and
  // mounts it without replacing the page code.
  editBlock(name, change) { this.blockEdits.set(name, [...(this.blockEdits.get(name) ?? []), change]); return this }
  block(name) {
    let code = readFileSync(ROOT + 'ui/' + name + '.js', 'utf8');
    for (const change of this.blockEdits.get(name) ?? []) code = change(code);
    return code;
  }

  page() {
    let html = readFileSync(ROOT + 'player.html', 'utf8');
    for (const change of this.pageEdits) html = change(html);
    return html;
  }

  volume() {
    if (!this.windows) return { volume: null, db: null };
    return { volume: this.windows.level, db: +(40 * Math.log10(Math.max(this.windows.level, 0.01) / 100)).toFixed(2) };
  }

  // The owner's state, as GET /api/volume/state answers it (all at the top level, as volume/owner.py does).
  state() {
    const o = this.owner, windows = this.volume();
    return { volume: 'owner', token: 'standin-' + o.n, lead: o.lead, leadPid: o.lead ? o.leadPid : null, lastLeadPid: o.lastLeadPid,
      gainDb: o.gainDb, levelDb: o.levelDb, levels: o.levelDb == null ? {} : { standin: o.levelDb },
      raiseTimes: [], lastDrainAt: o.since, windowsDb: windows.db, windowsPct: windows.volume, muted: false,
      deviceId: 'standin', sounding: o.lead, audible: o.lead, routed: true, gesture: false, pending: null, system: true, now: Date.now() };
  }
  publish() { this.owner.n++; this.flush('state', (route) => this.json(route, this.state())) }
  // A page's report: a new page or generation that speaks protocol 2 is led from the gain it plays and its store.
  report(body) {
    const o = this.owner;
    o.reports.push(body);
    o.arrived.push(Date.now());        // when each report reached the worker, by index
    if (body?.leaving) {
      // volume/owner.py _wait_swap: the lead goes on until the newer generation says hello, 1 s at most.
      if (o.lead && body.pid === o.leadPid && body.gen === o.gen && !o.waiting) {
        o.waiting = { pid: body.pid, gen: body.gen };
        const timer = setTimeout(() => {
          o.timers.delete(timer);
          if (this.closed || o.waiting?.gen !== body.gen) return;
          o.waiting = null;
          o.kept = { pid: body.pid, gainDb: o.gainDb, windowsDb: this.volume().db, at: Date.now() };
          o.lead = false;
          this.publish();
        }, 1000);
        o.timers.add(timer);
        this.atLeaving?.();
      }
      return;
    }
    if (o.follows || body?.protocol !== 2 || (o.lead && body.pid === o.leadPid && body.gen === o.gen)) return;
    const store = body.store ?? {}, windows = this.volume();
    // The same page in a new generation (an in-place swap, either order of the leaving and the hello): the owner's own
    // level and published gain are newer than the page's (volume/owner.py _swap_record), while Windows is where it was.
    const kept = o.kept && o.kept.pid === body.pid && Date.now() - o.kept.at < 15_000 && o.kept.windowsDb === windows.db;
    const swap = (o.lead && body.pid === o.leadPid) || kept;
    const published = kept && !o.lead ? o.kept.gainDb : o.gainDb;
    let gain = Number.isFinite(body.appliedGainDb) ? body.appliedGainDb : Number.isFinite(store.gainDb) ? store.gainDb : 0;
    if (swap && Number.isFinite(published)) gain = Math.max(gain, published);
    o.gainDb = Math.max(-40, Math.min(0, gain));
    const stored = Number.isFinite(store.levels?.standin) ? store.levels.standin : store.ceilingDb;
    if (swap && o.levelDb != null) { /* the owner's own level stays */ }
    else if (Number.isFinite(stored)) o.levelDb = stored;
    else if (o.levelDb == null && windows.db != null) o.levelDb = windows.db + o.gainDb;   // the first look
    Object.assign(o, { lead: true, leadPid: body.pid, lastLeadPid: body.pid, gen: body.gen, waiting: null, kept: null });
    this.publish();
  }

  next(route) {
    const current = new URL(route.request().url()).searchParams.get('v') || '';
    const fresh = this.catalog.slice(0, this.readyCount).filter((t) => !this.started.has(t.videoId) && t.videoId !== current);
    return { ...PROFILE, tracks: fresh.slice(0, 1), exploration: fresh.slice(1, 5), spare: fresh.slice(5, 13), single_next: true, skip_burst: 0, discovery_reserve: 4 };
  }

  // ---- answering ----
  json(route, data, status = 200) {
    return route.fulfill({ status, contentType: 'application/json', headers: { 'Cache-Control': 'no-store' }, body: JSON.stringify(data) });
  }
  async flush(kind, send) { for (const route of this.held[kind].splice(0)) await send(route) }

  sendAudio(route) {
    const url = new URL(route.request().url()), track = this.catalog.find((t) => t.videoId === url.searchParams.get('v'));
    const script = track && this.audio.get(track.videoId);
    if (!track || script === 'missing') return route.fulfill({ status: 404, body: '' });
    if (script === 'hold') { this.held.audio.push(route); return }
    const body = wav(track), wanted = /bytes=(\d+)-(\d*)/.exec(route.request().headers().range ?? '');
    const start = wanted ? Number(wanted[1]) : 0, end = wanted?.[2] ? Math.min(Number(wanted[2]), body.length - 1) : body.length - 1;
    const headers = { 'Accept-Ranges': 'bytes', 'Cache-Control': 'no-store' };
    if (!wanted && end === body.length - 1) return route.fulfill({ status: 200, contentType: 'audio/wav', headers, body });
    headers['Content-Range'] = `bytes ${start}-${end}/${body.length}`;
    return route.fulfill({ status: 206, contentType: 'audio/wav', headers, body: body.subarray(start, end + 1) });
  }

  async answer(route) {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    if (url.host === EMBED_HOST && path.startsWith('/embed/')) {
      return route.fulfill({ contentType: 'text/html; charset=utf-8', body: embedPage(this.video(path.slice(7)) ?? { id: path.slice(7) }) });
    }
    if (url.host === COVER_HOST) {
      const video = this.video(path.split('/')[2]);
      if (video) {
        const name = path.split('/')[3].replace('.jpg', '');
        if (video.slow && name !== 'hqdefault') await new Promise((done) => setTimeout(done, video.slow));
        return route.fulfill({ contentType: 'image/svg+xml', headers: { 'Access-Control-Allow-Origin': '*' }, ...stillOf(video, name) });
      }
      const track = this.catalog.find((t) => path.includes('/' + t.videoId + '/'));
      if (track && !this.coversReadable && request.headers().origin) return route.fulfill({ status: 404, contentType: 'image/svg+xml', body: picture(120, 90, '', '#666') });
      if (track && !this.largeCovers && path.endsWith('/maxresdefault.jpg')) return route.fulfill({ status: 404, contentType: 'image/svg+xml', body: picture(120, 90, '', '#666') });
      return track ? route.fulfill({ contentType: 'image/svg+xml', body: this.coverSize && !path.endsWith('/maxresdefault.jpg') ? picture(...this.coverSize, '', '#4a6') : cover(track, this.coverFill, path.endsWith('/maxresdefault.jpg')) }) : route.fulfill({ status: 404, body: '' });
    }
    if (url.origin === VIDEO_ORIGIN && path === '/video') {   // the worker's own page, under its other name
      return route.fulfill({ contentType: 'text/html; charset=utf-8', body: readFileSync(ROOT + 'app/video.html', 'utf8') });
    }
    if (url.origin !== ORIGIN) { this.unknown.push(request.url()); return route.abort() }
    this.asked.set(path, (this.asked.get(path) ?? 0) + 1);
    if (path === '/') return route.fulfill({ contentType: 'text/html; charset=utf-8', headers: { 'Cache-Control': 'no-store' }, body: this.page() });
    if (path.startsWith('/ui/') && path.endsWith('.js')) {
      return route.fulfill({ contentType: 'text/javascript; charset=utf-8', body: this.block(path.slice(4, -3)) });
    }
    if (path === '/app/manifest.webmanifest') return this.json(route, { name: 'ADHD Player', display: 'standalone', start_url: '/' });
    if (path === '/api/audio') return this.sendAudio(route);
    if (path === '/api/ui-version') return this.json(route, { v: String(this.pageVersion) });
    if (path === '/api/ui-blocks') {
      return this.json(route, Object.fromEntries(readdirSync(ROOT + 'ui').filter((n) => n.endsWith('.js')).map((n) => [n.slice(0, -3), String(this.blockVersion + (this.blockEdits.get(n.slice(0, -3))?.length ?? 0))])));
    }
    if (path === '/api/next') {
      if (this.mode.next === 'hold') { this.held.next.push(route); return }
      return this.json(route, this.next(route));
    }
    if (path === '/api/event') {
      const event = request.postDataJSON();
      this.events.push(event);
      if (event.kind === 'start') this.started.add(event.videoId);
      if (this.mode.event === 'hold') { this.held.event.push(route); return }
      return this.json(route, {});
    }
    if (path === '/api/start-timing') {
      const record = request.postDataJSON();
      (record?.kind ? this.otherRecords : this.timings).push(record);
      return this.json(route, {});
    }
    if (path === '/api/cmd') {
      if (request.method() === 'POST') return this.json(route, {});
      // The page's report (#596): what it can report, the listener's pause and its buffer, as the worker takes them.
      const report = {};
      for (const name of ['caps', 'paused', 'ahead_s', 'left_s', 'pos_s']) if (url.searchParams.has(name)) report[name] = url.searchParams.get(name);
      if (Object.keys(report).length) this.reports.push(report);
      const body = this.commands.shift();
      if (body) return this.json(route, body);
      // A page left in the listener's pause asks as it starts whether to start paused, and is answered at once (#599).
      if (url.searchParams.get('start') === '1') return this.json(route, { cmd: null, start_paused: this.startPaused });
      this.held.cmd.push(route); return;
    }
    if (path === '/api/volume/state') {
      if (this.owner.old) return this.json(route, { error: 'no volume owner' }, 404);
      if (url.searchParams.get('token') !== 'standin-' + this.owner.n) return this.json(route, this.state());
      this.held.state.push(route);   // held until the state changes, 10 s at most
      const timer = setTimeout(() => {
        this.owner.timers.delete(timer);
        const at = this.held.state.indexOf(route);
        if (at >= 0 && !this.closed) { this.held.state.splice(at, 1); this.json(route, this.state()).catch(() => {}) }
      }, 10_000);
      this.owner.timers.add(timer);
      return;
    }
    if (path === '/api/volume/page') {
      if (this.owner.old) return this.json(route, { error: 'no volume owner' }, 404);
      this.report(request.postDataJSON());
      return this.json(route, { ok: true });
    }
    if (path === '/api/volume') {
      // An older worker sets what a page asks; the owner sets nothing for a page (it is the only writer).
      if (request.method() === 'POST' && this.windows && this.owner.old) {
        const body = request.postDataJSON();
        if (Number.isFinite(body?.db)) this.windows.level = Math.max(0, Math.min(100, Math.round(100 * 10 ** (body.db / 40))));
      }
      return this.json(route, this.volume());
    }
    if (path === '/api/volume-wait') {
      const seen = Number(url.searchParams.get('db')), now = this.volume();
      if (now.db === null || !url.searchParams.get('db') || Math.abs(now.db - seen) > 0.01) return this.json(route, now);
      this.held.volume.push(route); return;   // answered when the system volume changes
    }
    if (path === '/api/alive') return this.json(route, { pages: this.active ? 2 : 1, active: this.active });
    if (path === '/api/stats') return this.json(route, STATS);
    if (path === '/api/jev-usage') return this.json(route, USAGE);
    if (path === '/api/track-media') {
      const v = url.searchParams.get('v');
      return this.json(route, { v, pending: [], clip: null, live: null, lyrics: null, genius: null, ...this.media.get(v) });
    }
    if (path === '/api/track') return this.json(route, {});
    if (path === '/api/downloads') return this.json(route, { downloading: 0, download_progress: [] });
    if (path === '/api/resources') return this.json(route, { cpu_percent: 3, cpu_peak: 9, ram_mib: 412, manual_switches_per_minute: 0 });
    if (['/api/startup', '/api/rate', '/api/volume-event', '/api/bye', '/api/guest-active'].includes(path)) return this.json(route, {});
    this.unknown.push(request.method() + ' ' + path);
    return route.fulfill({ status: 404, body: '' });
  }

  // The page is going away: let go of everything that was kept waiting.
  async close() {
    this.closed = true;
    for (const timer of this.owner.timers) clearTimeout(timer);
    for (const routes of Object.values(this.held)) for (const route of routes.splice(0)) await route.abort().catch(() => {});
  }
}
