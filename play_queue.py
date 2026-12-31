"""Persistent queue ordered by alternating stakes. Callers own transactions and locking."""
import json
import math
import time
from collections import deque
from itertools import groupby

MIN_TARGET = 1
INITIAL_TARGET = 2
DISCOVERY_WINDOW_SECONDS = 60
DISCOVERY_RESERVE = 4
WARM_RESERVE = 8
BURST_WINDOW_SECONDS = 12
BURST_MAX_DWELL = 2
BURST_MIN_SKIPS = 3
TRUST_CATALOG_SCALE = 400
TRUST_SAMPLE_TARGET = 8
PRIMARY_TRACKS_BETWEEN_SOUNDCLOUD = 3
# M33 bounded wait: an admitted track passed over by this many starts goes next, whatever its bet. Fairness is
# an admission rule, not a better forecast: the displayed 0-100 bet is untouched and the track is only marked.
MAX_PASSED = 6


def _finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def trust_profile(con, now, target, prepared, catalog_size):
    """Estimate trust from actual listening, forecast accuracy and catalog size."""
    rows = con.execute("""
        SELECT p.dwell_s, p.length_s, p.bet_score, p.reward, q.at
        FROM queue_transitions q
        JOIN plays p ON p.id = (
            SELECT max(id) FROM plays
            WHERE queue_id = CAST(substr(q.token, 3) AS INTEGER)
              AND outcome IN ('done', 'end', 'early', 'alt_x') AND dwell_s IS NOT NULL
        )
        WHERE q.token LIKE 'q:%' AND q.at > 0 AND q.at <= ?
        ORDER BY q.at DESC, p.id DESC LIMIT 24
    """, (now,)).fetchall()
    listened_total = listen_weight = freshness = 0
    accuracy_total = bet_weight = 0
    listen_count = bet_count = 0
    for i, (dwell, duration, bet, result, at) in enumerate(rows):
        weight = .78 ** i
        if _finite(dwell) and _finite(duration) and duration > 0:
            listened_total += weight * min(1, max(0, dwell) / duration)
            listen_weight += weight
            listen_count += 1
            freshness += weight * max(0, 1 - (now - at) / (30 * 60))
        if _finite(bet) and _finite(result):
            predicted, observed = (max(-1, min(1, value)) for value in (bet, result))
            accuracy_total += weight * (1 - abs(predicted - observed) / 2)
            bet_weight += weight
            bet_count += 1
    listened = listened_total / (listen_weight or 1)
    accuracy = accuracy_total / (bet_weight or 1)
    catalog = catalog_size / (catalog_size + TRUST_CATALOG_SCALE)
    evidence = min(1, listen_count / TRUST_SAMPLE_TARGET)
    forecast_support = min(1, bet_count / TRUST_SAMPLE_TARGET)
    coverage = .6 + .4 * min(1, prepared / 8)
    # After a break, old listening remains a prior while recent reactions rebuild trust.
    session_support = .4 + .6 * freshness / (listen_weight or 1)
    score = .65 * listened + .25 * accuracy * forecast_support + .10 * catalog
    trust = round(100 * score * evidence * coverage * session_support)
    # The first half of the scale offers only one step. Beyond it both
    # confirmed listening and the number of playable options support depth.
    additional = max(0, (trust - 50) / 50) * max(0, min(target, prepared) - 1)
    return {'selection_trust': trust, 'selection_depth': 1 + round(additional),
            'selection_metrics': {'catalog_size': catalog_size, 'listen_count': listen_count,
                                  'listened_percent': round(100 * listened, 1) if listen_count else None,
                                  'bet_count': bet_count,
                                  'bet_accuracy_percent': round(100 * accuracy, 1) if bet_count else None}}


def discovery_workload(con, now=None):
    """Size useful background work from confirmed manual switches."""
    now = time.time() if now is None else now
    columns = {row[1] for row in con.execute('PRAGMA table_info(queue_transitions)')}
    switches = 0
    if {'kind', 'at'} <= columns:
        switches = con.execute("""
            SELECT count(*) FROM queue_transitions
            WHERE kind IN ('early', 'alt_x') AND at > ? AND at <= ?
        """, (now - DISCOVERY_WINDOW_SECONDS, now)).fetchone()[0]
    return {
        'manual_switches_per_minute': switches,
        'jev_tracks': 40 + 8 * switches,
        'llm_examples': 6 + 2 * switches,
        'local_fingerprints': min(256, 32 + 16 * switches),
    }


