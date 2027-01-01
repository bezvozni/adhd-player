"""Passages a recording comes back to: a chorus, a hook, a riff (the 'repeats' source of moments.find).

The recording is cut into quarter-second frames; each frame gets a pitch-class profile (which notes sound: harmony and
melody) and a spectral shape (the timbre), smoothed over a second. A section that comes back later has frames like
its own at a fixed lag, so the self-similarity matrix shows a bright diagonal stripe for every return. A passage of
`length` seconds scores by how strongly and how often it recurs, times how loud it is against the recording's loudest
part, and a little more when it starts on a boundary (the two seconds before it sound unlike its first two), so that
it begins where its section begins. numpy only.
"""
import numpy as np

RATE = 11025                 # Hz: pitch classes up to 4 kHz and the timbre bands
HOP = 0.25                   # s per frame
FFT = 4096                   # samples per frame's spectrum (0.37 s), so low notes still fall in separate bins
MIN_LAG_S = 4.0              # a repeat closer than this is the same section going on, not a return
REPEAT_W, BOUNDARY_W = .75, .25
SILENT_DB = -45.0            # a passage this quiet on average is no moment, however it repeats


def _unit(m):
    return m / (np.linalg.norm(m, axis=-1, keepdims=True) + 1e-9)


def _box(a, n):
    """Mean of a over each window of n consecutive values along axis 0 (len(a)-n+1 rows)."""
    c = np.concatenate([np.zeros((1,) + a.shape[1:]), np.cumsum(a, axis=0, dtype=np.float64)])
    return (c[n:] - c[:-n]) / n


def features(samples):
    """(frame features, frame loudness in dB): unit rows of 12 pitch classes and 16 timbre bands, 1 s smoothed.

    Frame i starts at i*HOP s (the hop is rounded down to whole samples: 0.08 s of drift in 15 minutes) and its
    window reaches 0.37 s further, so a time read from a frame is slightly early: the safe side for a cut."""
    samples = np.asarray(samples, dtype=np.float32)
    hop = int(HOP * RATE)
    if len(samples) < FFT:
        return np.zeros((0, 28), np.float32), np.zeros(0, np.float32)
    n = 1 + (len(samples) - FFT) // hop
    window = np.hanning(FFT).astype(np.float32)
    freqs = np.fft.rfftfreq(FFT, 1 / RATE)
    tonal = (freqs >= 80) & (freqs <= 4000)
    pitch = np.round(12 * np.log2(freqs[tonal] / 440.0)).astype(int) % 12
    edges = np.geomspace(40, RATE / 2, 17)
    band_of = np.digitize(freqs, edges) - 1
    chroma = np.zeros((n, 12), np.float32)
    bands = np.zeros((n, 16), np.float32)
    rms = np.zeros(n, np.float32)
    for start in range(0, n, 256):   # a few hundred frames at a time: a long mix stays within memory
        rows = np.arange(start, min(n, start + 256))
        idx = np.arange(FFT)[None, :] + hop * rows[:, None]
        chunk = samples[idx]
        power = np.abs(np.fft.rfft(chunk * window, axis=1)) ** 2
        tp = power[:, tonal]
        for pc in range(12):
            chroma[rows, pc] = tp[:, pitch == pc].sum(axis=1)
        for b in range(16):
            bands[rows, b] = power[:, band_of == b].sum(axis=1)
        middle = chunk[:, FFT // 2 - hop // 2:FFT // 2 + hop // 2]
        rms[rows] = np.sqrt(np.mean(middle ** 2, axis=1))
    chroma = np.log1p(chroma / (chroma.max(axis=1, keepdims=True) + 1e-12) * 100)
    timbre = 10 * np.log10(bands + 1e-10)
    timbre -= timbre.mean(axis=1, keepdims=True)
    f = np.concatenate([_unit(chroma - chroma.mean(axis=1, keepdims=True)), .7 * _unit(timbre)], axis=1)
    k = 4   # 1 s moving average: a section's character, not its single notes
    f = np.stack([np.convolve(col, np.ones(k) / k, mode='same') for col in f.T], 1)
    return _unit(f).astype(np.float32), (20 * np.log10(np.maximum(rms, 1e-5))).astype(np.float32)


def scores(f, loud, length_s):
    """Per start frame: (score 0-1, repeat 0-1, boundary 0-1, loudness 0-1) of the passage of length_s from there."""
    n, length = len(f), int(round(length_s / HOP))
    starts = n - length + 1
    if starts <= 0:
        return (np.zeros(0),) * 4
    sim = f @ f.T
    first = int(MIN_LAG_S / HOP)
    # Every 4th row of the upper triangle: the same percentile as the whole, without n² indices for a long mix.
    off = np.concatenate([sim[i, i + first:] for i in range(0, max(0, n - first), 4)] or [np.zeros(0)])
    repeat = np.zeros(starts)
    if off.size:
        floor = float(np.percentile(off, 75))   # a return must be clearly more alike than the recording on the whole
        for lag in range(first, n - length + 1):
            block = _box(np.diagonal(sim, lag), length)       # the passage at t against the one at t+lag
            gain = np.maximum(block - floor, 0)
            repeat[:len(block)] += gain
            repeat[lag:lag + len(block)] += gain
        repeat /= repeat.max() + 1e-9
    level = _box(loud, length)[:starts]
    loudness = np.clip((level - (float(np.percentile(loud, 95)) - 15)) / 12, 0, 1) * (level > SILENT_DB)
    k = int(2 / HOP)
    boundary = np.zeros(starts)
    if n > 2 * k:
        means = _unit(_box(f, k))                        # means[i]: frames i .. i+k-1
        t = np.arange(k, min(starts, len(means)))
        boundary[t] = 1 - np.sum(means[t - k] * means[t], axis=1)
        boundary /= boundary.max() + 1e-9
    return (REPEAT_W * repeat + BOUNDARY_W * boundary) * loudness, repeat, boundary, loudness


def onset_s(loud):
    """Where sound begins: the first frame within 25 dB of the recording's typical level (and over -45 dB)."""
    if not len(loud):
        return 0.
    audible = np.flatnonzero(loud >= max(SILENT_DB, float(np.percentile(loud, 60)) - 25))
    return float(audible[0]) * HOP if audible.size else 0.
