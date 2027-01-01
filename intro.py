"""Acoustic prefixes and measured early listening for the local music player."""

import json
import math
import subprocess

import numpy as np

import ffmpeg_tool


PREFIXES = (.12, .25, .5, 1., 2., 4., 8.)
RATE = 12000
VERSION = 3
TRAITS = ("timbre", "dynamics", "pulse")


def signature(samples):
    """Describe the sound actually available in each consecutive prefix."""
    samples = np.asarray(samples, dtype=np.float32)[:int(PREFIXES[-1] * RATE)]
    if samples.size < int(PREFIXES[-1] * RATE) or not np.isfinite(samples).all():
        return None
    frequencies = np.fft.rfftfreq(384, 1 / RATE)
    bands = [(frequencies >= low) & (frequencies < high)
             for low, high in ((0, 150), (150, 500), (500, 2000), (2000, RATE / 2 + 1))]
    window = np.hanning(384)
    prefixes = []
    for seconds in PREFIXES:
        portion = samples[:int(seconds * RATE)]
        frames = np.lib.stride_tricks.sliding_window_view(portion, 384)[::192]
        power = abs(np.fft.rfft(frames * window)) ** 2
        spectral = np.sqrt(np.array([power[:, band].mean(axis=0).sum() for band in bands]))
        spectral /= max(spectral.sum(), 1e-8)
        levels = np.sqrt(np.mean(frames ** 2, axis=1))
        levels /= max(float(np.max(levels)), .001)
        dynamics = [part.mean() for part in np.array_split(levels, 4)]
        changes = abs(np.diff(levels))
        shape = power / np.maximum(power.sum(axis=1, keepdims=True), 1e-8)
        flux = np.abs(np.diff(shape, axis=0)).sum(axis=1) / 2
        pulse = [changes.mean(), changes.max(), flux.mean(), flux.max()]
        prefixes.append([spectral, dynamics, pulse])
    return np.asarray(prefixes, dtype=np.float32)


