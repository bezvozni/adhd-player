# -*- coding: utf-8 -*-
"""Retention game (The owner 25.10): "идёт ожесточённая игра между потребителем и системой: потребитель листает через
Alt+X, а система отчаянно пытается его удержать" + "слушать продолжительность моей задержки на треке".

Score of one move = how long he really stayed on the track (dwell: seconds actually played; a seek forward with the
first Alt+X does not count as listening):
    reward = 2 * min(1, ln(1 + dwell/10) / ln(13)) - 1      0 s -> -1, 5 s -> -0.67, 30 s -> +0.12, 60 s -> +0.57,
                                                            2 min and more -> +1;  heard to the end -> +1;
    the second Alt+X (thrown away on purpose) caps it at -0.6; a first Alt+X (jumped forward) costs 0.2.
    M49 (The owner 2026-12-02): past 30% of the track actually heard, any negative score shrinks steeply
    (x ((1 - heard) / 0.7) ** 3: 50% -> x0.36, 70% -> x0.08); a song heard mostly through is never strongly penalised.
What the system learns from (table arm): every track is a set of "arms" — genre families (diversity.families),
platform, origin (search query / playlist), artist. Each arm keeps n and the sum of rewards of tracks that had it.
Its move (pick): for each ready candidate
    long run   Thompson sample of each arm's mean (prior 0, uncertainty 1/sqrt(n+1)) — unknown arms get tried;
    this game  the last moves of the session pull toward / push away from similar tracks
               (text embedding + families, newest counts most): a 3-second skip pushes hard away from its look-alikes;
    memory     look-alikes of every track he ever held long / dropped fast (k nearest by embedding);
    rank       the quality / taste order of the ready pool (a small tie-breaker).
After fast skips in a row it gets bolder (more exploration); after a long hold it stays close.
Since M69 the live player ranks by source instead: player.selection_mode() is 'source_only' unless
MUSIC_SELECTION_MODE names another mode (e.g. full), and in source_only pick() hands over to pick_by_source(), whose
play history per source comes from memory (source_history(), #83).
"""
import calendar
import json
import math
import random
import sqlite3
import threading
import time

import numpy as np

import player_paths
import diversity
import bet_forecast
import intro
import source_graph
import jev_mood
import session_mood
from rules import vocal
import worklog

_lock = threading.Lock()


PENALTY_FULL_UNTIL = 0.30  # M49: up to this share heard, a skip or dislike keeps its full negative weight
LATE_DISLIKE_FROM = 0.70   # M49: from this share heard, no dislike is sent to YouTube Music (weight is below 0.08)


def heard_fraction(dwell, dur):
    try:
        dwell, dur = float(dwell or 0), float(dur or 0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, dwell / dur)) if dur > 0 else 0.0


def penalty_scale(dwell, dur):
    """1 up to 30% heard, then a steep cubic fall to 0 at the end of the track (M49)."""
    frac = heard_fraction(dwell, dur)
    if frac <= PENALTY_FULL_UNTIL:
        return 1.0
    return ((1 - frac) / (1 - PENALTY_FULL_UNTIL)) ** 3


def late_dislike(dwell, dur):
    """True when a dislike comes too late in the track to tell YouTube Music about it (M49)."""
    return heard_fraction(dwell, dur) >= LATE_DISLIKE_FROM


def reward(kind, dwell, dur, halfskip=False):
    if kind in ("end", "like") or (dur and dwell >= 0.8 * dur):
        return 1.0
    r = 2 * min(1.0, math.log(1 + max(dwell, 0) / 10) / math.log(13)) - 1
    if kind == "alt_x":
        r = min(r, -0.6)
    if halfskip:
        r -= 0.2
    if r < 0:
        r *= penalty_scale(dwell, dur)
    return max(-1.0, min(1.0, r))


def table(con):
    con.execute("create table if not exists arm(key text primary key, n integer default 0, sum_r real default 0, "
                "last text)")
    cols = [r[1] for r in con.execute("pragma table_info(plays)")]
    for c, t in (("dwell_s", "real"), ("reward", "real"), ("queue_id", "integer"),
                 ("bet_score", "real"), ("reaction_ms", "integer"), ("misskip", "real"),
                 ("played_json", "text")):
        if c not in cols:
            con.execute(f"alter table plays add column {c} {t}")
    con.execute("create index if not exists plays_queue_id on plays(queue_id)")
    bet_forecast.ensure(con)


def arms(t):
    src = t.get("source") or ""
    v = t.get("videoId") or ""
    out = {"fam:" + f for f in diversity.families(diversity._text(t))} or {"fam:?"}
    out.add("pf:" + ("spotify" if v.startswith("sp:") else "soundcloud" if v.startswith("sc:") else "tiktok" if v.startswith("tt:") else "youtube"))
    if src:
        out.add("org:" + diversity._origin(src)[:120])
    a0 = diversity._a0(t)
    if a0:
        out.add("art:" + a0)
    return out


def record(con, lock, t, kind, dwell, dur, halfskip=False, *, commit=True):
    """Return the outcome for calibration. Learn lasting preferences from affirmative listening."""
    r = reward(kind, dwell, dur, halfskip)
    if kind not in ('like', 'end'):
        return r
    with lock:
        table(con)
        con.executemany("insert into arm(key, n, sum_r, last) values(?, 1, ?, datetime('now')) on conflict(key) do "
                        "update set n=n+1, sum_r=sum_r+excluded.sum_r, last=datetime('now')",
                        [(k, r) for k in arms(t)])
        if commit:
            con.commit()
    return r


def _arm_stats(con, keys):
    keys = list(keys)
    out = {}
    for i in range(0, len(keys), 500):
        part = keys[i:i + 500]
        out.update({k: (n, s) for k, n, s in con.execute(
            "select key, n, sum_r from arm where key in (%s)" % ",".join("?" * len(part)), part)})
    return out


def _stored_vectors(con, ids, lock=None):
    """only fingerprints already made (the worker makes them for the pool); never from empty text"""
    out = {}
    with (lock or _lock):
        diversity.table(con)
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            out.update({v: np.frombuffer(b, dtype=np.float16).astype(np.float32) for v, b in con.execute(
                "select videoId, vec from temb where videoId in (%s)" % ",".join("?" * len(part)), part)})
    return out


_GENERIC_SOURCES = {"", "youtube_recommendations"}

# Issue #174: the sound of whole tracks (the CLAP embedding audio_features.py stores) pulls the picks toward what
# sounds like the tracks the listener just kept and away from what sounds like the tracks just skipped. Two tracks
# count as alike when their vectors, centred on the archive's usual sound (sound_reference), point the same way:
# every piece of music is somewhat like every other, and only the difference from the usual says something.
SOUND_RECIPE = 'panns-cnn14+clap-htsat-unfused:v1'   # audio_features.RECIPE, read here without loading the models
SOUND_WEIGHT = 0.5      # a fully alike, fully kept session adds half a point to a source score of -1..1
SOUND_PLAYS = 10        # latest plays that steer the sound
SOUND_WINDOW = 50       # plays rows looked at for them, by id (unheard skips and rows without a score are passed over)
SOUND_DECAY = 0.7       # each older play counts this much of the one after it
SOUND_GAP_S = 30 * 60   # a pause this long ends the session: older plays no longer steer
SOUND_SAID = 0.03       # smallest effect on the score that why_pick names
SOUND_REFERENCE_READS = 20    # keyed reads of 50 vectors each for the archive's usual sound
SOUND_REFERENCE_MIN = 50      # fewer vectors than this: no usual sound yet, no sound in the picks
SOUND_REFERENCE_S = 30 * 60   # the usual sound is sampled again after this long


def _played_at(text):
    try:   # plays.at is SQLite datetime('now'): UTC
        return calendar.timegm(time.strptime(str(text)[:19], '%Y-%m-%d %H:%M:%S'))
    except (TypeError, ValueError):
        return None


def session_plays(con, now=None):
    """[(videoId, reward)] of this listening session, newest first: the latest plays with a score, up to a pause of
    SOUND_GAP_S between two of them or between the newest and now. An unheard skip is not a play (3.6)."""
    cursor = time.time() if now is None else now
    out = []
    for vid, reward, at in con.execute(
            "select videoId, reward, at from plays where id > (select coalesce(max(id), 0) from plays) - ? "
            "and reward is not null and coalesce(outcome, '') <> 'unheard' order by id desc limit ?",
            (SOUND_WINDOW, SOUND_PLAYS)):   # keyed by id: no read scans the plays table (#83)
        when = _played_at(at)
        if when is None or cursor - when > SOUND_GAP_S or not vid:
            break
        out.append((vid, float(reward)))
        cursor = when
    return out


