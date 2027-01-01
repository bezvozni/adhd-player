"""Beats and strong beats (downbeats), so that a moment starts on the music (the 'beats' source of moments.find).

The owner, 2027-01-01, pointed at strong beats. A part that starts between beats sounds cut; one that starts on
the first beat of a bar sounds like the music begins there.

  onset envelope  positive change of the log spectrum, frame by frame (23 ms), minus its local mean
  tempo           the autocorrelation peak between 60 and 190 BPM, weighted towards 120 BPM (a listener's beat)
  beats           dynamic programming (D. Ellis, "Beat tracking by dynamic programming", 2007): each beat sits on a
                  strong onset about one period after the previous one
  downbeats       of the four phases of the beats, the one whose beats carry the most low-frequency onset (the kick and
                  the bass change on the bar); a guess, fine for 4/4, the common case
numpy only.
"""
import numpy as np

RATE = 11025
HOP = 256                    # samples: 23 ms
FFT = 1024
BPM_LOW, BPM_HIGH, BPM_PRIOR = 60., 190., 120.
TIGHTNESS = 100.             # how strictly a beat follows the period (Ellis's alpha)
BAR = 4


def envelope(samples):
    """(onset strength per frame, its low-frequency part, frames per second)."""
    samples = np.asarray(samples, dtype=np.float32)
    if len(samples) < FFT * 4:
        return np.zeros(0), np.zeros(0), RATE / HOP
    n = 1 + (len(samples) - FFT) // HOP
    window = np.hanning(FFT).astype(np.float32)
    freqs = np.fft.rfftfreq(FFT, 1 / RATE)
    low = freqs < 200
    flux, bass = np.zeros(n), np.zeros(n)
    previous = None
    for start in range(0, n, 2048):
        rows = np.arange(start, min(n, start + 2048))
        idx = np.arange(FFT)[None, :] + HOP * rows[:, None]
        spec = np.log1p(1000 * np.abs(np.fft.rfft(samples[idx] * window, axis=1)))
        before = np.vstack([spec[:1] if previous is None else previous, spec[:-1]])
        rise = np.maximum(spec - before, 0)
        flux[rows], bass[rows] = rise.mean(axis=1), rise[:, low].mean(axis=1)
        previous = spec[-1:]
    fps = RATE / HOP
    k = int(fps)   # a second's mean: the onsets stand out from the texture
    smooth = lambda a: np.maximum(a - np.convolve(a, np.ones(k) / k, mode='same'), 0)
    flux, bass = smooth(flux), smooth(bass)
    return flux / (flux.std() + 1e-9), bass / (bass.std() + 1e-9), fps


def tempo(env, fps):
    """The beat period in frames, or None without a clear pulse."""
    if len(env) < fps * 8:
        return None
    lags = np.arange(int(fps * 60 / BPM_HIGH), int(fps * 60 / BPM_LOW) + 1)
    e = env - env.mean()
    ac = np.array([np.dot(e[:-lag], e[lag:]) / (len(e) - lag) for lag in lags])
    bpm = 60 * fps / lags
    weight = np.exp(-.5 * (np.log2(bpm / BPM_PRIOR) / .9) ** 2)
    best = int(np.argmax(ac * weight))
    return float(lags[best]) if ac[best] > 0 else None


def beats(env, period):
    """Beat frames by dynamic programming over the onset envelope."""
    n = len(env)
    if not n or not period:
        return np.zeros(0, int)
    score, back = env.astype(np.float64).copy(), np.full(n, -1)
    lo, hi = int(round(period / 2)), int(round(period * 2))
    offsets = np.arange(lo, hi + 1)
    penalty = -TIGHTNESS * np.log(offsets / period) ** 2
    for t in range(lo, n):
        prev = t - offsets
        ok = prev >= 0
        cand = score[prev[ok]] + penalty[ok]
        i = int(np.argmax(cand))
        if cand[i] > 0:
            score[t] += cand[i]
            back[t] = prev[ok][i]
    # the last beat: the best score in the final period
    t = int(n - period + np.argmax(score[int(n - period):])) if n > period else int(np.argmax(score))
    out = [t]
    while back[t] >= 0:
        t = int(back[t])
        out.append(t)
    return np.array(out[::-1], int)


def grid(samples):
    """(beat times in s, downbeat times in s); empty arrays when the recording has no clear pulse."""
    env, bass, fps = envelope(samples)
    period = tempo(env, fps)
    found = beats(env, period)
    if len(found) < BAR * 4:
        return np.zeros(0), np.zeros(0)
    strength = [bass[found[p::BAR]].mean() + .5 * env[found[p::BAR]].mean() for p in range(BAR)]
    down = found[int(np.argmax(strength))::BAR]
    at = lambda frames: (frames * HOP + FFT / 2) / RATE   # a frame's time is its window's middle
    return at(found), at(down)


def snap(t, downbeats, beats_s, reach=None):
    """t moved to the nearest strong beat (then beat) within reach seconds; t itself when none is near."""
    for times, default in ((downbeats, 1.2), (beats_s, .4)):
        if len(times):
            i = int(np.argmin(np.abs(times - t)))
            if abs(times[i] - t) <= (default if reach is None else reach):
                return float(times[i])
    return float(t)