def ensure(con):
    con.execute("""create table if not exists play_queue(
        seq integer primary key autoincrement, videoId text not null unique,
        payload text not null, added_at text not null default(datetime('now')))""")
    con.execute("""create table if not exists queue_policy(
        id integer primary key check(id=1), target integer not null, auto_streak integer not null default 0,
        last_additions integer not null default 0)""")
    con.execute('create table if not exists queue_transitions(token text primary key, kind text not null)')
    con.execute('create table if not exists exploratory_starts(id integer primary key, videoId text not null)')
    for table, columns in (('play_queue', [('passed', 'integer not null default 0')]),
                           ('queue_policy', [('pricing_key', "text not null default ''"),
                                             ('next_low', 'integer not null default 0'),
                                             ('primary_since_soundcloud', 'integer not null default 0')]),
                           ('queue_transitions', [('at', 'real not null default 0'), ('dwell_s', 'real')])):
        existing = {r[1] for r in con.execute('pragma table_info('+table+')')}
        for name, declaration in columns:
            if name not in existing:
                con.execute('alter table '+table+' add column '+name+' '+declaration)
    # Transitions are never pruned. trust_profile, read_policy and discovery_workload read only the latest ones, the
    # first two under music._lock on every selection, so they reach them through `at` instead of the whole history.
    con.execute('create index if not exists queue_transitions_at on queue_transitions(at)')


def stake_key(track):
    # A track marked vocal_last (#447: the listener skips songs) has no stake: it waits behind every staked track.
    score = track.get('bet_score')
    known = _finite(score) and not track.get('vocal_last')
    return (0 if known else 1, -score if known else 0, track.get('queue_id', 0))


def alternating_stakes(tracks, low_first=False, primary_since_soundcloud=0):
    """Alternate stakes within each scheduled source tier."""
    primary, soundcloud = deque(), deque()
    unknown = []
    for (missing, _), group in groupby(sorted(tracks, key=stake_key), key=lambda track: stake_key(track)[:2]):
        if missing:
            unknown.extend(group)
            continue
        primary_ties, soundcloud_ties = deque(), deque()
        for track in group:
            bucket = soundcloud_ties if track['videoId'].startswith('sc:') else primary_ties
            bucket.append(track)
        if primary_ties:
            primary.append(primary_ties)
        if soundcloud_ties:
            soundcloud.append(soundcloud_ties)
    ordered = []
    take_low = low_first
    while primary or soundcloud:
        use_soundcloud = bool(soundcloud) and (
            not primary or primary_since_soundcloud >= PRIMARY_TRACKS_BETWEEN_SOUNDCLOUD)
        groups = soundcloud if use_soundcloud else primary
        end = -1 if take_low else 0
        bucket = groups[end]
        ordered.append(bucket.popleft())
        if not bucket:
            del groups[end]
        primary_since_soundcloud = 0 if use_soundcloud else primary_since_soundcloud + 1
        take_low = not take_low
    # Retained library files may have no stake. Preserve their order within
    # each tier while applying the same platform policy to those files.
    primary = deque(t for t in unknown if not t['videoId'].startswith('sc:'))
    soundcloud = deque(t for t in unknown if t['videoId'].startswith('sc:'))
    while primary and soundcloud:
        if primary_since_soundcloud >= PRIMARY_TRACKS_BETWEEN_SOUNDCLOUD:
            ordered.append(soundcloud.popleft())
            primary_since_soundcloud = 0
        else:
            ordered.append(primary.popleft())
            primary_since_soundcloud += 1
    return ordered + list(primary) + list(soundcloud)


def pricing_key(con):
    return ':'.join(str(con.execute(sql).fetchone()[0]) for sql in (
        'select coalesce(max(id),0) from plays', 'select count(*) from liked', 'select count(*) from disliked'))


