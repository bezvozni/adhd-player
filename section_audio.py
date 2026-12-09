"""Local acoustic landmarks. Offsets are in seconds from the start of the recording."""
import numpy as np


def _beats(samples, rate):
    hop = max(1, round(.02 * rate))
    frames = samples[:len(samples) // hop * hop].reshape(-1, hop)
    levels = np.sqrt(np.mean(frames * frames, axis=1))
    peak = levels.max()
    if peak < 1e-5:
        return []
    levels /= peak
    rise = np.diff(levels, prepend=levels[0])
    peaks = np.flatnonzero((rise[1:-1] > .065) & (rise[1:-1] >= rise[:-2]) &
                           (rise[1:-1] > rise[2:])) + 1
    # Keep one onset per attack. Require three regularly spaced attacks, so
    # a lone burst or an abrupt volume edit does not qualify as a beat entry.
    onsets = []
    for i in peaks:
        if onsets and i - onsets[-1] < 7:
            if rise[i] > rise[onsets[-1]]:
                onsets[-1] = i
        else:
            onsets.append(i)
    hits = []
    for i, j, k in zip(onsets, onsets[1:], onsets[2:]):
        period = j - i
        if 10 <= period <= 75 and abs(k - j - period) <= max(2, period * .16):
            before = levels[max(0, i - 100):i]
            change = max(0., levels[i:j].max() - (before.mean() if len(before) else 0.))
            strength = min(1., .6 * rise[i] + .4 * change)
            if strength >= .16 and (not hits or i - hits[-1][0] > 300):
                hits.append((i, strength))
    return [(round(i * hop / rate, 3), "beat_accent", strength) for i, strength in hits]


def _sections(samples, rate):
    # Four short spectra per second avoid a full spectrogram on long tracks.
    hop = max(1, round(rate / 4))
    width = min(1024, hop)
    count = 1 + (len(samples) - width) // hop
    if count < 64 or width < 16:
        return []
    frames = np.lib.stride_tricks.sliding_window_view(samples, width)[::hop]
    bands = np.unique(np.round(np.geomspace(1, width // 2, 24)).astype(int))
    bands = np.r_[0, bands]
    signature = np.empty((len(frames), len(bands)), dtype=np.float32)
    window = np.hanning(width)
    for start in range(0, len(frames), 256):
        batch = frames[start:start + 256] * window
        power = abs(np.fft.rfft(batch)) ** 2
        shape = np.sqrt(np.add.reduceat(power, bands, axis=1))
        signature[start:start + len(batch)] = shape / np.maximum(np.linalg.norm(shape, axis=1)[:, None], 1e-5)

    span = 24  # six seconds of similar timbral movement
    kernel = np.full(span, 1. / span)
    motion = np.linalg.norm(np.diff(signature, axis=0, prepend=signature[:1]), axis=1)
    variation = np.convolve(motion, kernel, mode="valid")
    strongest = np.zeros(len(variation))
    for lag in range(32, min(720, len(variation) - 1) + 1):  # return 8 s to 3 min later
        distance = np.linalg.norm(signature[lag:] - signature[:-lag], axis=1)
        error = np.convolve(distance, kernel, mode="valid")
        movement = np.minimum(variation[lag:], variation[:-lag])
        # A constant drone or silence repeats by definition, but supplies no
        # distinctive phrase. Demand movement above noise and relative agreement.
        score = np.where(movement > .095, 1. - error / np.maximum(movement, .001), 0.)
        strongest[lag:] = np.maximum(strongest[lag:], score)
    possible = np.flatnonzero(strongest >= .68)
    if not len(possible):
        return []
    groups = np.split(possible, np.flatnonzero(np.diff(possible) > span) + 1)
    return [(round(float(group[0]) * hop / rate, 3), "repeated_section", strongest[group].max()) for group in groups]


def markers(samples, rate):
    """Suggest seek positions from normalized mono or frame-major stereo PCM."""
    if not np.isfinite(rate) or rate < 1000:
        return []
    samples = np.asarray(samples, dtype=np.float32)
    if samples.ndim == 2 and samples.shape[1]:
        samples = samples.mean(axis=1)
    if samples.ndim != 1 or len(samples) < 3 * rate or not np.isfinite(samples).all():
        return []
    results = _beats(samples, rate) + _sections(samples, rate)
    return [dict(offset=offset, kind=kind, strength=round(float(strength), 4))
            for offset, kind, strength in sorted(results)]
