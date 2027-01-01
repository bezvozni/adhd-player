"""Measure a version of moments.find, so that each improvement is a number, not a feeling (#542).

    python -B -m moments.eval synthetic [N]          songs built with known sections: is the first signature moment in
                                                    a chorus, and does it start near that chorus's start?
    python -B -m moments.eval heatmap FOUND HEAT    against YouTube's "most replayed" curve: FOUND maps videoId to
                                                    {"moments": find()'s answer, "duration": seconds (optional: the
                                                    curve's end stands in)}, HEAT maps videoId to
                                                    {"heatmap": [...]} as yt-dlp gives it; prints how hot each
                                                    moment's passage is among all the recording's passages (a
                                                    percentile: 0.5 is chance, 1.0 the hottest)

The synthetic songs are crude (chords, a kick, noise), so they check that the machinery finds what repeats and where
it starts; only the owner's ears, and later their holds, say whether a moment is the one they recognize. A developer
tool: nothing in the player imports it.
"""
import json
import sys

import numpy as np

import moments

RATE = moments.RATE
CHORDS = {   # frequencies (Hz) of the two chords each section alternates
    'A': ([220, 277, 330], [196, 247, 294]),
    'B': ([174, 220, 262], [165, 208, 247]),
    'C': ([440, 554, 659, 880], [392, 494, 587, 784]),
    'D': ([330, 415, 494], [294, 370, 440]),
}


def _tone(freqs, seconds, amp):
    t = np.arange(int(seconds * RATE)) / RATE
    return amp * sum(np.sin(2 * np.pi * f * t) for f in freqs) / len(freqs)


def _kick(seconds, bpm, amp=.35):
    x = np.zeros(int(seconds * RATE))
    length = int(.1 * RATE)
    for i, at in enumerate(np.arange(0, seconds, 60 / bpm)):
        n = int(at * RATE)
        m = min(length, len(x) - n)
        x[n:n + m] += amp * (1 if i % 4 == 0 else .4) * np.sin(2 * np.pi * 60 * np.arange(m) / RATE) * np.exp(
            -np.arange(m) / (.03 * RATE))
    return x


def song(structure, seed=0, bpm=120, silence_s=0.):
    """(samples, [(section, start_s)]): sections of 'ABCD' in order, 'C' the loud chorus, each 8 bars long."""
    rng = np.random.default_rng(seed)
    bar = 4 * 60 / bpm
    parts, where, at = [np.zeros(int(silence_s * RATE))], [], silence_s
    for s in structure:
        loud = .4 if s == 'C' else .15
        one, two = CHORDS[s]
        section = np.concatenate([_tone(one, bar, loud), _tone(two, bar, loud)] * 4)
        parts.append(section)
        where.append((s, at))
        at += len(section) / RATE
    x = np.concatenate(parts)
    beat = _kick(at - silence_s, bpm)
    x[int(silence_s * RATE):int(silence_s * RATE) + len(beat)] += beat
    x += rng.normal(0, .004, len(x))
    return x.astype(np.float32), where


SHAPES = ('ACBC', 'AACBCC', 'ABCACBC', 'DACBCD', 'ACDCBC')


def synthetic(n=10):
    """{hit: share of songs whose first moment lies in a chorus, near: share starting within a bar of its start}."""
    hits = near = 0
    for i in range(n):
        shape = SHAPES[i % len(SHAPES)]
        bpm = 96 + 8 * (i % 6)
        x, where = song(shape, seed=i, bpm=bpm, silence_s=i % 3)
        found = [m for m in moments.find(x) if m['kind'] == 'moment']
        if not found:
            continue
        t = found[0]['start_s']
        bar = 4 * 60 / bpm
        choruses = [start for s, start in where if s == 'C']
        length = 8 * bar
        if any(c - bar <= t <= c + length - moments.LENGTH_S for c in choruses):
            hits += 1
        if any(abs(t - c) <= bar for c in choruses):
            near += 1
    return {'songs': n, 'hit': round(hits / n, 3), 'near': round(near / n, 3), 'version': moments.VERSION}


def heat_percentiles(found, heat):
    """{kind: [percentile per recording]} of each moment's heat among every passage's heat in its recording."""
    out = {}
    for vid, answer in found.items():
        curve = (heat.get(vid) or {}).get('heatmap')
        if not curve:
            continue
        duration = answer.get('duration') or max((b['end_time'] for b in curve if isinstance(b, dict) and
                                                  isinstance(b.get('end_time'), (int, float))), default=0)
        if not duration:
            continue
        starts = np.arange(0, max(0., duration - moments.LENGTH_S), .5)
        every = moments.heat_at(curve, starts)
        if every is None:
            continue
        signature = 0
        for m in answer.get('moments') or []:
            value = moments.heat_at(curve, [m['start_s']])[0]
            if m['kind'] == 'head':
                kind = 'head'
            else:
                signature += 1
                kind = f'moment{signature}'
            # mid-rank: a passage as hot as most others ranks in their middle, not at their top
            out.setdefault(kind, []).append(float(np.mean(every < value) + .5 * np.mean(np.isclose(every, value))))
    return out


def _read(path):
    with open(path, encoding='utf-8') as file:
        return json.load(file)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['synthetic']:
        print(json.dumps(synthetic(int(argv[1]) if len(argv) > 1 else 10)))
    elif argv[:1] == ['heatmap'] and len(argv) == 3:
        found, heat = (_read(p) for p in argv[1:])
        result = heat_percentiles(found, heat)
        print(json.dumps({k: {'n': len(v), 'median': round(float(np.median(v)), 3),
                              'top_fifth': round(float(np.mean(np.array(v) >= .8)), 3)} for k, v in result.items()}))
    else:
        print(__doc__)


if __name__ == '__main__':
    main()
