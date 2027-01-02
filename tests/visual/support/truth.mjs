// What the window owes the listener, whatever state the player is in. Every claim is judged from the same two
// kinds of fact: what is heard (measured by an analyser, sound.mjs) and what can be read in the window
// (player.mjs). A claim returns nothing when it holds and one sentence when it does not.
import { TONE_RMS } from './sound.mjs';
import { SHARP_CLAIM, stretched } from './sharp.mjs';

// The window's words for silence (Russian since #559); the English ones stay for an older page swapped in place.
const NOT_PLAYING = /waiting|downloading|retrying|pause|could not|permission|another window|no track|(?<![а-яё])жду|скачиваю(?![а-яё])|пробую|пауз|не удалось|разрешение|другом окне|нет готового/i;
const NOT_PLAYING_LINE = /not playing|paused|queue empty|не играет|пауза|очередь пуста/i;
const near = (a, b, slack) => Number.isFinite(a) && Number.isFinite(b) && Math.abs(a - b) <= slack;
const readable = (said) => said.text && said.seen === 'yes';
// The card of the current track leaves as the track plays: the timeline column gets narrower and the playlist card
// lower, and the card drops its lines one by one. That is how the window is meant to work, so what is written in the
// card has to be readable only while the card still has the room for it, and whenever there is no clock. On the
// timeline: the title in the first half of a track, the notice in its first 30%, and the status line for as long as the
// card shows, short of the vertical sliver of its last seconds (#268). In the playlist
// a row of a card goes as a whole when the card is lower than the row's end (#112): the title has to be readable
// while the card is at least as tall as the title's row, and the notice while it holds the clock's row, measured in
// the window. A title on one line goes at about 65% of a track (61% from 445 px), one on two lines earlier, and none
// in the first quarter: the title and the artist share two lines at most (a longer name ends with an ellipsis),
// which end at about 53 px in a 400 px window and at most at about 59 px in a wider one (the title's font grows to
// 18 px), and the card is taller than that until about 37% or, wider, 30% of a track. The status has to be readable
// to the end of a track: the playlist card stops sliding out while the status has text (#113). The notice holds no
// room: it goes with the clock's row. No text of the playlist is ever shown cut off: the claim 'nothing in the
// playlist is cut off' reads every card.
const KEPT_UNTIL = { title: 0.5, notice: 0.3 };
const ROW = { title: 'title', status: null, notice: 'clock' };
const LIST_TITLE_FIRST = 0.25;
// On the timeline the status stays as long as the card shows (#268) and has the room for the longest status the player
// writes: from 150 px tall in a compact card (narrower than 140 px, where it wraps to seven short lines), from 118 px
// in a wider one. A lower card, the vertical sliver of the last seconds and a hidden card owe it only in the first 30%
// of a track, as every card did before. A low card may show the status in the name's place: the name gives way to a
// status that reads.
const STATUS_EARLY = 0.3;
const statusRoom = (card) => card.height >= (card.width < 140 ? 150 : 118);
const statusGone = (shows) => (!shows.card || !shows.card.shown || shows.card.sliver || !statusRoom(shows.card)) &&
  shows.elapsed / shows.duration >= STATUS_EARLY;
const givesWay = (shows, name) => name === 'title' && shows.title.seen === 'no' && readable(shows.status);
const slidingOut = (shows, name) => shows.duration > 0 && (shows.layout === 'list'
  ? !!shows.room && !!ROW[name] && shows.room.height < shows.room[ROW[name]] + 1 &&
    (name !== 'title' || shows.elapsed / shows.duration >= LIST_TITLE_FIRST)
  : name === 'status' ? statusGone(shows) : givesWay(shows, name) || shows.elapsed / shows.duration >= KEPT_UNTIL[name]);

