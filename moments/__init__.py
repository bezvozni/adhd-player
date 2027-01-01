"""The moments of a recording that tell the listener which track it is: its start and its signature passages.

The owner, 2027-01-01 (#542): the listener skims as fast as they like and must recognize a track in a glance, so
every archived recording keeps a few seconds of its start and of the passages that surely identify it (the player
keeps them as snippets, #543). The owner wants the finder as a module of its own that keeps being improved: this
package is that module. One call, find(), turns a recording into ranked moments; each moment says which sources put it there, so an
improvement adds or reweighs a source, bumps VERSION, and the archive is measured again. moments/eval.py scores a
version against evidence from outside the audio (YouTube's "most replayed" curve), so each change is measured.

Sources today:
  head      where sound begins (repeats.onset_s): always the first moment (the owner wants the start kept)
  repeats   the passage the recording returns to most, loud, starting on a section boundary (repeats.py)
  beats     a moment's start moved onto the nearest strong beat, else beat (beats.py)
  heatmap   YouTube's "most replayed" curve for the recording, when the caller has one (evidence['heatmap'], the list
            yt-dlp gives: [{start_time, end_time, value 0-1}]): the listeners' own choice of the memorable part
The second signature moment must sound unlike the first (another section), so three moments cover more of the track.
"""
import subprocess

import numpy as np

from . import beats, repeats

VERSION = 'moments:v1'
RATE = repeats.RATE
LENGTH_S = 3.0          # s per moment: quiz shows name a tune from 3-7 notes, 1-3 s
EDGE_S = 2.0            # a moment ends at least this long before the recording does
APART_S = 8.0           # moments start at least this far apart
DIFFERENT = .9          # the second signature moment sounds unlike the first: no pair of their frames this alike
MAX_S = 900             # s: a longer mix is measured on its first 15 minutes (the similarity grows with n²)
HEAT_W = .4             # the weight of YouTube's curve against the sound, where the caller has the curve
LATE_W = .15            # a section's first loud return beats its last: songs often end on a repeated, fading chorus


def decode(data, ffmpeg, seconds=900):
    """Mono PCM at RATE of a recording's bytes."""
    result = subprocess.run([str(ffmpeg), '-nostdin', '-v', 'error', '-i', 'pipe:0', '-vn', '-t', str(seconds),
                             '-ac', '1', '-ar', str(RATE), '-f', 'f32le', 'pipe:1'], input=data, capture_output=True,
                            timeout=120, check=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return np.frombuffer(result.stdout, dtype='<f4')


def heat_at(heatmap, times):
    """YouTube's "most replayed" value (0-1) at each time, the mean over a LENGTH_S passage; None without a curve."""
    buckets = [b for b in heatmap or [] if isinstance(b, dict) and all(
        isinstance(b.get(k), (int, float)) for k in ('start_time', 'end_time', 'value'))]
    if len(buckets) < 10:
        return None
    buckets.sort(key=lambda b: b['start_time'])
    mids = np.array([(b['start_time'] + b['end_time']) / 2 for b in buckets])
    values = np.array([b['value'] for b in buckets], dtype=float)
    # YouTube's first bucket is often the highest only because every play starts there: it says nothing of the song.
    values[0] = min(values[0], np.median(values))
    steps = np.linspace(0, LENGTH_S, 7)
    return np.mean([np.interp(np.asarray(times) + s, mids, values) for s in steps], axis=0)


def find(samples, count=2, evidence=None):
    """[{kind, start_s, score, sources}], the head first, then up to `count` signature moments, best first.

    samples: mono PCM at RATE. sources names what placed the moment and by how much, for the eval and the log."""
    samples = np.nan_to_num(np.asarray(samples, dtype=np.float32)[:int(MAX_S * RATE)], nan=0., posinf=0., neginf=0.)
    duration = len(samples) / RATE
    f, loud = repeats.features(samples)
    head = round(repeats.onset_s(loud), 2)
    out = [dict(kind='head', start_s=head, score=1.0, sources={'head': 1.0})]
    if duration < LENGTH_S * 4:
        return out
    score, repeat, boundary, loudness = repeats.scores(f, loud, LENGTH_S)
    t_s = np.arange(len(score)) * repeats.HOP
    heat = heat_at((evidence or {}).get('heatmap'), t_s)
    if heat is not None:
        score = (1 - HEAT_W) * score + HEAT_W * heat * np.maximum(loudness, .3) * (loudness > 0)   # silence stays out
    score = score * (1 - LATE_W * t_s / duration)
    beat_s, down_s = beats.grid(samples)
    allowed = (t_s >= head + APART_S) & (t_s + LENGTH_S <= duration - EDGE_S)
    length = int(round(LENGTH_S / repeats.HOP))
    picked = []
    for i in np.argsort(-score, kind='stable'):
        if not allowed[i] or score[i] <= 0:
            continue
        start = beats.snap(float(t_s[i]), down_s, beat_s)
        if not (head + APART_S / 2 <= start <= duration - EDGE_S - LENGTH_S):
            start = float(t_s[i])
        if any(abs(start - p['start_s']) < APART_S for p in picked):   # apart as they will be cut, after the snap
            continue
        if picked:   # no frame of it sounds like the first moment: a passage half in that section is that section
            first = f[picked[0]['_i']:picked[0]['_i'] + length]
            if float(np.max(f[i:i + length] @ first.T)) >= DIFFERENT:
                continue
        sources = {'repeats': round(float(repeat[i]), 3), 'boundary': round(float(boundary[i]), 3),
                   'loudness': round(float(loudness[i]), 3)}
        if heat is not None:
            sources['heatmap'] = round(float(heat[i]), 3)
        if start != float(t_s[i]):
            sources['beats'] = round(start - float(t_s[i]), 3)
        picked.append(dict(kind='moment', start_s=round(start, 2), score=round(float(score[i]), 4), sources=sources,
                           _i=int(i)))
        if len(picked) == count:
            break
    for p in picked:
        p.pop('_i')
    return out + picked