# #566 (the owner, 2027-01-01): the player's main job is that the listener hears tracks through, so the finish rate is
# its measure: of the tracks that sounded (ended, skipped or Alt+X'ed; an unheard skip and a like are no plays), how
# many were heard through (outcome 'done': to the end, or 80% of it). Over the listening session (up to a pause of
# SOUND_GAP_S), the last 24 hours and the last 7 days.
FINISH_PLAYS = ('done', 'early', 'alt_x')
FINISH_WINDOW = 50000   # latest plays rows read, by id, so the read never walks the whole table (#83); a week of more
                        # than about 7000 rows a day, unheard skips included, is counted from its newest part only


def finish_rate(con, now=None):
    """{'session'|'day'|'week': {'done': n, 'plays': n}}; a window without plays has plays 0. A database without
    the plays table has none."""
    now = time.time() if now is None else now
    out = {name: {'done': 0, 'plays': 0} for name in ('session', 'day', 'week')}
    try:
        rows = con.execute(
            "select outcome, at from plays where id > (select coalesce(max(id), 0) from plays) - ? "
            f"and outcome in ({','.join('?' * len(FINISH_PLAYS))}) and at >= ? order by id desc",
            (FINISH_WINDOW, *FINISH_PLAYS, time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(now - 7 * 86400)))).fetchall()
        # plays.at is datetime('now') text, which sorts as time: the week is cut in the read, so only its rows are
        # parsed here (review of #591: parsing the whole window took 0.27 s every 5 s while the panel is open)
    except sqlite3.OperationalError:
        return out
    cursor, in_session = now, True
    for outcome, at in rows:
        when = _played_at(at)
        if when is None or now - when > 7 * 86400:
            continue
        age = now - when
        if in_session and cursor - when > SOUND_GAP_S:
            in_session = False
        cursor = when
        for name, inside in (('session', in_session), ('day', age <= 86400), ('week', True)):
            if inside:
                out[name]['plays'] += 1
                out[name]['done'] += outcome == 'done'
    return out


def sound_vectors(con, ids):
    """{videoId: unit CLAP vector} of the tracks measured so far; none while the table is missing."""
    if not ids or not con.execute("select 1 from sqlite_master where type='table' and name='audio_features'").fetchone():
        return {}
    out = {}
    for vid, blob in con.execute(
            "select videoId, clap_whole from audio_features where recipe=? and clap_whole is not null "
            "and videoId in (select value from json_each(?))", (SOUND_RECIPE, json.dumps(sorted(set(ids))))):
        vec = _unit(blob)
        if vec is not None:
            out[vid] = vec
    return out


_ID_CHARS = '-0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijklmnopqrstuvwxyz'
_sound_reference_memo = {}   # database path -> (time, mean vector or None)


def sound_reference(con, now=None):
    """The mean CLAP vector of the measured archive, the "usual" sound that likeness is measured from. It comes from
    a sample of keyed reads at random points of the videoId order (ids are random, so the sample is spread over the
    archive), never from the candidates: centred on a short list, a lone candidate always pointed away from the
    session (#174 review). Kept SOUND_REFERENCE_S per database; None with fewer than SOUND_REFERENCE_MIN vectors."""
    now = time.time() if now is None else now
    path = _database(con)
    memo = _sound_reference_memo.get(path) if path else None
    if memo and now - memo[0] < SOUND_REFERENCE_S:
        return memo[1]
    rng = random.Random(int(now))
    seen = {}
    for _ in range(SOUND_REFERENCE_READS):
        start = rng.choice(_ID_CHARS) + rng.choice(_ID_CHARS)
        rows = con.execute(
            "select videoId, clap_whole from audio_features where videoId >= ? and recipe=? "
            "and clap_whole is not null order by videoId limit 50", (start, SOUND_RECIPE)).fetchall()
        if len(rows) < 50:   # past the last id the window goes on from the first, so no start point reads nothing
            rows += con.execute(
                "select videoId, clap_whole from audio_features where videoId < ? and recipe=? "
                "and clap_whole is not null order by videoId limit ?", (start, SOUND_RECIPE, 50 - len(rows))).fetchall()
        for vid, blob in rows:
            seen[vid] = blob
    vectors = [v for v in (_unit(blob) for blob in seen.values()) if v is not None]
    mean = np.mean(np.stack(vectors), axis=0) if len(vectors) >= SOUND_REFERENCE_MIN else None
    if path:
        _sound_reference_memo[path] = (now, mean)
    return mean


SOUND_ASYNC = True           # off: look vectors up on the caller's connection at once (tests)
SOUND_RETRY_S = 10 * 60      # a track without a vector is looked up again after this long (the backfill adds some)
_sound_lock = threading.Lock()   # guards _sound; never held during a query
_sound = {}                  # database file -> what is known of its sound (sound_known)


def sound_known(con, ids, now=None):
    """(vectors, usual sound) for ids, without reading the database on the caller's connection: each keyed read of
    audio_features took about 30 ms on the owner's PC (14 GB database, fat rows), 400 of them 11 s, far too long
    under the selection lock. What is not known yet is looked up by a background thread on a read-only connection of
    its own, and the next pick has it. A database in memory, or SOUND_ASYNC off, is read at once."""
    path = _database(con)
    if not path or not SOUND_ASYNC:
        vectors = sound_vectors(con, ids)
        return vectors, (sound_reference(con, now) if vectors else None)
    if not con.execute("select 1 from sqlite_master where type='table' and name='audio_features'").fetchone():
        return {}, None   # nothing measured yet: no thread, no connection of its own
    now = time.time() if now is None else now
    with _sound_lock:
        known = _sound.setdefault(path, dict(vectors={}, absent={}, reference=None, reference_at=None,
                                             pending=set(), thread=None))
        vectors = {vid: known['vectors'][vid].astype(np.float32) for vid in ids if vid in known['vectors']}
        wanted = {vid for vid in ids if vid and vid not in known['vectors'] and vid not in known['pending']
                  and now - known['absent'].get(vid, float('-inf')) > SOUND_RETRY_S}
        stale = known['reference_at'] is None or now - known['reference_at'] > SOUND_REFERENCE_S
        known['pending'] |= wanted
        if (known['pending'] or stale) and known['thread'] is None:   # a running fill takes what is pending
            known['thread'] = threading.Thread(target=_sound_fill, args=(path,), name='sound-vectors', daemon=True)
            known['thread'].start()
        return vectors, known['reference']


def _sound_fill(path):
    """The background half of sound_known: the usual sound when it is due, then what the picks asked for, until
    nothing is pending. It ends only under _sound_lock with nothing pending, so an id asked for meanwhile is never
    left behind (review of #174)."""
    known = _sound[path]
    con = None
    try:
        con = sqlite3.connect(path, timeout=120)
        con.execute('pragma query_only = 1')
        with _sound_lock:
            stale = known['reference_at'] is None or time.time() - known['reference_at'] > SOUND_REFERENCE_S
        if stale:
            _sound_reference_memo.pop(path, None)
            reference = sound_reference(con)
            with _sound_lock:
                known['reference'], known['reference_at'] = reference, time.time()
        while True:
            with _sound_lock:
                batch = sorted(known['pending'])[:100]
                if not batch:
                    known['thread'] = None
                    return
            found = sound_vectors(con, batch)
            with _sound_lock:
                known['vectors'].update({vid: vec.astype(np.float16) for vid, vec in found.items()})   # half the memory
                known['absent'].update({vid: time.time() for vid in batch if vid not in found})
                known['pending'].difference_update(batch)
    except Exception as e:
        _log_once('sound-fill', f"selection: sound lookup failed, picks go on without it ({type(e).__name__})")
        with _sound_lock:
            known['absent'].update(dict.fromkeys(known['pending'], time.time()))
            known['pending'].clear()
            if known['reference_at'] is None:
                known['reference_at'] = time.time()   # tried: not again before SOUND_REFERENCE_S
            known['thread'] = None
    finally:
        if con is not None:
            con.close()


SOUND_ARCHIVE_S = 6 * 3600   # the whole measured archive is read into memory again after this long (the backfill adds;
                             # the walk's new ids reach memory sooner through sound_known). A pass read 23k vectors
                             # at about 4 ms each over a network mount of the owner's database, 2027-01-01
SOUND_ARCHIVE_CHUNK = 500    # vectors per read of that scan, in videoId order, so no read holds the database long
SOUND_ARCHIVE_PAUSE_S = 0.05  # least rest between two reads of the scan, which also rests as long as each read took


def sound_archive(con, now=None):
    """{videoId: vector} of every measured track known in memory (#528): the Drive asks choose from the whole archive
    by sound, not only from the few recordings a walk happens to name. A background thread reads all of audio_features
    once and again after SOUND_ARCHIVE_S (6 hours), in keyed chunks on a read-only connection of its own, into the
    same memory as sound_known (half precision: about 1.3 KB a track). The caller gets a copy of what is known so far; a database in
    memory, or SOUND_ASYNC off, is read at once."""
    path = _database(con)
    if not path or not SOUND_ASYNC:
        return _archive_vectors(con)
    if not con.execute("select 1 from sqlite_master where type='table' and name='audio_features'").fetchone():
        return {}
    now = time.time() if now is None else now
    with _sound_lock:
        known = _sound.setdefault(path, dict(vectors={}, absent={}, reference=None, reference_at=None,
                                             pending=set(), thread=None))
        due = known.get('archive_at') is None or now - known['archive_at'] > SOUND_ARCHIVE_S
        if due and known.get('archive_thread') is None:
            known['archive_at'] = now
            known['archive_thread'] = threading.Thread(target=_sound_scan, args=(path,), name='sound-archive',
                                                       daemon=True)
            known['archive_thread'].start()
        return dict(known['vectors'])