def reprice(con, tracks, key):
    # Update metadata by occurrence; never remove membership or replace its file.
    for track in tracks:
        row = con.execute('select payload from play_queue where seq=? and videoId=?',
                          (track.get('queue_id'), track['videoId'])).fetchone()
        if row:
            payload = json.loads(row[0])
            for name in ('bet_score', 'bet_components', 'bet_contributions', 'bet_intro', 'start_moment',
                         'bet_prior', 'why_pick', 'bet_mood', 'session_mood', 'vocal_last', 'keep_chance'):
                if name in track:
                    payload[name] = track[name]
                elif name in ('bet_mood', 'session_mood', 'vocal_last', 'keep_chance'):
                    payload.pop(name, None)
            con.execute('update play_queue set payload=? where seq=?',
                        (json.dumps(payload, ensure_ascii=False), track['queue_id']))
    con.execute('update queue_policy set pricing_key=? where id=1', (key,))


def snapshot(con):
    ensure(con)
    return read_snapshot(con)


def read_snapshot(con):
    columns = {r[1] for r in con.execute('pragma table_info(play_queue)')}
    passed = 'passed' if 'passed' in columns else '0'   # read-only callers may see a table from before M33
    rows = con.execute('select seq,payload,'+passed+' from play_queue order by seq').fetchall()
    state = con.execute('select next_low,primary_since_soundcloud from queue_policy where id=1').fetchone()
    low, primary = state or (0, 0)
    overdue = [dict(json.loads(payload), queue_id=seq, overdue=n) for seq, payload, n in rows if n >= MAX_PASSED]
    waiting = [dict(json.loads(payload), queue_id=seq) for seq, payload, n in rows if n < MAX_PASSED]
    # The longest-waiting admitted track first; the high/low alternation continues behind it.
    overdue.sort(key=lambda t: (-t['overdue'], t['queue_id']))
    return overdue + alternating_stakes(waiting, low_first=bool(low), primary_since_soundcloud=primary)


def append(con, tracks, target):
    """Admit up to the target without removing committed tracks."""
    ensure(con)
    count = con.execute('select count(*) from play_queue').fetchone()[0]
    added = 0
    for t in tracks:
        if count >= target:
            break
        payload = {k: v for k, v in t.items() if k != 'queue_id'}
        cursor = con.execute('insert or ignore into play_queue(videoId,payload) values(?,?)',
                             (t['videoId'], json.dumps(payload, ensure_ascii=False)))
        if cursor.rowcount:
            count += 1
            added += 1
    return added


def consume(con, event, probe_ready=False):
    """Only an actual start, explicit playback failure or confirmed unheard skip consumes an entry."""
    ensure(con)
    kind = str(event.get('kind') or '')
    unheard = kind == 'unheard' and event.get('manual_switch') and event.get('played') == [] and event.get('dwell') == 0
    if kind != 'start' and not kind.startswith('unplayable') and not unheard:
        return False
    queue_id = event.get('queue_id')
    if queue_id is None:
        return False
    if type(queue_id) is int and queue_id < 0:
        if not probe_ready and kind == 'start':
            return False
        cursor = con.execute('insert or ignore into exploratory_starts(id,videoId) values(?,?)',
                             (queue_id, event.get('videoId')))
        if event.get('exploratory') is not False:
            return bool(cursor.rowcount)
    else:
        cursor = con.execute('delete from play_queue where seq=? and videoId=?',
                             (queue_id, event.get('videoId')))
    if cursor.rowcount:
        # Every admitted track still waiting was passed over by this start (M33 bounded wait).
        con.execute('update play_queue set passed=passed+1')
        # The next offer takes the other end only once the current occurrence leaves the queue.
        con.execute('insert or ignore into queue_policy(id,target) select 1,max(?,count(*)+1) from play_queue',
                    (INITIAL_TARGET,))
        con.execute('''update queue_policy set next_low=1-next_low, primary_since_soundcloud=
                    case when ? then 0 else min(?,primary_since_soundcloud+1) end where id=1''',
                    (event['videoId'].startswith('sc:'), PRIMARY_TRACKS_BETWEEN_SOUNDCLOUD))
    return bool(cursor.rowcount)