export const CLAIMS = {
  'silence is not called playing': ({ sound, shows }) => {
    if (sound.audible) return;
    if (shows.buffer.text === 'Сейчас играет') return 'nothing is heard, yet the window says "Сейчас играет"';
    if (shows.playing === 'true') return 'nothing is heard, yet the window is marked as playing';
  },
  'silence has a reason in the window': ({ sound, shows }) => {
    if (sound.audible || readable(shows.status) || readable(shows.notice) || shows.start.seen === 'yes') return;
    return 'nothing is heard and the window does not say why: the status line is ' +
      (shows.status.text ? `"${shows.status.text}", which ${shows.status.seen === 'cut' ? 'is cut off' : 'is not visible'}` : 'empty');
  },
  'a silent window does not show a track the listener left': ({ sound, shows, left }) => {
    if (!sound.audible && left.includes(shows.title.text)) return `nothing is heard, and the window still shows "${shows.title.text}", which the listener already left`;
  },
  'one track sounds at a time': ({ sound }) => {
    if (sound.voices > 1) return sound.voices + ' tracks sound at once';
  },
  'the sound is the track in the window': ({ sound, shows, track }) => {
    if (!sound.audible) return;
    if (!track) return `a sound of ${sound.hz} Hz is heard that belongs to no track`;
    if (shows.title.text !== track.title) return `"${track.title}" is heard, the window shows "${shows.title.text}"`;
    if (!shows.artist.text.startsWith(track.artists)) return `"${track.title}" by ${track.artists} is heard, the window names "${shows.artist.text}"`;
    if (!shows.tab.includes(track.title)) return `"${track.title}" is heard, the window title is "${shows.tab}"`;
  },
  'sound is called playing': ({ sound, shows }) => {
    if (!sound.audible) return;
    if (shows.playing !== 'true') return 'a track is heard, yet the window is not marked as playing';
    if (shows.start.seen !== 'no') return `a track is heard, yet the window offers "${shows.start.text}"`;
    if (NOT_PLAYING.test(shows.status.text)) return `a track is heard, yet the status says "${shows.status.text}"`;
    if (NOT_PLAYING_LINE.test(shows.buffer.text)) return `a track is heard, yet the queue line says "${shows.buffer.text}"`;
  },
  'the position follows the sound': ({ sound, shows, track }) => {
    if (!sound.audible || !track) return;
    const position = Math.floor(sound.position), share = 100 * sound.position / track.duration_s;
    if (!near(shows.elapsed, position, 1)) return `the track is at ${position} s, the window shows ${shows.elapsed} s`;
    if (!near(shows.duration, track.duration_s, 1)) return `the track lasts ${track.duration_s} s, the window shows ${shows.duration} s`;
    if (!near(shows.progress, share, 2) || !near(shows.fill, share, 2)) return `the track is ${share.toFixed(1)}% through, the bar shows ${shows.progress}% (${shows.fill.toFixed(1)}% wide)`;
  },
  'the volume scale shows the volume': ({ sound, shows, windows }) => {
    if (windows === null) return;                       // the worker cannot read the system volume
    const scale = shows.volume;
    if (!scale) return `the system volume is ${windows}%, yet the window shows no volume scale`;
    if (!near(scale.windows, windows, 1.5)) return `the system volume is ${windows}%, the scale shows ${scale.windows.toFixed(1)}%`;
    if (!sound.audible) return;
    const gain = 100 * sound.volume;
    if (!near(scale.gain, gain, 1.5)) return `the player's own gain is ${gain.toFixed(1)}%, the scale shows ${scale.gain.toFixed(1)}%`;
    if (!near(scale.heard, windows * sound.volume, 1)) return `${(windows * sound.volume).toFixed(1)}% is heard, the scale says ${scale.heard}%`;
    if (!near(sound.level / TONE_RMS, sound.volume, 0.2 * sound.volume)) return `the sound is ${(100 * sound.level / TONE_RMS).toFixed(1)}% loud, the gain says ${gain.toFixed(1)}%`;
  },
  // #329 (the owner, 2026-12-31: the old ruler with two stacked bars was heavy and hard to read): the scale is a light
  // line, not a strip. At most 16 px of the window's height, flush with its bottom edge, and the 50% the Windows
  // volume returns to is marked at the middle of its axis.
  'the volume scale is a light line along the bottom edge': ({ shows }) => {
    const scale = shows.volume;
    if (!scale) return;
    if (scale.height > 16) return `the volume scale is ${scale.height} px tall, more than a light line's 16 px`;
    if (!near(scale.edge, 0, 0.5)) return `the volume scale ends ${scale.edge.toFixed(1)} px above the window's bottom edge`;
    if (!near(scale.home, 50, 0.5)) return `the 50% mark of the volume scale sits at ${scale.home === null ? 'no place' : scale.home.toFixed(1) + '%'}`;
  },
  'what the window says can be read': ({ shows }) => {
    for (const name of ['title', 'status', 'notice', 'buffer']) {
      const said = shows[name];
      if (!said.text || said.seen === 'yes') continue;
      if (shows.layout === 'list' && said.seen === 'cut') return `the ${name} "${said.text}" is cut off`;
      if (name !== 'buffer' && slidingOut(shows, name)) continue;
      return `the ${name} "${said.text}" ${said.seen === 'cut' ? 'is cut off' : 'is not visible'}`;
    }
  },
  'nothing in the playlist is cut off': ({ shows }) => {
    if (shows.cut?.length) return 'in the playlist ' + shows.cut.map((text) => `"${text}"`).join(', ') + (shows.cut.length > 1 ? ' are' : ' is') + ' cut off';
  },
  [SHARP_CLAIM]: ({ drawn }) => stretched(drawn),
  'the page fits the window': ({ shows }) => {
    if (shows.overflow.x > 1 || shows.overflow.y > 1) return `the page is ${Math.max(0, shows.overflow.x)} px wider and ${Math.max(0, shows.overflow.y)} px taller than the window`;
  },
};

export function judge(facts) {
  return Object.entries(CLAIMS).map(([claim, check]) => {
    const why = check(facts);
    return { claim, ok: !why, why: why ?? null };
  });
}