def _archive_vectors(con):
    """{videoId: vector} of every measured track, read at once."""
    if not con.execute("select 1 from sqlite_master where type='table' and name='audio_features'").fetchone():
        return {}
    out = {}
    for vid, blob in con.execute("select videoId, clap_whole from audio_features where recipe=? "
                                 "and clap_whole is not null", (SOUND_RECIPE,)):
        vec = _unit(blob)
        if vec is not None:
            out[vid] = vec
    return out


def _sound_scan(path):
    known = _sound[path]
    con = None
    try:
        con = sqlite3.connect(path, timeout=120)
        con.execute('pragma query_only = 1')
        after = ''
        while True:
            began = time.monotonic()
            rows = con.execute("select videoId, clap_whole from audio_features where videoId > ? and recipe=? "
                               "and clap_whole is not null order by videoId limit ?",
                               (after, SOUND_RECIPE, SOUND_ARCHIVE_CHUNK)).fetchall()
            if not rows:
                break
            after = rows[-1][0]
            found = {vid: vec.astype(np.float16) for vid, vec in ((vid, _unit(blob)) for vid, blob in rows)
                     if vec is not None}
            with _sound_lock:
                known['vectors'].update(found)
                for vid in found:
                    known['absent'].pop(vid, None)
            time.sleep(max(SOUND_ARCHIVE_PAUSE_S, time.monotonic() - began))   # half the disk at most
    except Exception as e:
        _log_once('sound-archive', f"selection: sound archive unreadable, Drive asks go without it ({type(e).__name__})")
    finally:
        with _sound_lock:
            known['archive_thread'] = None
        if con is not None:
            con.close()


def sound_measured(con):
    """How many tracks' sound the picks know in memory (sound_known, sound_archive fill it), for the algorithm panel
    (#538); None while nothing was read for this database yet. Reads no database and starts no thread."""
    path = _database(con)
    with _sound_lock:
        known = _sound.get(path) if path else None
        return len(known['vectors']) if known else None


def _unit(blob):
    vec = np.frombuffer(blob, dtype='<f2').astype(np.float32)
    norm = float(np.linalg.norm(vec)) if vec.size and np.all(np.isfinite(vec)) else 0.0
    return vec / norm if norm > 1e-6 else None


SOUND_NEAR_DIGITS = 3   # likeness sent to the page, rounded


def sound_near(vectors, ids, against, reference):
    """{videoId: {other: -1..1}}: how alike each of ids sounds to each of `against` (the session's latest plays and
    the other options), the cosine of the vectors centred on `reference`, the archive's usual sound, as in
    sound_pull. The page's immediate choice among prepared options uses it (#507): a track that held the listener
    longer than usual pulls the next pick toward its sound, one left faster pushes it away. Only measured tracks."""
    if reference is None:
        return {}
    used = list(dict.fromkeys(vid for vid in [*ids, *against] if vid in vectors))
    if len(used) < 2:
        return {}
    matrix = np.stack([vectors[vid] for vid in used])
    if reference.shape != matrix.shape[1:]:
        return {}
    centred = matrix - reference
    norms = np.linalg.norm(centred, axis=1, keepdims=True)
    centred = np.divide(centred, norms, out=np.zeros_like(centred), where=norms > 1e-6)
    row = {vid: i for i, vid in enumerate(used)}
    likeness = centred @ centred.T
    others = [vid for vid in dict.fromkeys(against) if vid in row]
    out = {}
    for vid in ids:
        if vid in row:
            near = {o: round(float(likeness[row[vid], row[o]]), SOUND_NEAR_DIGITS) for o in others if o != vid}
            if near:
                out[vid] = near
    return out


def sound_pull(session, vectors, ids, reference):
    """{videoId: -1..1} for the candidates with a measured sound: the recency-weighted mean of each recent play's
    score times its likeness to the candidate. Kept plays pull toward their sound, skipped plays push away.
    Likeness is the cosine of the vectors centred on `reference`, the archive's usual sound."""
    heard = [(vid, reward) for vid, reward in session if vid in vectors]
    cands = [vid for vid in ids if vid in vectors]
    if not heard or not cands or reference is None:
        return {}
    used = list(dict.fromkeys(cands + [vid for vid, _ in heard]))
    matrix = np.stack([vectors[vid] for vid in used])
    if reference.shape != matrix.shape[1:]:
        return {}
    centred = matrix - reference
    norms = np.linalg.norm(centred, axis=1, keepdims=True)
    centred = np.divide(centred, norms, out=np.zeros_like(centred), where=norms > 1e-6)
    row = {vid: i for i, vid in enumerate(used)}
    weights = np.array([SOUND_DECAY ** i for i, _ in enumerate(heard)], dtype=np.float32)
    rewards = np.array([reward for _, reward in heard], dtype=np.float32)
    played = centred[[row[vid] for vid, _ in heard]]
    likeness = centred[[row[vid] for vid in cands]] @ played.T            # candidates x recent plays
    pull = likeness @ (weights * rewards) / float(weights.sum())
    return {vid: float(value) for vid, value in zip(cands, pull)}


# Issue #570: the listener's taste from their whole record, not only this session. While they skim, the session is
# nearly all skips, so sound_pull learns only what to avoid. Measured on the live plays since the skim began
# (2026-12-31 19:00 UTC, 246 first plays of measured tracks): a track whose 5 nearest kept tracks sound closer than
# its 5 nearest skipped ones was kept 19% of the time in the top quarter against 5% in the bottom one (AUC 0.68;
# the latest 30 kept tracks alone gave 0.57, so the whole record is used). A raise of the volume while a track plays
# is a like (the listener, 2027-01-01): such a track counts as kept and never as skipped, which lifted the AUC from
# 0.62 to 0.64 since Dec 20.
TASTE_WINDOW = 5000      # latest plays rows, by id, that the record is read from (#83: no read scans the table)
TASTE_RECORD = 1000      # latest kept and latest skipped tracks, each, that the taste compares with
TASTE_NEAREST = 5        # nearest tracks of each side that are averaged
TASTE_MIN_KEPT = 20      # fewer measured kept or skipped tracks: no taste yet
TASTE_SCALE = 0.03       # a difference this far from the median counts fully (about the 95th percentile of the
                         # live plays' scores; an archive sample's 5th-95th span about -0.05..+0.03 around it)
TASTE_WEIGHT = 0.25      # a fully matching taste adds a quarter point to a source score of -1..1
TASTE_SAID = 0.03        # smallest effect on the score that why_pick names
_taste_memo = {}         # database path -> (latest play id, latest like's rowid, kept ids, skipped ids)


def taste_record(con):
    """(kept, skipped): the videoIds of the latest TASTE_RECORD tracks the listener kept and skipped, newest last, by
    their latest verdict; a track whose volume the listener raised is kept. Likes of tracks with no play in the window
    count as the oldest kept. Memoised per database until a new play or like."""
    path = _database(con)
    latest = con.execute("select coalesce(max(id), 0) from plays").fetchone()[0]
    has_likes = con.execute("select 1 from sqlite_master where type='table' and name='volume_changes'").fetchone()
    last_like = con.execute("select coalesce(max(rowid), 0) from volume_changes").fetchone()[0] if has_likes else 0
    memo = _taste_memo.get(path) if path else None
    if memo and memo[0] == latest and memo[1] == last_like:
        return memo[2], memo[3]
    liked = [vid for (vid,) in con.execute(
        "select videoId from volume_changes where direction = 'up' and coalesce(videoId, '') <> '' "
        "group by videoId order by max(rowid)")] if has_likes else []
    liked_set = set(liked)
    verdict = {}
    for vid, reward in con.execute(
            "select videoId, reward from plays where id > ? - ? and reward is not null "
            "and coalesce(outcome, '') <> 'unheard' order by id", (latest, TASTE_WINDOW)):
        if vid:
            verdict.pop(vid, None)
            verdict[vid] = float(reward) >= 1.0 or vid in liked_set
    kept = [vid for vid in liked if vid not in verdict] + [vid for vid, good in verdict.items() if good]
    skipped = [vid for vid, good in verdict.items() if not good]
    kept, skipped = kept[-TASTE_RECORD:], skipped[-TASTE_RECORD:]
    if path:
        _taste_memo[path] = (latest, last_like, kept, skipped)
    return kept, skipped


