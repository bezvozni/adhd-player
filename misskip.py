"""M54 (The owner 2026-12-02): suspected misskip.

"ещё нужно такое понятие как подозрение на миссскип ... когда алгоритм подозревает, что пропуск был слишком
преждевременным и пользователь не успел понять что слушает, например тишина в начале трека".

A skip is suspected when the listener could not have heard enough sound to judge the track:
    the page reports that no audio range played at all          -> 1.0 (buffering / pre-audio skip)
    skipped while the track was still silent (known onset > 0)  -> 0.95
    under RECOGNITION_MS of audible sound (known onset)         -> 0.9 falling linearly to 0 at JUDGE_MS
Anything else is a judged skip: 0, penalised as before. Without a measured onset (the track was not analysed) a
short dwell alone is NOT a misskip: rapid deliberate skipping must keep teaching the selection (M20/M30).

At SUSPECT or above the skip's negative score is softened by (1 - suspicion), no YouTube Music DISLIKE is sent and
the track is not written to the permanent disliked memory, so it stays eligible for another try.
"""
import math

RECOGNITION_MS = 250   # below this much audible sound people rarely recognise even the genre
JUDGE_MS = 1000        # from here on a skip counts as a judgement of the sound
SUSPECT = 0.5


def _number(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def heard_window(event):
    """(start_ms, heard_ms) of the first continuous played range, falling back to dwell from 0."""
    ranges = event.get('played')
    if ranges == []:
        return 0.0, 0.0
    if isinstance(ranges, list) and ranges and isinstance(ranges[0], list) and len(ranges[0]) == 2:
        start, end = (_number(v) for v in ranges[0])
        if start is not None and end is not None and 0 <= start <= end:
            return start * 1000, (end - start) * 1000
    dwell = _number(event.get('dwell'))
    if dwell is None:
        dwell = _number(event.get('pos'))
    return (0.0, max(0.0, dwell) * 1000) if dwell is not None else (0.0, None)


def suspicion(start_ms, heard_ms, onset_ms=None, no_audio=False):
    """Return (score 0..1, reason) for a skip after `heard_ms` of playback that started at `start_ms`."""
    if no_audio:
        return 1.0, 'no sound played'
    if heard_ms is None or onset_ms is None:
        return 0.0, ''
    audible = start_ms + heard_ms - max(start_ms, onset_ms)
    if audible <= 0 and onset_ms > start_ms:
        return 0.95, f'skipped during the silent intro ({onset_ms / 1000:.1f} s of silence)'
    if audible < JUDGE_MS:
        share = max(0.0, audible - RECOGNITION_MS) / (JUDGE_MS - RECOGNITION_MS)
        return round(0.9 * (1 - share), 3), f'only {max(audible, 0):.0f} ms of audible sound'
    return 0.0, ''


def for_event(con, event, onset_lookup):
    """Suspicion for a manual skip event; other events are never misskips."""
    kind = event.get('kind')
    if kind not in ('alt_x', 'early') or (kind == 'early' and not event.get('manual_switch')):
        return 0.0, ''
    start, heard = heard_window(event)
    return suspicion(start, heard, onset_lookup(con, event.get('videoId') or ''), no_audio=event.get('played') == [])


def soften(reward, score):
    """A suspected misskip keeps only (1 - suspicion) of a negative score."""
    return reward * (1 - score) if reward < 0 and score >= SUSPECT else reward