def policy(con, now=None):
    """More frequent changes buy a larger buffer; longer holds buy deeper ranking.

    Writes only a new database's first row. A request that changes nothing then never asks for SQLite's write lock,
    so another connection's open write transaction cannot keep it waiting in the busy handler (#86)."""
    now = time.time() if now is None else now
    ensure(con)
    if not con.execute('select 1 from queue_policy where id=1').fetchone():
        target = max(INITIAL_TARGET, con.execute('select count(*) from play_queue').fetchone()[0])
        con.execute('insert or ignore into queue_policy(id,target) values(1,?)', (target,))
    return read_policy(con, now)


def read_policy(con, now):
    target, streak, additions, next_low, primary_since_soundcloud = con.execute(
        'select target,auto_streak,last_additions,next_low,primary_since_soundcloud from queue_policy where id=1').fetchone()
    rows = con.execute("""select coalesce(dwell_s,heard_s,0) from plays
        where outcome in ('early','alt_x','done','end')
        and at>=datetime(?,'unixepoch','-30 minutes') and at<=datetime(?,'unixepoch')
        order by id desc limit 8""", (now, now)).fetchall()
    weights = [.65 ** i for i in range(len(rows))]
    cadence = (sum(max(0, float(row[0])) * w for row, w in zip(rows, weights)) /
               sum(weights)) if weights else 30.0
    # served.at is always datetime('now') text, so its text maximum is the latest start: convert that one value only.
    started = con.execute("select cast(strftime('%s',max(at)) as real) from served").fetchone()[0]
    if started is not None:
        cadence = max(cadence, max(0, now - started))
    depth = 400 if cadence >= 30 else 240 if cadence > 8 else 80
    recent = con.execute('select kind,dwell_s,at from queue_transitions where at between ? and ? '
                         'order by at desc,rowid desc limit 5', (now-45, now)).fetchall()
    rapid = (len(recent) >= 3 and all(k in ('early', 'alt_x') and d is not None and d <= 8
                                    for k, d, _ in recent[:3]) and (started is None or now-started < 30))
    fast_skips = 0
    for kind, dwell, at in recent:
        if kind not in ('early', 'alt_x') or not _finite(dwell) or not 0 <= dwell <= BURST_MAX_DWELL or now-at > BURST_WINDOW_SECONDS:
            break
        fast_skips += 1
    skip_burst = fast_skips if fast_skips >= BURST_MIN_SKIPS else 0
    return {'rapid_skipping': rapid, 'queue_target': target, 'auto_streak': streak, 'last_queue_additions': additions, 'candidate_budget': depth,
            'skip_burst': skip_burst, 'discovery_reserve': 12 if skip_burst >= 5 else WARM_RESERVE if skip_burst else DISCOVERY_RESERVE,
            'cadence_seconds': round(cadence, 1),
            'exploration': .1 if cadence >= 30 else .5 if cadence > 8 else 1.0,
            'next_low': bool(next_low), 'primary_since_soundcloud': primary_since_soundcloud}


def note_transition(con, event, now=None):
    """Manual: append two; first natural end: zero; later consecutive ends: one."""
    kind = event.get('kind')
    manual = kind in ('early', 'alt_x') and bool(event.get('manual_switch'))
    if not manual and kind != 'end':
        return None
    plan = policy(con, now)
    identity = ('q:' + str(event['queue_id'])) if event.get('queue_id') is not None else 'track:' + str(event.get('videoId'))
    cursor = con.execute('insert or ignore into queue_transitions(token,kind,at,dwell_s) values(?,?,?,?)',
                         (identity, kind, time.time() if now is None else now, event.get('dwell')))
    if not cursor.rowcount:
        return None
    streak = 0 if manual else plan['auto_streak'] + 1
    additions = 2 if manual else int(streak >= 2)
    # Every advance consumes one queued entry. Two admissions therefore grow
    # the planned queue by one, zero admissions drain one, and one keeps its size.
    target = max(MIN_TARGET, plan['queue_target'] + additions - 1)
    con.execute('update queue_policy set target=?,auto_streak=?,last_additions=? where id=1',
                (target, streak, additions))
    return additions