def taste(kept, skipped, vectors, ids):
    """{videoId: -1..1} for the measured ids: how much closer their TASTE_NEAREST nearest kept tracks sound than their
    nearest skipped ones (plain cosine of the unit CLAP vectors, as measured in #570), over TASTE_SCALE. Both sides
    hold as many tracks, the newest of each, and the score is taken from the median of the ids' own scores: the
    nearest few of a larger side sit closer by chance alone, and the archive at large sounds a little nearer the wide
    spread of skips, so without both a measured track would be favoured or held back just for being measured, which
    leaks "this track has audio" (review of #570). The median is the centre; the equal sides only lower the noise of
    the nearest few. So the score says how a track stands against the other ids of the same call, not against the
    archive: among options that all sound like the kept record, half still score below 0. A track is never compared
    with itself."""
    raw = taste_raw(kept, skipped, vectors, ids)
    if not raw:
        return {}
    middle = float(np.median(list(raw.values())))
    return {vid: float(np.clip((value - middle) / TASTE_SCALE, -1.0, 1.0)) for vid, value in raw.items()}


def taste_raw(kept, skipped, vectors, ids):
    """{videoId: raw score} for the measured ids, before taste() centres and scales it: the mean likeness of the
    TASTE_NEAREST nearest kept tracks minus that of the nearest skipped ones, both sides as large, a track never
    compared with itself. Empty with fewer than TASTE_MIN_KEPT measured tracks on either side."""
    kept = [vid for vid in kept if vid in vectors]
    skipped = [vid for vid in skipped if vid in vectors]
    cands = [vid for vid in dict.fromkeys(ids) if vid in vectors]
    if len(kept) < TASTE_MIN_KEPT or len(skipped) < TASTE_MIN_KEPT or not cands:
        return {}
    size = min(len(kept), len(skipped))
    kept, skipped = kept[-size:], skipped[-size:]
    matrix = np.stack([vectors[vid] for vid in cands])

    def nearest(side):
        likeness = matrix @ np.stack([vectors[vid] for vid in side]).T
        where = {vid: j for j, vid in enumerate(side)}
        for i, vid in enumerate(cands):
            if vid in where:
                likeness[i, where[vid]] = -np.inf
        top = np.partition(likeness, -TASTE_NEAREST, axis=1)[:, -TASTE_NEAREST:]
        return top.mean(axis=1)

    raw = nearest(kept) - nearest(skipped)
    return {vid: float(value) for vid, value in zip(cands, raw) if math.isfinite(value)}


# Issue #616: the owner felt the downloaded archive was mostly junk. Measured on the live player (2027-01-02): of
# 36,808 measured recordings only 17-19% sound as close to the listener's record as a typical played track. By the
# archive's own quartiles of taste_raw a first play was kept 17%, 31%, 37% and 42% of the time from the farthest to the
# nearest (the farther half 26% against 41%); since 2026-12-20, 11%, 21%, 18% and 22% (17% against 21%). So the
# options leave out the far part of the archive (player._near_only). Nothing is deleted.
TASTE_FAR_SHARE = 0.5     # the share of the measured archive, farthest by taste_raw, that the options leave out
TASTE_FAR_SAMPLE = 4000   # archive vectors the cut is measured on (ids are random, so any slice is spread)
TASTE_FAR_MIN = 5000      # fewer measured archive vectors in memory besides the record's own: no cut yet (right after a
                          # worker start memory holds mostly the record, which sits nearer itself than the archive)
TASTE_CUT_S = 10 * 60     # the cut is measured again after this long: one verdict barely moves a quantile of 4000
_taste_cut_memo = {}      # database path -> (time, archive size // 1000, share, cut)