def moments(samples):
    """Find separated audible transitions with a sustained section after them."""
    hop = RATE // 4
    frames = samples[:samples.size // hop * hop].reshape(-1, hop)
    span = 8
    if len(frames) < 4 * 20:
        return []
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    db = 20 * np.log10(np.maximum(rms, .0001))
    brightness = np.sqrt(np.mean(np.diff(frames, axis=1) ** 2, axis=1)) / np.maximum(rms, .001)
    pulse = np.abs(np.diff(db, prepend=db[0]))
    average = lambda a: np.convolve(a, np.ones(span) / span, mode="valid")
    levels, tone, movement = map(average, (db, brightness, pulse))
    lift = np.clip((levels[span:] - levels[:-span]) / 13, 0, 1)
    change = np.clip(abs(tone[span:] - tone[:-span]) / .35, 0, 1)
    rhythm = np.clip((movement[span:] - movement[:-span]) / 4, 0, 1)
    strength = .57 * lift + .31 * change + .12 * rhythm
    qualify = levels[span:] >= max(-42, np.percentile(db, 60) - 4)
    offsets = (np.arange(len(strength)) + span) * 250
    qualify &= (offsets >= 8000) & (offsets <= len(frames) * 250 - 10000)
    peaks = []
    for i in np.argsort(-strength, kind="stable"):
        offset = int(offsets[i])
        if strength[i] < .38:
            break
        if qualify[i] and all(abs(offset - previous) >= 9000 for previous, _, _ in peaks):
            vector = signature(samples[offset * RATE // 1000:])
            if vector is not None:
                peaks.append((offset, round(float(strength[i]), 6), vector))
            if len(peaks) == 3:
                break
    return peaks


ONSET_FLOOR_DB = -45  # M54: quieter than this (or 25 dB under the track's typical level) is "nothing to hear yet"


def audible_onset_ms(samples):
    """Milliseconds of silence or near-silence before the first audible quarter second (M54)."""
    samples = np.asarray(samples, dtype=np.float32)
    hop = RATE // 4
    frames = samples[:samples.size // hop * hop].reshape(-1, hop)
    if not len(frames) or not np.isfinite(frames).all():
        return None
    db = 20 * np.log10(np.maximum(np.sqrt(np.mean(frames ** 2, axis=1)), .00001))
    audible = np.flatnonzero(db >= max(ONSET_FLOOR_DB, float(np.percentile(db, 60)) - 25))
    return int(audible[0]) * 250 if audible.size else None


def analyze(path, ffmpeg):
    opening, highlights, _ = analyze_full(path, ffmpeg)
    return opening, highlights


def _analyze_samples(samples):
    """(opening, highlights, onset_ms, decoded_seconds) of decoded mono PCM, the same for a file and for bytes."""
    opening = signature(samples)
    return (opening, moments(samples) if opening is not None else [], audible_onset_ms(samples),
            float(samples.size) / RATE if samples.size else None)


def analyze_full(path, ffmpeg):
    """Opening signature, strong moments and the audible onset of one local file."""
    try:
        result = subprocess.run([str(ffmpeg), "-nostdin", "-v", "error", "-i", str(path), "-vn",
                                 "-t", "600", "-ac", "1", "-ar", str(RATE),
                                 "-f", "f32le", "pipe:1"], capture_output=True, timeout=12,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True)
        return _analyze_samples(np.frombuffer(result.stdout, dtype="<f4"))[:3]
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, [], None


def analyze_bytes_with_duration(data, ffmpeg):
    """Analyze bounded in-memory audio and return (opening, highlights, onset_ms, decoded_seconds) in one ffmpeg pass."""
    try:
        result = subprocess.run([str(ffmpeg), "-v", "error", "-i", "pipe:0", "-vn",
                                 "-t", "600", "-ac", "1", "-ar", str(RATE),
                                 "-f", "f32le", "pipe:1"], input=data, capture_output=True, timeout=12,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True)
        return _analyze_samples(np.frombuffer(result.stdout, dtype="<f4"))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, [], None, None


def ensure(con):
    con.execute("""create table if not exists intro_signature(
        audio_key text not null, version integer not null, features blob not null,
        primary key(audio_key,version)) without rowid""")
    con.execute("""create table if not exists intro_track(
        videoId text primary key, audio_key text not null) without rowid""")
    con.execute("""create table if not exists intro_moment(
        audio_key text not null, version integer not null, offset_ms integer not null,
        prominence real not null, features blob not null,
        primary key(audio_key,version,offset_ms)) without rowid""")
    con.execute("""create table if not exists intro_onset(
        audio_key text primary key, onset_ms integer not null) without rowid""")
    con.execute("""create table if not exists intro_exposure(
        id integer primary key, queue_id integer not null unique, videoId text not null,
        audio_key text, heard_ms integer not null, outcome text not null, offset_ms integer not null default 0,
        exploratory integer, observed_at text)""")
    columns = {item[1] for item in con.execute("pragma table_info(intro_exposure)")}
    if "offset_ms" not in columns:
        con.execute("alter table intro_exposure add column offset_ms integer not null default 0")
    if "exploratory" not in columns:
        con.execute("alter table intro_exposure add column exploratory integer")
    if "observed_at" not in columns:
        con.execute("alter table intro_exposure add column observed_at text")


def cache(con, video_id, audio_key, vector, highlights=(), onset_ms=None):
    ensure(con)
    if audio_key and onset_ms is not None:
        con.execute("insert or replace into intro_onset values(?,?)", (audio_key, int(onset_ms)))
    if vector is None or not audio_key:
        con.execute("delete from intro_track where videoId=?", (video_id,))
        return
    con.execute("insert or ignore into intro_signature values(?,?,?)",
                (audio_key, VERSION, vector.astype("<f4").tobytes()))
    con.executemany("insert or ignore into intro_moment values(?,?,?,?,?)", [
        (audio_key, VERSION, offset, prominence, features.astype("<f4").tobytes())
        for offset, prominence, features in highlights
    ])
    con.execute("""insert into intro_track values(?,?) on conflict(videoId)
                   do update set audio_key=excluded.audio_key""", (video_id, audio_key))


def exposure(event):
    """Only report continuous sound from the beginning or a planned highlight."""
    if event.get("halfskip") or str(event.get("videoId", "")).startswith("tt:"):
        return None
    kind = event.get("kind")
    if kind not in ("end", "like", "alt_x") and (kind != "early" or not event.get("manual_switch")):
        return None
    ranges = event.get("played")
    if not isinstance(ranges, list) or not ranges or not isinstance(ranges[0], list) or len(ranges[0]) != 2:
        return None
    start, end = ranges[0]
    if not all(type(value) in (float, int) and math.isfinite(value) for value in (start, end)):
        return None
    if not 0 <= start < end:
        return None
    offset = 0
    if start > .1:
        moment = event.get("start_moment")
        if type(moment) not in (int, float) or not math.isfinite(moment) or moment < 8 or abs(start - moment) > .15:
            return None
        offset = round(moment * 1000)
    # Clock sampling can split continuous playback into nearby ranges (up to 25 ms here).
    # Sum observed coverage; do not fill even those small missing intervals.
    cursor, heard = start, 0.
    for interval in ranges:
        if not isinstance(interval, list) or len(interval) != 2:
            break
        left, right = interval
        if not all(type(value) in (float, int) and math.isfinite(value) for value in interval):
            break
        if not 0 <= left < right or left > cursor + .025:
            break  # A meaningful seek gap ends evidence for this opening/highlight.
        heard += max(0., right - max(cursor, left))
        cursor = max(cursor, right)
    return offset, round(min(60, heard) * 1000)


def observe(con, event):
    observed = exposure(event)
    queue_id, video_id = event.get("queue_id"), event.get("videoId")
    if observed is None or type(queue_id) is not int or queue_id == 0 or not video_id:
        return
    ensure(con)
    row = con.execute("select audio_key from intro_track where videoId=?", (video_id,)).fetchone()
    audio_key = row[0] if row else None
    offset, heard = observed
    if offset and not con.execute("select 1 from intro_moment where audio_key=? and version=? and offset_ms=?",
                                  (audio_key, VERSION, offset)).fetchone():
        return
    exploratory = event.get('exploratory')
    con.execute("""insert or ignore into intro_exposure(queue_id,videoId,audio_key,heard_ms,outcome,offset_ms,exploratory,observed_at)
                   values(?,?,?,?,?,?,?,datetime('now'))""", (queue_id, video_id, audio_key, heard, event["kind"], offset, exploratory))


def onset(con, video_id):
    """Known audible onset in ms for a track, or None (M54)."""
    ensure(con)
    row = con.execute("""select o.onset_ms from intro_track t join intro_onset o using(audio_key)
                         where t.videoId=?""", (video_id,)).fetchone()
    return row[0] if row else None


def _features(blob):
    return np.frombuffer(blob, dtype="<f4").reshape(len(PREFIXES), len(TRAITS), 4)


def openings(con, video_ids):
    if not video_ids or not con.execute("select 1 from sqlite_master where name='intro_track'").fetchone():
        return {}
    rows = con.execute('''select t.videoId,s.features from intro_track t join intro_signature s using(audio_key)
        where s.version=? and t.videoId in (select value from json_each(?))''', (VERSION, json.dumps(list(video_ids)))).fetchall()
    return {vid: _features(blob)[PREFIXES.index(2.)] for vid, blob in rows}


def mood_evidence(con, video_id):
    """Expose measured summaries from the opening and detected transitions."""
    row = con.execute('''select t.audio_key,s.features,s.version from intro_track t join intro_signature s using(audio_key)
        where t.videoId=? and s.version in (?,?) order by s.version desc limit 1''', (video_id, VERSION, VERSION-1)).fetchone()
    if not row:
        return None
    highlights = con.execute('''select features from intro_moment where audio_key=? and version=?
        order by prominence desc limit 2''', (row[0], row[2])).fetchall()
    def segment(blob):
        spectrum, dynamics, pulse = np.frombuffer(blob, dtype='<f4')[-12:].reshape(3, 4)
        return {'bass_share': round(float(spectrum[0]), 3),
                'high_frequency_share': round(float(spectrum[3]), 3),
                'average_level_relative_to_peak': round(float(dynamics.mean()), 3),
                'average_level_change': round(float(pulse[0]), 3),
                'average_spectral_change': round(float(pulse[2]), 3)}
    return {'opening_8_seconds': segment(row[1]), 'after_transitions_8_seconds': [segment(blob) for (blob,) in highlights]}


def scores(con, video_ids, probe=False):
    """Compare heard prefixes and choose a start within each candidate."""
    if not video_ids or not con.execute("select 1 from sqlite_master where name='intro_moment'").fetchone():
        return {}
    columns = {r[1] for r in con.execute('pragma table_info(intro_exposure)')}
    fresh = "or e.observed_at >= datetime('now','-20 minutes')" if 'observed_at' in columns else ''
    history = con.execute(f"""select e.heard_ms,e.outcome,coalesce(s.features,m.features),coalesce(e.exploratory,e.queue_id<0) from intro_exposure e
        left join intro_signature s on s.audio_key=e.audio_key and s.version=? and e.offset_ms=0
        left join intro_moment m on m.audio_key=e.audio_key and m.version=? and m.offset_ms=e.offset_ms
        where e.outcome in ('like','end') {fresh}
        order by e.id desc limit 48""", (VERSION, VERSION)).fetchall()
    early = [ms / 1000 for ms, kind, _, _ in history if kind in ("early", "alt_x") and 0 < ms <= 15000]
    baseline = float(np.median(early)) if len(early) >= 4 else 4.
    evidence = [(ms / 1000, kind, blob, exploring) for ms, kind, blob, exploring in history
                if blob and ms >= PREFIXES[0] * 1000]
    if not evidence and not probe:
        return {}
    candidates = []
    for start in range(0, len(video_ids), 400):
        ids = video_ids[start:start + 400]
        where = " where s.version=? and t.videoId in (" + ",".join("?" * len(ids)) + ")"
        candidates.extend(con.execute("""select t.videoId,0,0,s.features from intro_track t
            join intro_signature s using(audio_key)""" + where, (VERSION, *ids)))
        if probe:
            candidates.extend(con.execute("""select t.videoId,s.offset_ms,s.prominence,s.features from intro_track t
                join intro_moment s using(audio_key)""" + where, (VERSION, *ids)))
    if not candidates:
        return {}
    matrix = np.stack([_features(blob) for _, _, _, blob in candidates])
    impact = np.zeros(len(candidates))
    confidence = np.zeros(len(candidates))
    traits = np.zeros((len(candidates), len(TRAITS)))
    for age, (heard, kind, blob, exploring) in enumerate(evidence):
        window = max(i for i, seconds in enumerate(PREFIXES) if seconds <= heard)
        contrast = np.clip(math.log((heard + .25) / (baseline + .25)), -1, 1)
        if exploring and kind in ('early', 'alt_x') and heard > max(baseline * 1.2, baseline + .12):
            # A brief audible hold during a search pass is weak positive evidence for the sound heard.
            contrast = max(float(contrast), .05 + .40 * min(1., (heard - PREFIXES[0]) / .88))
        if kind == "like":
            contrast = max(.6, contrast)
        distances = np.mean(abs(matrix[:, window] - _features(blob)[window]), axis=2)
        strength = np.clip(1 - distances.mean(axis=1) / .28, 0, 1) ** 2 * (.94 ** age)
        impact += strength * contrast
        confidence += strength
        traits += np.clip(1 - distances / .35, 0, 1) * abs(strength * contrast)[:, None]
    impact *= .08 / (2 + confidence)
    best = {}
    for i, (vid, offset, prominence, _) in enumerate(candidates):
        merit = impact[i] + .018 * prominence
        if vid not in best or merit > best[vid][0]:
            trait = TRAITS[int(np.argmax(traits[i]))] if abs(impact[i]) >= .000001 else None
            best[vid] = (merit, float(impact[i]), trait, offset / 1000 if offset else None)
    return {vid: (impact, trait, offset) for vid, (_, impact, trait, offset) in best.items() if trait or offset}


def seed(con, recordings, ffmpeg):
    """Index existing complete local files in the background, one file at a time."""
    ensure(con)
    count = 0
    for vid, path in recordings:
        import music
        if not music.preparation_allowed():
            break
        if vid.startswith("tt:"):
            continue
        try:
            key = json.loads(path.with_name("source.json").read_text(encoding="utf-8"))["sha256"]
        except (OSError, UnicodeError, ValueError, KeyError, TypeError):
            continue
        if con.execute("""select 1 from intro_track t join intro_signature s using(audio_key)
                       where t.videoId=? and s.audio_key=? and s.version=?""", (vid, key, VERSION)).fetchone():
            continue
        vector, highlights, onset = analyze_full(path, ffmpeg)
        if vector is None:
            continue
        with con:
            if con.execute("select 1 from local_audio where videoId=? and path=? and state='ready'",
                           (vid, str(path))).fetchone():
                cache(con, vid, key, vector, highlights, onset)
                count += 1
    return count


def index_ready():
    from contextlib import closing

    import local_audio
    import music

    with closing(music.db()) as db:
        # A row stored outside music storage (a database copied from another folder) is skipped, not raised (#249).
        stored = [(vid, local_audio._stored_path(path)) for vid, path in
                  db.execute("select videoId,path from local_audio where state='ready' and path is not null")]
        files = [(vid, path) for vid, path in stored if path is not None]
        return {"indexed": seed(db, files, ffmpeg_tool.ffmpeg()), "files": len(files)}


def maintain():
    """Resume idle sound indexing after listening; never start a bulk file in battle."""
    import time
    import music
    while True:
        if music.preparation_allowed():
            try:
                index_ready()
            except Exception as error:
                music.log('intro: indexing failed', type(error).__name__)
        time.sleep(5)


if __name__ == "__main__":
    print(json.dumps(index_ready()))