def taste_cut(kept, skipped, archive, share=None, sides=None):
    """The taste_raw value below which a recording is among the `share` (TASTE_FAR_SHARE) of the measured archive
    that sounds farthest from the listener's record; None when the archive (the record's own tracks not counted) or
    the record is too small. Measured on an even slice of TASTE_FAR_SAMPLE archive vectors in videoId order; `sides`
    adds vectors of record tracks that the archive in memory lacks."""
    share = TASTE_FAR_SHARE if share is None else share
    record = set(kept) | set(skipped)
    ids = sorted(vid for vid in archive if vid not in record)
    if len(ids) < TASTE_FAR_MIN or share <= 0:
        return None
    step = max(1, len(ids) // TASTE_FAR_SAMPLE)
    raw = taste_raw(kept, skipped, {**archive, **(sides or {})}, ids[::step])
    if not raw:
        return None
    return float(np.quantile(list(raw.values()), share))


def taste_far_inputs(con, ids):
    """What taste_far needs from the database and memory, read quickly under the caller's lock: (kept, skipped,
    vectors of ids and the record, the measured archive in memory, database path), or None without a record."""
    kept, skipped = taste_record(con)
    if len(kept) < TASTE_MIN_KEPT or len(skipped) < TASTE_MIN_KEPT:
        return None
    vectors, _ = sound_known(con, list(ids) + kept + skipped)
    return kept, skipped, vectors, sound_archive(con), _database(con)


def taste_far(inputs, ids, now=None):
    """The measured ids that sound as far from the listener's record as the farthest TASTE_FAR_SHARE of the measured
    archive (taste_cut, memoised per database for TASTE_CUT_S or until the archive in memory grows by 1000). Pure math
    on taste_far_inputs(), so the caller runs it outside the worker's lock; empty while the record or the archive in
    memory is too small."""
    if not inputs:
        return set()
    kept, skipped, vectors, archive, path = inputs
    now = time.time() if now is None else now
    memo = _taste_cut_memo.get(path) if path else None
    if memo and now - memo[0] < TASTE_CUT_S and memo[1] == len(archive) // 1000 and memo[2] == TASTE_FAR_SHARE:
        cut = memo[3]
    else:
        cut = taste_cut(kept, skipped, archive, sides={vid: vectors[vid] for vid in kept + skipped if vid in vectors})
        if path and cut is not None:
            _taste_cut_memo[path] = (now, len(archive) // 1000, TASTE_FAR_SHARE, cut)
    if cut is None:
        return set()
    return {vid for vid, value in taste_raw(kept, skipped, vectors, ids).items() if value < cut}


def taste_known(con, ids):
    """taste() for ids with vectors from memory (sound_known): what is not known yet is read in the background."""
    kept, skipped = taste_record(con)
    if len(kept) < TASTE_MIN_KEPT:
        return {}
    vectors, _ = sound_known(con, list(ids) + kept + skipped)
    return taste(kept, skipped, vectors, ids)


def _source_history(con):
    """Aggregate play reward history by source_id, (platform, kind), parent shelf, pool.source, and primary artist."""
    source_graph.ensure(con)
    if not con.execute("select 1 from sqlite_master where type='table' and name='plays'").fetchone():
        return 0.0, {}, {}, {}, {}, {}
    cols = {r[1] for r in con.execute("pragma table_info(plays)")}
    outcome_ok = "and coalesce(p.outcome, '') != 'unheard'" if "outcome" in cols else ""
    row = con.execute(f"select count(*), coalesce(sum(p.reward), 0.0) from plays p "
                      f"where p.reward is not null {outcome_ok}").fetchone()
    global_n, global_sum = int(row[0] or 0), float(row[1] or 0.0)
    prior = global_sum / global_n if global_n else 0.0

    by_source = {}
    by_kind = {}
    for sid, platform, kind, title, n, total in con.execute(f"""
        select ts.source_id, coalesce(s.platform, ''), coalesce(s.kind, ''), coalesce(s.title, s.key, ''),
               count(*), sum(p.reward)
        from plays p
        join track_sources ts on ts.videoId = p.videoId
        join sources s on s.source_id = ts.source_id
        where p.reward is not null {outcome_ok} and s.kind != 'historical'
        group by ts.source_id
    """):
        cnt, tot = int(n), float(total)
        by_source[sid] = (cnt, tot, kind, title or sid[:12])
        if kind:
            k = (platform, kind)
            prev = by_kind.get(k)
            by_kind[k] = (prev[0] + cnt, prev[1] + tot) if prev else (cnt, tot)

    by_parent = {}
    if con.execute("select 1 from sqlite_master where type='table' and name='recommendation_source_edges'").fetchone():
        for pid, ptitle, n, total in con.execute(f"""
            select e.parent_id, coalesce(ps.title, ps.key, ''), count(*), sum(p.reward)
            from plays p
            join track_sources ts on ts.videoId = p.videoId
            join recommendation_source_edges e on e.child_id = ts.source_id
            left join sources ps on ps.source_id = e.parent_id
            where p.reward is not null {outcome_ok}
            group by e.parent_id
        """):
            by_parent[pid] = (int(n), float(total), ptitle or pid[:12])

    by_artist = {}
    for artists, n, total in con.execute(f"""
        select p.artists, count(*), sum(p.reward)
        from plays p
        where p.reward is not null {outcome_ok} and p.artists is not null and p.artists != ''
        group by p.artists
    """):
        key = diversity._a0({"artists": artists})
        if not key:
            continue
        prev = by_artist.get(key)
        by_artist[key] = (prev[0] + int(n), prev[1] + float(total)) if prev else (int(n), float(total))

    by_pool = {}
    if con.execute("select 1 from sqlite_master where type='table' and name='pool'").fetchone():
        for src, n, total in con.execute(f"""
            select pl.source, count(*), sum(p.reward)
            from plays p
            join pool pl on pl.videoId = p.videoId
            where p.reward is not null {outcome_ok}
              and pl.source is not null and pl.source not in ('', 'youtube_recommendations')
            group by pl.source
        """):
            by_pool[src] = (int(n), float(total))
    return prior, by_source, by_kind, by_parent, by_artist, by_pool


# The source-history memo (#83). _source_history() joins every rated play to its sources, shelves and pool rows: seconds
# on a live-sized library, which every /api/next spent under the database lock while events waited. Now each
# database's aggregates stay in memory. They are read whole once, at worker start or by the first pick, on a read-only
# connection of their own and without the lock. Before each pick, keyed reads add only the plays rows that came since,
# so a pick counts every play, the latest included. What changes without a new play (a played track's new source links
# or shelves, its pool row, a source's title) comes in with a whole read in the background, at most every
# SOURCE_HISTORY_REFRESH_S. Plays rows are only ever added (player.on_event); a table emptied or replaced is read whole.
SOURCE_HISTORY_REFRESH_S = 300.0
_MEMO_DATABASES = 8            # databases kept in memory at once; the worker has one, a test run has many


class _Memo:
    """One database's aggregates: totals (rated plays, their reward sum, then the five tables of _source_history) up
    to and including plays row mark; read whole at read (time.monotonic())."""
    __slots__ = ('mark', 'totals', 'read')

    def __init__(self, mark, totals, read):
        self.mark, self.totals, self.read = mark, totals, read


_memos = {}                    # database file -> _Memo
_memo_lock = threading.Lock()  # guards the dicts here; never held during a query
_whole_reads = {}              # database file -> Lock held while its history is read whole on its own connection
_refreshes = {}                # database file -> thread of its latest background read
_refresh_due = {}              # database file -> time.monotonic() before which no new background read starts


def _database(con):
    """The file of con's main database, '' for one in memory (which keeps no memo)."""
    return next((path for _, name, path in con.execute('pragma database_list') if name == 'main'), '') or ''


def _plays_mark(con):
    """(id, videoId, at) of the newest plays row, None when there is none: changes with every row added."""
    if not con.execute("select 1 from sqlite_master where type='table' and name='plays'").fetchone():
        return None
    return con.execute('select id, videoId, at from plays where id = (select max(id) from plays)').fetchone()


def _outcome_ok(con, alias):
    cols = {r[1] for r in con.execute("pragma table_info(plays)")}
    return f"and coalesce({alias}outcome, '') != 'unheard'" if "outcome" in cols else ""


def _with_prior(totals):
    n, total, *tables = totals
    return (total / n if n else 0.0, *tables)


def _read_whole(con):
    """A _Memo of con's database read whole in one snapshot: _source_history() and the counts behind its prior."""
    read = time.monotonic()
    began = not con.in_transaction
    if began:
        con.execute('begin')
    try:
        mark = _plays_mark(con)
        tables = _source_history(con)[1:]
        n, total = con.execute(f"select count(*), coalesce(sum(p.reward), 0.0) from plays p "
                               f"where p.reward is not null {_outcome_ok(con, 'p.')}").fetchone() if mark else (0, 0.0)
        return _Memo(mark, (int(n or 0), float(total or 0.0), *tables), read)
    finally:
        if began:
            con.rollback()


def _json(values):
    return json.dumps(sorted(set(values)))


def _forward(con, memo, mark):
    """memo's totals with the plays rows after memo.mark up to mark added, by the rules of _source_history() and read
    by keyed queries. None when they cannot be added: the rows memo counted are no longer all there."""
    if mark is None or (memo.mark is not None and (
            mark[0] < memo.mark[0] or
            con.execute('select id, videoId, at from plays where id = ?', (memo.mark[0],)).fetchone() != memo.mark)):
        return None
    rows = con.execute(f"select videoId, artists, reward from plays where id > ? and id <= ? and reward is not null "
                       f"{_outcome_ok(con, '')}", (memo.mark[0] if memo.mark else 0, mark[0])).fetchall()
    if not rows:
        return memo.totals
    n, total, *tables = memo.totals
    by_source, by_kind, by_parent, by_artist, by_pool = (dict(table) for table in tables)
    links = {}
    for vid, sid, counted, platform, kind, title in con.execute("""
        select ts.videoId, ts.source_id, s.source_id is not null and s.kind != 'historical',
               coalesce(s.platform, ''), coalesce(s.kind, ''), coalesce(s.title, s.key, '')
        from track_sources ts left join sources s on s.source_id = ts.source_id
        where ts.videoId in (select value from json_each(?))
    """, (_json(v for v, _, _ in rows if v is not None),)):
        links.setdefault(vid, []).append((sid, counted, platform, kind, title))
    parents, titles = {}, {}
    sids = [sid for found in links.values() for sid, *_ in found]
    exists = {r[0] for r in con.execute("select name from sqlite_master where type='table' and "
                                        "name in ('recommendation_source_edges', 'pool')")}
    if sids and 'recommendation_source_edges' in exists:
        for child, parent in con.execute("select child_id, parent_id from recommendation_source_edges "
                                         "where child_id in (select value from json_each(?))", (_json(sids),)):
            parents.setdefault(child, []).append(parent)
        titles = dict(con.execute("select source_id, coalesce(title, key, '') from sources "
                                  "where source_id in (select value from json_each(?))",
                                  (_json(p for found in parents.values() for p in found),)))
    pooled = {}
    if 'pool' in exists:
        pooled = {vid: src for vid, src in con.execute(
            "select videoId, source from pool where videoId in (select value from json_each(?))",
            (_json(v for v, _, _ in rows if v is not None),)) if src is not None and src not in _GENERIC_SOURCES}

    def add(table, key, reward, *labels):
        cnt, tot = table[key][:2] if key in table else (0, 0.0)
        table[key] = (cnt + 1, tot + reward, *labels)

    for vid, artists, reward in rows:
        n, total = n + 1, total + reward
        for sid, counted, platform, kind, title in links.get(vid, ()):
            if counted:
                add(by_source, sid, reward, kind, title or sid[:12])
                if kind:
                    add(by_kind, (platform, kind), reward)
            for parent in parents.get(sid, ()):
                add(by_parent, parent, reward, titles.get(parent, '') or parent[:12])
        if vid in pooled:
            add(by_pool, pooled[vid], reward)
        if artists is not None and artists != '' and (key := diversity._a0({"artists": artists})):
            add(by_artist, key, reward)
    return n, total, by_source, by_kind, by_parent, by_artist, by_pool


def _keep(path, memo):
    """Keep memo for path unless a later whole read is kept already (a forward from before it is dropped)."""
    with _memo_lock:
        kept = _memos.get(path)
        if kept is None or memo.read >= kept.read:
            _memos.pop(path, None)
            _memos[path] = memo   # the database used last goes last; the one unused longest goes first
        while len(_memos) > _MEMO_DATABASES:
            del _memos[next(iter(_memos))]


def _bring_forward(con, path):
    """path's memo with every plays row con sees counted; None when there is none or it cannot be brought forward."""
    with _memo_lock:
        memo = _memos.get(path)
    if memo is None:
        return None
    mark = _plays_mark(con)
    if mark == memo.mark:
        return memo
    totals = _forward(con, memo, mark)
    if totals is None:
        return None
    memo = _Memo(mark, totals, memo.read)
    _keep(path, memo)
    return memo


def _read_alone(path, replace=False, wait=True):
    """Read path's history whole on a read-only connection of its own, without the database lock, and keep it. A whole
    read already running is waited for (wait) or left to bring it; after waiting, a memo it kept stands unless replace.
    A database that cannot be read so (no source tables yet) is left to source_history(), which reads it on its
    caller's connection."""
    try:
        con = sqlite3.connect(path, timeout=120)
    except sqlite3.Error:
        return
    try:
        con.execute('pragma query_only = 1')
        key = _database(con)
        with _memo_lock:
            reading = _whole_reads.setdefault(key, threading.Lock())
        if not reading.acquire(blocking=wait):
            return
        try:
            with _memo_lock:
                if not replace and key in _memos:
                    return
            _keep(key, _read_whole(con))
        finally:
            reading.release()
    except sqlite3.Error:
        return
    finally:
        con.close()


def warm_source_history(path):
    """Worker start (worker.py): read the source history of the database at path into memory, so that the first
    /api/next finds it there."""
    _read_alone(path)


def prepare_source_history(con):
    """Call before taking the database lock for source_history(con). The first time for a database it reads the history
    whole on a connection of its own (or waits for the read running since worker start); otherwise it adds on con the
    plays rows that came since. source_history() under the lock then finds nothing to read, or a row that came between."""
    path = _database(con)
    if not path:
        return
    source_graph.ensure(con)   # the read-only connection cannot create the tables
    if _bring_forward(con, path) is None:
        with _memo_lock:
            kept = path in _memos   # kept but not to be brought forward: the plays table was emptied or replaced
        _read_alone(path, replace=kept)
        _bring_forward(con, path)


def _refresh_when_due(path):
    now = time.monotonic()
    with _memo_lock:
        memo = _memos.get(path)
        if memo is None or now - memo.read < SOURCE_HISTORY_REFRESH_S or now < _refresh_due.get(path, 0.0):
            return
        _refresh_due[path] = now + SOURCE_HISTORY_REFRESH_S
        thread = _refreshes[path] = threading.Thread(target=_read_alone, args=(path, True, False), daemon=True,
                                                     name='music-source-history')
    thread.start()


def source_history(con):
    """What _source_history(con) returns, from memory, with every plays row con sees counted (#83). The caller holds
    the database lock, as it did for _source_history(); prepare_source_history(con) before it keeps the work here to a
    few keyed reads. Without a memo, or when the plays table was emptied or replaced, it reads whole on con."""
    source_graph.ensure(con)
    path = _database(con)
    if not path:
        return _source_history(con)
    memo = _bring_forward(con, path)
    if memo is None:
        memo = _read_whole(con)
        _keep(path, memo)
    _refresh_when_due(path)
    return _with_prior(memo.totals)


def top_sources(con, limit=16):
    """Real sources with at least two rated plays and a mean reward above 0.1, best by reward sum / (plays + 3) first,
    from source_history(): what player._top_source_candidates() asked the database for before #83, ties in source_id
    order as SQLite gave them. The caller holds the database lock."""
    by_source = source_history(con)[1]
    proven = sorted(sid for sid, (n, total, *_) in by_source.items() if n >= 2 and total / n > 0.1)
    proven.sort(key=lambda sid: (by_source[sid][1] + 0.0) / (by_source[sid][0] + 3.0), reverse=True)
    return proven[:limit]


# Issue #447: the listener skips tracks with vocals. pick_by_source puts the tracks whose vocals are known (rules/
# vocal.known, stored evidence only) after all the others and marks them vocal_last, unless the listener held their
# artist well; play_queue.alternating_stakes keeps marked tracks out of the high/low alternation, behind every staked
# one. Nothing is dropped, so a song still plays when nothing else is ready. A score penalty would not do: the queue
# alternates the highest and the LOWEST stake, so penalised songs would be admitted on every low turn.
_logged_once = set()


def _log_once(key, text):
    if key not in _logged_once:
        _logged_once.add(key)
        worklog.log(text)


def pick_by_source(con, cands, n, lock=None, top=400, exploration=1.0, sampling=False, **_):
    """M69 / M70: rank candidates purely by track provenance with hierarchical (platform, kind) and parent-shelf priors.

    Other scoring signals (jev_mood, temb/embeddings, intro, session_mood, bet_forecast) are
    deliberately disabled here so selection reflects where each platform guesses right vs wrong. Two rules apply on
    top: the sound of the session's latest plays moves the score (#174, sound_pull), and known vocals go last (#447).
    The play history per source comes from memory (source_history, #83), not from a read of every play under the lock.
    """
    cands = [c for c in cands[:top]]
    if not cands:
        return []
    prior_strength = 3.0
    kind_prior_strength = 5.0
    parent_prior_strength = 4.0
    ids = [c["videoId"] for c in cands if c.get("videoId")]
    prepare_source_history(con)
    with (lock or _lock):
        prior, by_source, by_kind, by_parent, by_artist, by_pool = source_history(con)
        try:   # an unreadable vocal record never stops a pick: the tracks are then ranked by source alone
            vocal_scores = vocal.known(con, ids)
        except Exception as e:
            vocal_scores = {}
            _log_once('vocal', f"selection: vocal evidence unreadable, picks ignore it ({type(e).__name__})")
        try:   # an unreadable sound record never stops a pick either: the tracks are then ranked without it
            session = session_plays(con)
            vectors, reference = sound_known(con, ids + [vid for vid, _ in session]) if session else ({}, None)
            sound = sound_pull(session, vectors, ids, reference)
        except Exception as e:
            sound = {}
            _log_once('sound', f"selection: sound unreadable, picks ignore it ({type(e).__name__})")
        try:   # nor does an unreadable taste (#570)
            liking = taste_known(con, ids)
        except Exception as e:
            liking = {}
            _log_once('taste', f"selection: taste unreadable, picks ignore it ({type(e).__name__})")
        cand_sources = {}
        parent_by_child = {}
        if ids:
            all_sids = set()
            for vid, sid, platform, kind, title in con.execute("""
                select ts.videoId, s.source_id, coalesce(s.platform, ''), coalesce(s.kind, ''), coalesce(s.title, s.key, '')
                from track_sources ts
                join sources s on s.source_id = ts.source_id
                where ts.videoId in (select value from json_each(?))
                  and s.kind != 'historical'
            """, (json.dumps(ids),)):
                cand_sources.setdefault(vid, []).append((sid, platform, kind, title or sid[:12]))
                all_sids.add(sid)
            if all_sids and by_parent:
                for child_id, parent_id in con.execute("""
                    select child_id, parent_id
                    from recommendation_source_edges
                    where child_id in (select value from json_each(?))
                """, (json.dumps(list(all_sids)),)):
                    if parent_id in by_parent:
                        parent_by_child.setdefault(child_id, []).append(parent_id)

    scored = []
    for rank, c in enumerate(cands):
        vid = c["videoId"]
        weighted, total_w, obs_n = 0.0, 0.0, 0
        best_reason = None
        best_prior_reason = None
        any_label = None
        for sid, platform, kind, title in cand_sources.get(vid, ()):
            any_label = any_label or title
            w = 2.0 if kind in ("playlist", "mix", "radio", "search", "shelf", "home", "recommendations", "top") else 1.2
            kind_entry = by_kind.get((platform, kind))
            if kind_entry:
                kn, kt = kind_entry
                kind_est = (kt + kind_prior_strength * prior) / (kn + kind_prior_strength)
            else:
                kn, kt, kind_est = 0, 0.0, prior

            parent_ids = parent_by_child.get(sid, ())
            if parent_ids:
                pn = sum(by_parent[pid][0] for pid in parent_ids)
                pt = sum(by_parent[pid][1] for pid in parent_ids)
                top_pid = max(parent_ids, key=lambda pid: by_parent[pid][0])
                parent_label = by_parent[top_pid][2]
                local_prior = (pt + parent_prior_strength * kind_est) / (pn + parent_prior_strength)
            else:
                pn, pt, parent_label, local_prior = 0, 0.0, "", kind_est

            entry = by_source.get(sid)
            if entry:
                cnt, total, _, label = entry
                obs_n += cnt
                est = (total + prior_strength * local_prior) / (cnt + prior_strength)
                conf = w * (cnt / (cnt + prior_strength))
                weighted += conf * est
                total_w += conf
                if best_reason is None or conf > best_reason[0]:
                    best_reason = (conf, label, total / cnt, cnt)
            elif pn >= 2 or kn >= 2:
                group_n = pn if pn >= 2 else kn
                group_mean = (pt / pn) if pn >= 2 else (kt / kn)
                group_label = parent_label if pn >= 2 else f"{platform}/{kind}".strip("/")
                conf = w * 0.35 * (group_n / (group_n + kind_prior_strength))
                weighted += conf * local_prior
                total_w += conf
                if best_prior_reason is None or conf > best_prior_reason[0]:
                    best_prior_reason = (conf, title, group_label, group_mean, group_n, local_prior)

        pool_src = (c.get("source") or "").strip()
        if pool_src and pool_src not in _GENERIC_SOURCES:
            any_label = any_label or pool_src
            entry = by_pool.get(pool_src)
            if entry:
                cnt, total = entry
                obs_n += cnt
                est = (total + prior_strength * prior) / (cnt + prior_strength)
                conf = 1.0 * (cnt / (cnt + prior_strength))
                weighted += conf * est
                total_w += conf
                if best_reason is None or conf > best_reason[0]:
                    best_reason = (conf, pool_src, total / cnt, cnt)
        artist = diversity._a0(c)
        if artist:
            any_label = any_label or (c.get("artists") or "").split(",")[0].strip()
            entry = by_artist.get(artist)
            if entry:
                cnt, total = entry
                obs_n += cnt
                est = (total + prior_strength * prior) / (cnt + prior_strength)
                conf = 1.5 * (cnt / (cnt + prior_strength))
                weighted += conf * est
                total_w += conf
                if best_reason is None or conf > best_reason[0]:
                    best_reason = (conf, (c.get("artists") or artist).split(",")[0].strip(), total / cnt, cnt)

        base = (weighted + 0.25 * prior) / (total_w + 0.25) if total_w > 0 else prior
        bonus = 0.0
        if sampling:
            bonus = random.gauss(0.0, 0.25 * exploration / math.sqrt(obs_n + 1))
        elif obs_n == 0:
            bonus = 0.08 * exploration
        artist_n, artist_total = by_artist.get(artist) or (0, 0.0)
        sung = vocal.sung(vocal_scores.get(vid)) and not (artist_n and artist_total / artist_n >= vocal.KEEP_ARTIST_MEAN)
        by_sound = SOUND_WEIGHT * sound.get(vid, 0.0)
        by_taste = TASTE_WEIGHT * liking.get(vid, 0.0)
        score = base + bonus + by_sound + by_taste
        scored.append((score, rank, c, base, obs_n, best_reason, best_prior_reason, any_label, sung, by_sound, by_taste))

    scored.sort(key=lambda item: (-item[0], item[1]))
    scored = [item for item in scored if not item[8]] + [item for item in scored if item[8]]
    out = []
    for score, _, c, base, obs_n, best_reason, best_prior_reason, any_label, sung, by_sound, by_taste in scored[:n]:
        c["bet_score"] = round(score, 6)
        comps = {"source": round(base, 6), "source_n": obs_n}
        if best_prior_reason:
            comps["source_prior"] = round(best_prior_reason[5], 6)
        if c["videoId"] in sound:
            comps["sound"] = round(sound[c["videoId"]], 6)
        c["bet_components"] = comps
        if c["videoId"] in liking:
            comps["taste"] = round(liking[c["videoId"]], 6)
        c["bet_contributions"] = {"source": round(score - by_sound - by_taste, 6)}
        if by_sound:
            c["bet_contributions"]["sound"] = round(by_sound, 6)
        if by_taste:
            c["bet_contributions"]["taste"] = round(by_taste, 6)
        if sung:
            c["vocal_last"] = True
        else:
            c.pop("vocal_last", None)
        for disabled in ("session_mood", "bet_mood", "bet_intro", "start_moment"):
            c.pop(disabled, None)
        if best_reason:
            _, label, mean, cnt = best_reason
            c["why_pick"] = f"по источникам {score:+.2f}: {label} ({mean:+.2f}, n={cnt})"
        elif best_prior_reason:
            _, title, group_label, group_mean, group_n, _ = best_prior_reason
            c["why_pick"] = f"по источникам {score:+.2f}: новый · {title} (приор {group_label} {group_mean:+.2f}, n={group_n})"
        elif any_label:
            c["why_pick"] = f"по источникам {score:+.2f}: новый источник · {any_label}"
        else:
            c["why_pick"] = f"по источникам {score:+.2f}: новый источник"
        if by_sound >= SOUND_SAID:
            c["why_pick"] += f" · звучит как дослушанное {by_sound:+.2f}"
        elif by_sound <= -SOUND_SAID:
            c["why_pick"] += f" · звучит как пропущенное {by_sound:+.2f}"
        if by_taste >= TASTE_SAID:
            c["why_pick"] += f" · похоже на то, что ты дослушивал {by_taste:+.2f}"
        elif by_taste <= -TASTE_SAID:
            c["why_pick"] += f" · похоже на то, что ты пропускал {by_taste:+.2f}"
        if sung:
            c["why_pick"] += " · с вокалом: после всех без вокала"
        out.append(c)
    return out


# Issue #469: the timeline shows the chance that the listener keeps a track (hears it through or likes it: reward 1),
# not the raw bet, which ran about 20 points above what the tracks then earned. The chance comes from the bet through
# a logistic fit on the listener's latest plays with a recorded bet (Platt scaling), so it follows whatever the bet
# scale does. With too few plays there is no chance, and the page shows the bet as before.
KEEP_PLAYS = 300            # latest plays the fit learns from
KEEP_MIN_PLAYS = 30         # fewer: no chance is given
KEEP_WINDOW = 3000          # only the latest plays rows are looked at, by id, so no read scans the whole table (#83)
KEEP_FLOOR = 0.02           # never a sure 0% or 100%: a few hundred plays cannot promise that
KEEP_RIDGE = 1.0            # pulls the slope toward 0 (every track at the plain keep rate) while data is thin
KEEP_EVIDENCE = 20          # observations behind a bet (source_n) at which the shown chance is halfway to the fit
KEEP_HALF_LIFE = 15         # plays: for the level, each play counts half as much as the play 15 plays newer (#537)
_keep_memo = {}             # database path -> (latest play id, (intercept, slope))


def keep_fit(pairs):
    """(intercept, slope) of P(kept) = 1 / (1 + exp(-(a + b * bet))) from (bet_score, reward) pairs, newest first,
    or None. The slope (how much more a higher bet is kept) is learned from all the plays alike; the level then from
    the latest ones, each play weighing half as much as the play KEEP_HALF_LIFE plays newer (#537). The listener's mode
    changes within a session (a skim keeps almost nothing, a settled hour keeps a third), and with equal weights the
    chance lagged it by hundreds of plays, showing 26% while the latest 50 plays kept 2."""
    rows = [(max(-1.0, min(1.0, float(b))), 1.0 if float(r) >= 1.0 else 0.0, 0.5 ** (i / KEEP_HALF_LIFE))
            for i, (b, r) in enumerate(pairs)
            if isinstance(b, (int, float)) and isinstance(r, (int, float)) and math.isfinite(b) and math.isfinite(r)]
    if len(rows) < KEEP_MIN_PLAYS:
        return None
    a, b = 0.0, 0.0
    for _ in range(30):   # Newton steps on the ridge-penalised log-likelihood
        ga = gb = haa = hab = hbb = 0.0
        for x, y, _ in rows:
            p = 1.0 / (1.0 + math.exp(-(a + b * x)))
            w = p * (1.0 - p)
            ga += y - p
            gb += (y - p) * x
            haa += w
            hab += w * x
            hbb += w * x * x
        gb -= KEEP_RIDGE * b
        hbb += KEEP_RIDGE
        det = haa * hbb - hab * hab
        if det <= 1e-12:
            break
        da = (hbb * ga - hab * gb) / det
        db = (haa * gb - hab * ga) / det
        a, b = a + da, b + db
        if abs(da) < 1e-9 and abs(db) < 1e-9:
            break
    if not (math.isfinite(a) and math.isfinite(b)):
        return None
    for _ in range(30):   # the level: Newton steps on the recency-weighted log-likelihood, the slope held
        g = h = 0.0
        for x, y, weight in rows:
            p = 1.0 / (1.0 + math.exp(-(a + b * x)))
            g += weight * (y - p)
            h += weight * p * (1.0 - p)
        if h <= 1e-12:
            break
        step = max(-5.0, min(5.0, g / h))
        a += step
        if abs(step) < 1e-9:
            break
    return (a, b) if math.isfinite(a) and math.isfinite(b) else None


def keep_calibration(con):
    """The fit for this database, learned again only when a play was added. The caller holds the database lock."""
    path = _database(con)   # an in-memory database keeps no memo: two of them would share one
    latest = con.execute("select coalesce(max(id), 0) from plays").fetchone()[0]
    memo = _keep_memo.get(path) if path else None
    if memo and memo[0] == latest:
        return memo[1]
    pairs = json.loads(con.execute(
        "select json_group_array(json_array(bet_score, reward)) from (select bet_score, reward from plays "
        "where id > ? and bet_score is not null and reward is not null order by id desc limit ?)",
        (latest - KEEP_WINDOW, KEEP_PLAYS)).fetchone()[0]
        or "[]")
    fit = keep_fit(pairs)
    if path:
        _keep_memo[path] = (latest, fit)
    return fit


def keep_chance(fit, bet, evidence=None):
    """The shown chance to keep a track. evidence: how many observations the track's bet rests on (plays counted per
    source, pool and artist, `source_n`; only source_only picks carry it); with none it is 50/50, and the fitted chance takes over as plays add up
    (KEEP_EVIDENCE, the owner, 2027-01-01, #537: much uncertainty means even odds). None: the fitted chance as it is."""
    if not fit or not isinstance(bet, (int, float)) or not math.isfinite(bet):
        return None
    a, b = fit
    chance = 1.0 / (1.0 + math.exp(-(a + b * max(-1.0, min(1.0, bet)))))
    if isinstance(evidence, (int, float)) and math.isfinite(evidence):
        known = max(0.0, float(evidence)) / (max(0.0, float(evidence)) + KEEP_EVIDENCE)
        chance = 0.5 + (chance - 0.5) * known
    return round(max(KEEP_FLOOR, min(1.0 - KEEP_FLOOR, chance)), 3)


def pick(con, cands, n, lock=None, top=400, extra=None, exploration=1.0, sampling=True, trust=1.0, probe_moments=False, mode=None):
    """cands: ranked ready tracks (best first, with source). Returns the n moves most likely to hold him, each with
    keep_chance when the listener's plays allow one (#469).
    extra = (track, reward): a move that has not happened yet — bets prepared in advance for "if he skips" /
    "if he stays", so Alt+X is answered at once from a ready bet (The owner 25.10: "не хотят ждать")."""
    if mode == "source_only":
        out = pick_by_source(con, cands, n, lock=lock, top=top, exploration=exploration, sampling=sampling)
    else:
        out = _pick_signals(con, cands, n, lock=lock, top=top, extra=extra, exploration=exploration,
                            sampling=sampling, trust=trust, probe_moments=probe_moments)
    try:   # a broken calibration never stops a pick: the tracks then carry no chance
        with (lock or _lock):
            fit = keep_calibration(con)
    except Exception as e:
        fit = None
        _log_once('keep', f"selection: keep chance unavailable ({type(e).__name__})")
    for c in out:
        chance = keep_chance(fit, c.get("bet_score"), (c.get("bet_components") or {}).get("source_n"))
        if chance is None:
            c.pop("keep_chance", None)
        else:
            c["keep_chance"] = chance
    return out


def _pick_signals(con, cands, n, lock=None, top=400, extra=None, exploration=1.0, sampling=True, trust=1.0,
                  probe_moments=False):
    """The full scorer, for any selection mode but source_only."""
    cands = [c for c in cands[:top]]
    if not cands:
        return []
    with (lock or _lock):
        sess = session_mood.recent(con)
    mood_session = list(sess)
    if extra:
        sess.append(extra)
    # boldness: fast skips in a row -> explore more; a long hold -> stay close
    streak = 0
    for _, r in reversed(sess):
        if r < -0.3:
            streak += 1
        else:
            break
    explore = (0.35 + 0.25 * min(streak, 4)) * exploration
    for t in cands:
        t["_arms"] = arms(t)
    with (lock or _lock):
        table(con)
        keys = set().union(*(t["_arms"] for t in cands))
        st = _arm_stats(con, keys)
        corrections = bet_forecast.corrections(con, keys)
        hist = con.execute("select p.videoId, p.reward from plays p where p.reward is not null and p.outcome in ('like','done','end') "
                           "order by p.rowid desc limit 300").fetchall()
        account = source_graph.account_evidence(con)
        ids = [t['videoId'] for t in cands]
        intros = intro.scores(con, ids, probe=probe_moments)
        short_term = session_mood.adjustments(con, cands, mood_session)
        moods = jev_mood.score_adjustments(con, ids, mood_session)
    account_tracks = {vid: strength for vid, _, strength in account}
    account_artists = {}
    for _, artists, strength in account:
        artist = diversity._a0({'artists': artists})
        if artist:
            account_artists[artist] = max(account_artists.get(artist, 0), strength)
    sess_tr = [t for t, _ in sess]
    # Interactive source/queue choices read existing fingerprints; only the main
    # worker creates them. A control request must never load/encode a model.
    vec = diversity.vectors(con, cands + sess_tr, lock, create=False)
    hv = _stored_vectors(con, [v for v, _ in hist if v], lock)
    H = [(hv[v], r) for v, r in hist if v in hv]
    HM = np.stack([h for h, _ in H]) if H else None
    HR = np.array([r for _, r in H]) if H else None
    for t in sess_tr:
        t["_fam"] = diversity.families(diversity._text(t))
    scored = []
    for rank, c in enumerate(cands):
        # long run: Thompson sample over the arms this track has
        samples = []
        for k in c["_arms"]:
            n_, s_ = st.get(k, (0, 0.0))
            mean = s_ / (n_ + 2)
            samples.append(random.gauss(mean, explore / math.sqrt(n_ + 1)) if sampling else mean)
        longrun = sum(samples) / len(samples)
        # this game: similarity to the last moves, newest weighs most
        c["_fam"] = diversity.families(diversity._text(c))
        game, wsum = 0.0, 0.0
        for i, (t, r) in enumerate(reversed(sess)):
            w = 0.6 ** i
            sim = 1 - diversity._dist(c, t, vec.get(c["videoId"]), vec.get(t["videoId"]))
            game += w * r * sim
            wsum += w
        game = game / wsum if wsum else 0.0
        # memory: k nearest earlier plays by embedding
        mem = 0.0
        cv = vec.get(c["videoId"])
        if HM is not None and cv is not None:
            sims = HM @ cv
            idx = np.argsort(-sims)[:15]
            ws = np.clip(sims[idx], 0, None) ** 3
            if ws.sum() > 0:
                mem = float((ws * HR[idx]).sum() / ws.sum())
        prior = c.get("bet_prior", rank / len(cands))
        c["bet_prior"] = prior
        library = max(account_tracks.get(c['videoId'], 0),
                      .5 * account_artists.get(diversity._a0(c), 0))
        novelty = 0.0
        if trust < 1:
            style_arms = ["fam:" + family for family in c["_fam"]]
            if style_arms:
                novelty = sum(1 / math.sqrt(st.get(k, (0, 0))[0] + 1) for k in style_arms) / len(style_arms)
        contributions = {
            "experience": (0.25 + 0.15 * trust) * longrun,
            "game": (0.50 - 0.10 * trust) * game,
            "similarity": 0.15 * mem,
            "novelty": 0.05 * (1 - trust) * novelty,
            "prior": -0.10 * prior,
            "account": .08 * library,
        }
        if acoustic := intros.get(c["videoId"]):
            contributions["intro"] = acoustic[0]
        c.pop("session_mood", None)
        if state := short_term.get(c["videoId"]):
            c["session_mood"] = state
            contributions["session_mood"] = state["score"]
        c.pop("bet_mood", None)
        if (mood := moods.get(c["videoId"])):
            contributions["jev"] = mood[0]
            c["bet_mood"] = mood[1]
        correction = sum(corrections.get(key, 0.) for key in c["_arms"]) / len(c["_arms"])
        if correction:
            contributions["calibration"] = correction
        score = sum(contributions.values())
        scored.append((score, c, longrun, game, mem, library, contributions))
    scored.sort(key=lambda x: -x[0])
    out = []
    for score, c, lr, g, m, library, contributions in scored[:n]:
        c["bet_score"] = round(score, 6)
        c["bet_components"] = {"experience": round(lr, 6), "game": round(g, 6), "similarity": round(m, 6)}
        c["bet_contributions"] = {name: round(value, 6) for name, value in contributions.items()}
        _, c["bet_intro"], c["start_moment"] = intros.get(c["videoId"], (0, None, None))
        if library:
            c["bet_components"]["account"] = round(2 * library - 1, 6)
        top_arms = sorted(c["_arms"] & set(st), key=lambda k: -(st[k][1] / (st[k][0] + 2)))[:2]
        c["why_pick"] = (f"ставка на удержание {score:+.2f}: опыт {lr:+.2f}, эта игра {g:+.2f}, похожие {m:+.2f}"
                         + (f" · сильные стороны: {', '.join(a.split(':', 1)[1] for a in top_arms)}" if top_arms else "")
                         + (f" · рискую (пропусков подряд: {streak})" if sampling and streak >= 2 else ""))
        out.append(c)
    for c in cands:
        c.pop("_arms", None); c.pop("_fam", None)
    for t in sess_tr:
        t.pop("_fam", None)
    return out


HEALTH_N = 15          # moves compared: the last 15 against the 15 before
_alerted = [0.0]


def health(con, lock):
    """The owner 25.10: "если пропуски перестают улучшать выдачу — сигнализировать, что надо дорабатывать систему".
    Struggling = the last HEALTH_N moves hold him no better than the HEALTH_N before AND most of them are fast skips.
    Then a line goes to dev/INBOX.md (Claude reads it at the start of a music session), at most once per 2 hours."""
    with lock:
        table(con)
        rs = [r for (r,) in con.execute("select reward from plays where reward is not null order by rowid desc limit ?",
                                        (2 * HEALTH_N,))]
    if len(rs) < 2 * HEALTH_N:
        return {"state": "learning", "moves": len(rs)}
    last, prev = rs[:HEALTH_N], rs[HEALTH_N:]
    m1, m0 = sum(last) / HEALTH_N, sum(prev) / HEALTH_N
    fast = sum(1 for r in last if r <= -0.6) / HEALTH_N
    st = {"state": "ok", "recent": round(m1, 2), "before": round(m0, 2), "fast_skips": round(fast, 2)}
    if m1 <= m0 + 0.05 and fast >= 0.6:
        st["state"] = "struggling"
        import time, os
        if time.time() - _alerted[0] > 7200:
            _alerted[0] = time.time()
            path = os.path.join(player_paths.HERE, "dev", "INBOX.md")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"\n- {time.strftime('%Y-%m-%d %H:%M')} · **система (авто)**: пропуски перестали улучшать выдачу — "
                        f"последние {HEALTH_N} ходов в среднем {m1:+.2f} против {m0:+.2f} раньше, быстрых пропусков "
                        f"{round(fast * 100)}%. Надо дорабатывать подбор / источники.\n")
    return st
