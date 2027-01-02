# -*- coding: utf-8 -*-
"""Queue side of the own player (2026-10-24: an interface of its own instead of a playlist). The page
plays complete local audio files from a committed SQLite FIFO and reports what really happens (start / progress /
end / skip / unplayable), so listening data is exact.

  next_tracks()   what the page plays next: the committed queue plus the ready reserve (GET /api/next)
  on_event()      a start, end, skip or failure the page reports (POST /api/event)
  on_rate()       a like or dislike (POST /api/rate; a DISLIKE after 70% heard stays local, M49)
  track_info(), stats()   details and diagnostics for the page

The HTTP server is server.py, commands from the keys to the page go through page_bus.py, and Windows volume
records live in volume_events.py.
The server runs as a thread of the worker (music.py worker), so it is always up.
"""
import json, math, os, random, secrets, sqlite3, threading, time
from collections import defaultdict
from contextlib import closing, contextmanager, nullcontext
from itertools import islice, zip_longest
from pathlib import Path
from urllib.parse import quote

import diversity
import music
import misskip
import retention
import updates
import bet_forecast
import local_audio
import drive_audio
import source_graph
import play_queue
import jev_mood
import feedback
import catalog
import intro
import volume_events
import player_paths
import snippets
from rules import vocal


def played_segments(played):
    """The stretches of the track that really sounded ([[start, end], ...] in seconds, after seeks), kept as JSON
    instead of being thrown away once dwell_s is summed (The owner 2026-12-08). None when the page sent none."""
    if not isinstance(played, list):
        return None
    spans = []
    for span in played[:200]:
        if isinstance(span, (list, tuple)) and len(span) == 2:
            a, b = volume_events.number(span[0]), volume_events.number(span[1])
            if a is not None and b is not None and 0 <= a <= b:
                spans.append([round(a, 3), round(b, 3)])
    return json.dumps(spans)


def _tables(con):
    with music._lock:
        con.execute("create table if not exists served(videoId text primary key, at text)")
        con.execute("create table if not exists unplayable(videoId text primary key, at text)")
        music.plays_table(con)
        retention.table(con)
        play_queue.ensure(con)
        feedback.ensure(con)
        source_graph.ensure(con)
        volume_events.volume_table(con)
        con.commit()


def _blocked(con, ids=None):
    """What may not be offered again: served in the last 3 days, unplayable, heard through, or just left unheard.
    With ids, only those of them: each table is read by key, so a busy worker fetches a few rows, not thousands."""
    arms = ("select videoId from served where at > datetime('now','-3 day')", "select videoId from unplayable",
            "select videoId from plays where outcome='done'",
            "select videoId from plays where outcome='unheard' and at > datetime('now','-30 minutes')")
    if ids is None:
        return {r[0] for r in con.execute(' union '.join(arms))}
    keyed = ' union '.join(arm + (' and' if ' where ' in arm else ' where') + ' videoId in (select value from json_each(?))'
                           for arm in arms)
    return {r[0] for r in con.execute(keyed, (json.dumps(list(ids)),) * len(arms))}


def _already_unheard(con, event):
    return con.execute("select 1 from plays where queue_id=? and videoId=? and outcome='unheard' limit 1",
                       (event.get('queue_id'), event.get('videoId'))).fetchone() is not None


_selection_lock = threading.Lock()
# The page's events do not wait for a selection in flight, which can take minutes. A selection that read the
# exclusions before a start was committed learns about that start here and leaves the track out.
# Lock order: _selection_lock, then music._lock, then _started_guard, which guards only the two names below.
# An event takes music._lock without _selection_lock and commits before it releases music._lock.
_started_guard = threading.Lock()
_started = set()   # (database, videoId) of the starts recorded since a selection last read the exclusions
_open_views = 0    # queue views in flight: they read the database without any lock
_EXPLORATION_POOL = 96
SPARE_OPTIONS = 8   # options offered beyond the reserve, for a burst of skips (#441)
_GENERIC_SOURCES = {'', 'youtube_recommendations'}


def _note_started(vid):
    """Called under music._lock, in the block that commits the start."""
    with _started_guard:
        _started.add((music.DB, vid))


def _forget_started():
    """Called under music._lock, in the block where a selection reads the exclusions. Every start noted so far has
    left its own block, so this read and every later one see its `served` row. A queue view in flight may still hold
    an older snapshot of the database: while there is one, the ids stay for the next selection."""
    with _started_guard:
        if not _open_views:
            _started.clear()


def _not_started(tracks):
    recent = _recent_ids()
    with _started_guard:
        return [t for t in tracks if (music.DB, t['videoId']) not in _started and t['videoId'] not in recent]


# The tracks the asking page played last (GET /api/next?recent=...), for this thread's selection only. A busy worker
# takes seconds to record each start, and the page asks for the next tracks while its starts are still on their way:
# without them, a selection offered again what had just played, and after a few quick skips the page had nothing to
# switch to (#392).
_recent = threading.local()
RECENT_MAX = 50
HELD_MAX = 16   # held ids server.py passes on: the page keeps 16 spares (player.html SPARES_KEPT)


def _recent_ids():
    return getattr(_recent, 'ids', frozenset())


@contextmanager
def _open_view():
    """Around a queue view that reads the database without any lock: started ids are kept until it has finished."""
    global _open_views
    with _started_guard:
        _open_views += 1
    try:
        yield
    finally:
        with _started_guard:
            _open_views -= 1


# What this thread's latest next_tracks spent its time on, for the worker log's line about a slow or failed /api/next
# (server.note_slow, issue #288): seconds per step while it runs, then the total, the tracks offered, the Drive sign-in.
_timing = threading.local()
_TIMED_STEPS = ('view', 'remembered', 'selection lock', 'music lock', 'policy')


def _spent(step, seconds):
    steps = getattr(_timing, 'running', None)
    if steps is not None:
        steps[step] = steps.get(step, 0.0) + seconds


def _timed(step, work, *args):
    """work(*args), its time counted under step, also when it raises."""
    began = time.monotonic()
    try:
        return work(*args)
    finally:
        _spent(step, time.monotonic() - began)


def next_timing():
    """This thread's latest next_tracks for the worker log, '' when it has made none: 'view 2 ms, selection lock
    310 ms, music lock 0 ms, policy 1 ms, selection 95 ms, 3 options, Drive ok'. music lock counts every wait of the
    full selection for music._lock, local_audio's and retention's included (music._Lock); selection is the rest of its
    time. A quick answer from the committed queue has only view; there are no options when it failed."""
    steps = getattr(_timing, 'steps', None)
    if not steps or 'total' not in steps:
        return ''
    parts = [f'{step} {round(steps[step] * 1000)} ms' for step in _TIMED_STEPS if step in steps]
    if 'music lock' in steps:   # the full selection ran, or began
        rest = steps['total'] - sum(steps.get(step, 0.0) for step in _TIMED_STEPS)
        parts.append(f'selection {round(max(0.0, rest) * 1000)} ms')
    if 'options' in steps:
        parts.append(f"{steps['options']} option{'' if steps['options'] == 1 else 's'}")
    return ', '.join(parts + [f"Drive {steps['drive']}"])


def selection_mode():
    """Active live selection algorithm (M69: source_only by default; MUSIC_SELECTION_MODE=full restores all signals)."""
    return (os.environ.get('MUSIC_SELECTION_MODE') or 'source_only').strip().lower()


def _interleave(groups):
    return [item for row in zip_longest(*groups) for item in row if item is not None]


def _discovery_order(candidates, source_key=None):
    groups = defaultdict(lambda: defaultdict(list))
    for track in candidates:
        origin = source_key(track) if source_key else track['source']
        groups[track['platform']][origin].append(track)
    return _interleave(_interleave(sources.values()) for sources in groups.values())


def _real_sources(con, video_ids):
    """Map videoIds to a non-historical source_id from track_sources (one json_each query)."""
    if not video_ids:
        return {}
    source_graph.ensure(con)
    rows = con.execute("""
        select ts.videoId, min(ts.source_id)
        from track_sources ts
        join sources s on s.source_id = ts.source_id
        where ts.videoId in (select value from json_each(?))
          and s.kind != 'historical'
        group by ts.videoId
    """, (json.dumps(list(video_ids)),)).fetchall()
    return dict(rows)


def _pool_sources(con, video_ids):
    """The pool's source of each of these videoIds ({videoId: source}; one not in the pool is left out). SQLite builds
    the map and Python fetches it as one row, however many ids are asked: Python's sqlite3 gives up the GIL for each
    row it fetches, so while other threads keep Python busy, a read of one row per track (the whole pool, as the queue
    request read it before) held music._lock for tens of seconds (issue #292)."""
    ids = list(video_ids)
    if not ids:
        return {}
    found = con.execute('select json_group_object(videoId, source) from pool '
                        'where videoId in (select value from json_each(?))', (json.dumps(ids),)).fetchone()[0]
    return json.loads(found)


def _top_source_candidates(con, blocked, limit=48, per_source=4):
    """Fetch unplayed ready tracks directly from proven positive-reward real sources (M69), best source first
    (retention.top_sources: from the source-history memo, #83). The caller holds music._lock."""
    if not con.execute("select 1 from sqlite_master where type='table' and name='plays'").fetchone():
        return []
    top_sources = retention.top_sources(con)
    if not top_sources:
        return []
    out, seen = [], set()
    for sid in top_sources:
        rows = con.execute("""
            select a.videoId, a.title, a.artists
            from track_sources ts
            join local_audio a on a.videoId = ts.videoId
            left join disliked d on d.videoId = a.videoId
            where ts.source_id = ? and a.state = 'ready' and a.retained = 0 and d.videoId is null
            order by a.updated desc
            limit ?
        """, (sid, per_source * 3)).fetchall()
        taken = 0
        for vid, title, artists in rows:
            if vid in blocked or vid in seen:
                continue
            seen.add(vid)
            out.append((vid, title, artists))
            taken += 1
            if taken >= per_source or len(out) >= limit:
                break
        if len(out) >= limit:
            break
    return out


# #490 (2027-01-01): tracks the listener kept come back. _blocked() leaves out every track ever heard through, so
# from mid-December almost nothing the listener liked played again, while over the whole history a repeat of a kept
# track was kept 66% of the time and a first play 44% (about 30% since the archive-only picks). A third of the
# options, rounded up, are such tracks: held through or liked (mean reward at least FAVOURITE_MEAN), audio ready, not
# disliked or unplayable, and not started in the last 3 days (the `served` arm of _blocked), least recently played
# first. They go through the same playable walk as the other options, so a shown track still plays (H1).
FAVOURITE_SHARE = 1 / 3
FAVOURITE_MEAN = 0.5
FAVOURITE_WINDOW = 5000   # only the latest plays rows, by id, so the read never walks the whole table (#83)
FAVOURITE_POOL = 24       # favourites walked per answer, least recently played first
FAVOURITE_PREFETCH = 2    # uncached kept tracks asked from Drive per answer, before any other recording (#518)
COLD_PREFETCH = 6         # other uncached recordings asked per answer while Drive is the only store (queue of 8)
SOUND_ARCHIVE_POOL = 5000   # uncached measured recordings whose sound is weighed per answer (#528): about 10 MB of math
SOUND_ASK_MIN = 0.02        # smaller pulls do not move a recording ahead of the walk's usual asks
SOUND_USUAL_ASKS = 2        # of the COLD_PREFETCH places, these stay with the walk's usual asks, to keep exploring
TASTE_PULL = retention.TASTE_WEIGHT / retention.SOUND_WEIGHT   # the Drive asks weigh taste against the session as picks do
SOUND_ASK_LOOK = 24         # most alike recordings checked for a Drive registration, under the lock, per answer


def _favourite_rows(con, exclude, limit=FAVOURITE_POOL):
    """(videoId, title, artists) of tracks the listener kept, least recently played first. The caller holds
    music._lock on the shared connection, or reads on a read-only connection of its own (#580). A database without
    the tables yet has none."""
    try:
        rows = con.execute("""
            select p.videoId, max(a.title), max(a.artists), max(p.at) as last
            from plays p join local_audio a on a.videoId = p.videoId
            where p.id > (select coalesce(max(id), 0) from plays) - ? and p.reward is not null and a.state = 'ready'
              and not exists (select 1 from disliked d where d.videoId = p.videoId)
              and not exists (select 1 from unplayable u where u.videoId = p.videoId)
              and not exists (select 1 from served s where s.videoId = p.videoId and s.at > datetime('now','-3 day'))
              and not exists (select 1 from plays h where h.videoId = p.videoId and h.outcome = 'unheard'
                              and h.at > datetime('now','-30 minutes'))
            group by p.videoId
            having max(p.reward) >= 1 and avg(p.reward) >= ?
            order by last, p.videoId
        """, (FAVOURITE_WINDOW, FAVOURITE_MEAN)).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for vid, title, artists, _ in rows:
        if vid in exclude or music.title_rules_fail(title, artists or ''):
            continue
        out.append((vid, title, artists))
        if len(out) >= limit:
            break
    return out


def _sound_first(con, cold, rows, cached, current, exclude=()):
    """The uncached recordings in the order they are asked from Drive (#528). While Drive is the only store only
    cached recordings are offered, so this is where the session's sound reaches the whole archive: a skim that holds
    one sound longer fetches more of it. Among the walkable uncached recordings with a measured sound (rows: the walk's
    (videoId, title, artists); at most SOUND_ARCHIVE_POOL of them, a sample that changes with the current track), those
    that sound like what held the listener come first, most alike first, leaving SOUND_USUAL_ASKS places to the walk's
    usual asks (cold) of unknown or neutral sound; the usual asks that sound like what was left quickly go last.
    retention.sound_pull weighs each play of the session by its reward, which grows with every second the listener
    held it, here taken from the session's recency-weighted mean: while the listener skims every play is a skip, and
    plain rewards would only push away. The listener's whole record adds its taste (#570, retention.taste: nearer to
    what they kept than to what they skipped), so a skim that keeps nothing still fetches what they liked before.
    Vectors come from memory (retention.sound_known, sound_archive); without a session or a record, a measured sound
    or a readable record the asks are the walk's, as before. exclude: already asked (kept tracks), never asked twice."""
    try:
        with music._lock:
            session = retention.session_plays(con)
            kept, skipped = retention.taste_record(con)
            if not session and len(kept) < retention.TASTE_MIN_KEPT:
                return cold
            heard_vectors, reference = retention.sound_known(con, cold + [vid for vid, _ in session] + kept + skipped)
            archive = retention.sound_archive(con)
        vectors = {**archive, **heard_vectors}
        heard = [(vid, reward) for vid, reward in session if vid in vectors]
        weights = [retention.SOUND_DECAY ** i for i in range(len(heard))]
        mean = sum(w * r for w, (_, r) in zip(weights, heard)) / sum(weights) if len(heard) > 1 else 0.0
        mean = min(mean, 0.0)   # only a skimming session is centred: kept tracks keep their full pull (review of #528)
        usual = set(cold)
        titles = {vid: (title, artists) for vid, title, artists in rows}
        left_out = usual | set(cached) | {current} | {vid for vid, _ in session}
        others = [vid for vid in titles if vid in archive and vid not in left_out]
        if len(others) > SOUND_ARCHIVE_POOL:
            others = random.Random(current).sample(others, SOUND_ARCHIVE_POOL)
        candidates = [vid for vid in cold if vid in vectors] + others
        pull = retention.sound_pull([(vid, reward - mean) for vid, reward in heard], vectors, candidates, reference)
        liking = retention.taste(kept, skipped, vectors, candidates)   # the whole record's taste (#570)
        pull = {vid: pull.get(vid, 0.0) + TASTE_PULL * liking.get(vid, 0.0) for vid in set(pull) | set(liking)}
    except Exception as e:
        retention._log_once('sound-cold', "selection: sound unreadable, Drive is asked in the walk's order "
                                          f"({type(e).__name__})")
        return cold
    toward = [vid for vid in sorted(candidates, key=lambda vid: -pull.get(vid, 0.0))
              if pull.get(vid, 0.0) > SOUND_ASK_MIN and vid not in exclude
              and (vid in usual or not music.title_rules_fail(titles.get(vid, ('', ''))[0], titles.get(vid, ('', ''))[1] or ''))][:SOUND_ASK_LOOK]
    try:   # one that can never download would else hold a lead place for the whole session (review of #528)
        toward = _fetchable(con, toward, COLD_PREFETCH)
    except Exception as e:
        retention._log_once('sound-fetchable', f"selection: Drive registrations unreadable ({type(e).__name__})")
        toward = []
    away = sorted((vid for vid in cold if pull.get(vid, 0.0) < -SOUND_ASK_MIN), key=lambda vid: -pull[vid])
    neutral = [vid for vid in cold if vid not in toward and vid not in away]
    lead = max(0, COLD_PREFETCH - min(SOUND_USUAL_ASKS, len(neutral)))
    return toward[:lead] + neutral + toward[lead:] + away


def _fetchable_favourites(con, ids):
    """The first FAVOURITE_PREFETCH of these uncached kept tracks that a prefetch can fetch: registered on Drive, small
    enough for a RAM buffer, not barred after a failure. One that never downloads (a long mix, a missing
    registration) would else hold its place at the head of the least recently played forever (review of #518)."""
    return _fetchable(con, ids, FAVOURITE_PREFETCH)


def _fetchable(con, ids, n):
    with music._lock:
        held = drive_audio.recordings(con, ids)
    return [vid for vid in ids if vid in held and drive_audio.fetchable(held[vid])][:n]


def _favourite_count(reserve):
    return math.ceil(reserve * FAVOURITE_SHARE) if reserve > 0 else 0


def _spare_pick(bets, chosen_ids, reserve, cluster_by_id, mode):
    """The spares keep the options' share of kept tracks (#553): kept tracks score high, so spares drawn from all
    scores were mostly replays, and a skim that ran past the options heard replays instead of new sound. Kept tracks
    fill the spare places that no new track is left for, so the spares are never fewer than before. Songs (#447)
    come after every other spare, new or kept, as in the chosen options."""
    walk = reserve + SPARE_OPTIONS   # the new walk always has room for the untried-source slot, as before
    new = [t for t in _diverse_pick([t for t in bets if not t.get('favourite')], walk, cluster_by_id,
                                    reserve_explore=(mode == 'source_only')) if t['videoId'] not in chosen_ids]
    kept = [t for t in _diverse_pick([t for t in bets if t.get('favourite')], walk, {}) if t['videoId'] not in chosen_ids]
    new_plain = [t for t in new if not t.get('vocal_last')]
    kept_plain = [t for t in kept if not t.get('vocal_last')]
    kept_plain = kept_plain[:max(_favourite_count(SPARE_OPTIONS), SPARE_OPTIONS - len(new_plain))]
    new_plain = new_plain[:SPARE_OPTIONS - len(kept_plain)]
    songs = [t for t in new + kept if t.get('vocal_last')]
    return ([t for pair in zip_longest(new_plain, kept_plain) for t in pair if t is not None] + songs)[:SPARE_OPTIONS]


def _diverse_pick(scored, limit, cluster_by_id, reserve_explore=False, explore_slot=None):
    """Keep scored order while avoiding duplicate real sources or primary artists in one batch. Tracks marked
    vocal_last (#447: the listener skips songs) fill only what the others leave, so the page never chooses among
    songs while another option exists."""
    songs = [t for t in scored if t.get('vocal_last')]
    scored = [t for t in scored if not t.get('vocal_last')]
    # One slot goes to an untried source (M69). A caller that fills part of the answer elsewhere (#490) says whether
    # the whole answer is large enough for it; by default a pick of four or more is.
    explore = reserve_explore and limit >= 1 and (limit >= 4 if explore_slot is None else explore_slot)
    picked, rest = [], []
    seen_sources, seen_artists = set(), set()
    exploit_limit = limit - 1 if explore else limit
    for track in scored:
        src = cluster_by_id.get(track['videoId']) or ''
        artist = diversity._a0(track)
        if (src and src in seen_sources) or (artist and artist in seen_artists):
            rest.append(track)
            continue
        if len(picked) < exploit_limit:
            picked.append(track)
            if src:
                seen_sources.add(src)
            if artist:
                seen_artists.add(artist)
        else:
            rest.append(track)
    if explore and len(picked) < limit:
        picked_ids = {t['videoId'] for t in picked}
        untried = next((t for t in scored if t['videoId'] not in picked_ids
                        and (t.get('bet_components') or {}).get('source_n', 0) == 0
                        and not ((cluster_by_id.get(t['videoId']) or '') in seen_sources)
                        and not (diversity._a0(t) in seen_artists)), None)
        if untried is not None:
            picked.append(untried)
    if len(picked) < limit:
        picked_ids = {t['videoId'] for t in picked}
        for track in rest:
            if track['videoId'] not in picked_ids:
                picked.append(track)
                picked_ids.add(track['videoId'])
                if len(picked) >= limit:
                    break
    return picked + songs[:max(0, limit - len(picked))]


# #567 (the owner, 2027-01-01): offer only tracks whose sound is measured, so that the sound-based picks (#507, #528,
# #570) work on every option; nothing is deleted, and an unmeasured track is offered once the backfill has measured
# it. Playback never breaks for it: while too few measured tracks are playable for one answer's options and spares,
# every track is offered, as before. MEASURED_ONLY off offers every track always.
MEASURED_ONLY = True
MEASURED_ENOUGH = SPARE_OPTIONS   # beyond the reserve: the options and the spares of one answer


def _measured_only(con, options, favourites, reserve):
    """(options, favourites) without the tracks whose sound is not measured, when at least the reserve and
    MEASURED_ENOUGH more measured new options are playable; otherwise both as they were. Only the new options count:
    the backfill measures played tracks first, so kept tracks alone would pass and leave an answer of replays (review
    of #567). The Drive asks are left alone: _sound_first already asks measured recordings first, and cutting the
    unmeasured ones after the asks were counted would ask Drive for fewer. What is measured comes from memory
    (retention.sound_known); a broken sound record leaves both as they were."""
    if not MEASURED_ONLY or not options:
        return options, favourites
    try:
        with music._lock:
            vectors, _ = retention.sound_known(con, [t['videoId'] for t in options + favourites])
    except Exception as e:
        retention._log_once('measured-only', f"selection: sound record unreadable, unmeasured tracks offered too ({type(e).__name__})")
        return options, favourites
    measured = set(vectors)
    if sum(t['videoId'] in measured for t in options) < reserve + MEASURED_ENOUGH:
        return options, favourites   # too few measured yet: every track, as before
    return [t for t in options if t['videoId'] in measured], [t for t in favourites if t['videoId'] in measured]


# #616 (the owner, 2027-01-02, who found most of the downloaded archive junk): the options leave out the new
# recordings that sound as far from the listener's record as the farthest half of the measured archive
# (retention.taste_far); on a first play the farther half was kept 26% of the time against 41% (all plays; since
# 2026-12-20, 17% against 21%). Nothing is deleted; kept tracks are never left out; while too few near ones are
# playable for one answer, every option stays, because playback never breaks. NEAR_ONLY off offers them all. The
# Drive asks are left as they were (_sound_first already asks by sound; a follow-up may skip far ones there too).
NEAR_ONLY = True


def _near_only(con, options, reserve):
    """options without those retention.taste_far names, when at least the reserve and MEASURED_ENOUGH more stay;
    otherwise as they were. Only the reads hold the worker's lock; the math runs outside it, as in _sound_first. A
    broken sound record leaves them as they were."""
    if not NEAR_ONLY or not options:
        return options
    ids = [t['videoId'] for t in options]
    try:
        with music._lock:
            inputs = retention.taste_far_inputs(con, ids)
        far = retention.taste_far(inputs, ids)
    except Exception as e:
        retention._log_once('near-only', f"selection: taste unreadable, far tracks offered too ({type(e).__name__})")
        return options
    near = [t for t in options if t['videoId'] not in far]
    return near if len(near) >= reserve + MEASURED_ENOUGH else options


def _start_fraction(track, rapid):
    moment, duration = track.get('start_moment'), track.get('duration_s')
    if rapid and type(moment) in (int, float) and type(duration) in (int, float) and 8 <= moment < duration - 8:
        return moment / duration
    return 0


def _exploration_options(con, current, blocked, parked, plan, profile, playable):
    """Return playable options and their distances, without admitting a next track."""
    mode = selection_mode()
    if mode == 'source_only':
        retention.prepare_source_history(con)   # without the lock, so that the top sources below come from memory
    with music._lock:
        top_rows = _top_source_candidates(con, blocked) if mode == 'source_only' else []
        rows = con.execute('''select a.videoId,a.title,a.artists from local_audio a
            left join disliked d on d.videoId=a.videoId where a.state='ready' and a.retained=0 and d.videoId is null
            order by a.updated desc''').fetchall()
        anchor = con.execute('select title,artists from tracks where videoId=? union all '
                             'select title,artists from local_audio where videoId=? limit 1', (current, current)).fetchone()
        favourite_rows = _favourite_rows(con, parked | {current} | set(_recent_ids()))
    top_ids = {r[0] for r in top_rows}
    rows = [row for row in rows if row[0] not in blocked and row[0] not in top_ids]
    reserve = plan['discovery_reserve']
    pool_target = max(reserve * 12, _EXPLORATION_POOL)
    if plan['skip_burst'] or len(rows) + len(top_rows) > reserve:
        random.Random(current).shuffle(rows)
    combined_rows = top_rows + rows
    # While Drive is the only store, a recording can play now only if it is already in RAM or in the disk cache.
    # The request read that once (playable), so the walk needs no database or disk until it has its candidates.
    cached = playable['cloud'] if playable['cloud_primary'] else None
    options, picked, cold = [], [], []
    for start in range(0, len(combined_rows), pool_target):
        chunk = [dict(videoId=vid, title=title, artists=artists, source='', platform=catalog.player_identity(vid)[0])
                 for vid, title, artists in combined_rows[start:start + pool_target]
                 if not music.title_rules_fail(title, artists or '')]
        if cached is not None:
            picked.extend(t for t in chunk if t['videoId'] in cached)
            # As before, the first two recordings of each chunk that are not cached yet are asked from Drive.
            cold.extend([t['videoId'] for t in chunk if t['videoId'] not in cached][:2])
        elif chunk:
            options.extend(local_audio.ready_tracks(con, chunk))
        if len(options) + len(picked) >= pool_target:
            break
    if picked:
        options = local_audio.ready_tracks(con, picked)
    favourites = [dict(videoId=vid, title=title, artists=artists, source='', platform=catalog.player_identity(vid)[0])
                  for vid, title, artists in favourite_rows if vid not in {t['videoId'] for t in options}]
    if cached is not None:
        # Kept tracks are asked first (#518): the walk above can name a hundred cold recordings while the prefetch
        # queue holds 8 and drops the rest, so kept ones asked after them seldom became playable. Being first, they
        # take the first place that frees up in each answer; the others are held to COLD_PREFETCH.
        kept_asks = _fetchable_favourites(con, [t['videoId'] for t in favourites if t['videoId'] not in cached])
        cold = kept_asks + [vid for vid in _sound_first(con, cold, combined_rows, cached, current, set(kept_asks))
                            if vid not in kept_asks][:COLD_PREFETCH]
        favourites = [t for t in favourites if t['videoId'] in cached]
    favourites = local_audio.ready_tracks(con, favourites) if favourites else []
    options, favourites = _measured_only(con, options, favourites, reserve)
    options = _near_only(con, options, reserve)
    if cold:
        local_audio.prefetch(con, cold)
    with music._lock:
        # The pool's sources of the options kept and of the current track only, not of every track walked (#292)
        origins = _pool_sources(con, [t['videoId'] for t in options + favourites] + [current])
        real_src = _real_sources(con, [t['videoId'] for t in options + favourites])
    for t in favourites:
        t['source'] = origins.get(t['videoId']) or ''
    for t in options:
        t['source'] = origins.get(t['videoId']) or ''
    cluster_by_id = {
        t['videoId']: real_src.get(t['videoId']) or (t['source'] if t['source'] not in _GENERIC_SOURCES else '')
        for t in options
    }
    options = _discovery_order(options, source_key=lambda t: cluster_by_id.get(t['videoId']) or t['source'])[:pool_target]
    if len(options) < reserve:
        options.extend(local_audio.library_tracks(con, n=reserve - len(options),
                                                  exclude=parked | {current} | {t['videoId'] for t in options}))
    favourite_ids = {t['videoId'] for t in favourites}
    bets = retention.pick(con, [dict(t) for t in options + favourites], len(options) + len(favourites),
                          lock=music._lock, sampling=False, trust=profile['selection_trust']/100,
                          probe_moments=plan['rapid_skipping'], mode=mode)
    for t in bets:
        if t['videoId'] in favourite_ids:
            t['favourite'] = True
            t['why_pick'] = 'заходил раньше · ' + (t.get('why_pick') or '')
    loved = [t for t in bets if t.get('favourite')]
    # A sung kept track takes no kept slot: songs fill only what the others leave (#447).
    fresh = _diverse_pick([t for t in bets if not t.get('favourite')],
                          reserve - min(_favourite_count(reserve), sum(not t.get('vocal_last') for t in loved)),
                          cluster_by_id, reserve_explore=(mode == 'source_only'), explore_slot=reserve >= 4)
    kept = _diverse_pick(loved, reserve - len(fresh), {})   # and they fill what new options leave
    chosen = [t for pair in zip_longest(fresh, kept) for t in pair if t is not None]
    # Spares (#441): the next best options after the chosen ones, marked `spare`. The page takes one only once every
    # option of this answer has played, so a third or fourth quick skip sounds at once instead of waiting for a busy
    # worker's next answer; while options are left, the page chooses among the same ones as before.
    chosen_ids = {t['videoId'] for t in chosen}
    spares = _spare_pick(bets, chosen_ids, reserve, cluster_by_id, mode)
    reference = (dict(videoId=current, title=anchor[0], artists=anchor[1], source=origins.get(current) or '')
                 if anchor else None)
    distances = diversity.probe_distances(con, chosen, reference, music._lock) if chosen else {}
    near = _sound_near(con, chosen + spares, current)
    moments = _moments(chosen + spares)
    by_id = {t['videoId']: t for t in chosen + spares}
    with music._lock:
        artwork = catalog.artwork_urls(con, by_id)
        return [dict(t, queue_id=-(secrets.randbits(52) or 1),
                     exploratory=bool(plan['skip_burst']) or profile['selection_trust']<=50,
                     distances={} if spare else distances[t['videoId']], sources=source_graph.sources_for(con, t['videoId']),
                     start_fraction=_start_fraction(t, plan['rapid_skipping']),
                     excerpt=t['videoId'].startswith('tt:'), artwork_urls=artwork.get(t['videoId'], []),
                     **({'sound_near': near[t['videoId']]} if t['videoId'] in near else {}),
                     **({'moments': moments[t['videoId']]} if t['videoId'] in moments else {}),
                     **({'spare': True} if spare else {}))
                for spare, group in ((False, chosen), (True, spares)) for t in group]


SOUND_NEAR_RECENT = 8   # the page's latest plays that options are compared with, beside the worker's session


MOMENTS_WAIT_S = 0.2   # a locked snippet store is skipped, never waited for: /api/next answers a skip


def _moments(options):
    """{videoId: [s, ...]} of the options' signature moments from the snippet store (#543), which the skip wind lands
    on (#556). Read-only on its own file; a missing or broken store gives none, and the wind jumps evenly as before."""
    try:
        if not os.path.exists(player_paths.SNIPPETS):
            return {}
        con = snippets.connect(readonly=True, timeout=MOMENTS_WAIT_S)
        try:
            return snippets.moments(con, [t['videoId'] for t in options])
        finally:
            con.close()
    except Exception as e:
        retention._log_once('moments', f"selection: moments unreadable, the wind jumps evenly ({type(e).__name__})")
        return {}


def _sound_near(con, options, current):
    """{videoId: {other: likeness}} of the options against the session's latest plays, the current track and each
    other (retention.sound_near, #507). Vectors come from memory (retention.sound_known: no read of audio_features
    here); a broken sound record gives none, and the page then chooses as before."""
    try:
        ids = [t['videoId'] for t in options]
        # The page's latest plays too: while the listener skims, a skip reaches the plays table after the next ask.
        played = list(getattr(_recent, 'order', ()))[-SOUND_NEAR_RECENT:]
        with music._lock:
            session = [vid for vid, _ in retention.session_plays(con)]
            against = list(dict.fromkeys([*session, *reversed(played), *([current] if current else []), *ids]))
            vectors, reference = retention.sound_known(con, against)
        return retention.sound_near(vectors, ids, against, reference)
    except Exception as e:
        retention._log_once('sound-near', f"selection: sound likeness unreadable, the page chooses without it ({type(e).__name__})")
        return {}


def _eligible_committed(con, committed, current, unavailable):
    rejected = {r[0] for r in con.execute('select videoId from disliked union select videoId from unplayable')}
    for track in committed:
        vid = track['videoId']
        if vid == current or vid in rejected or (vid in unavailable and not track.get('from_library')):
            continue
        if not music.disliked(con, track):
            yield track


# The options the worker offered last, kept for a page's first ask (#396). In single-track mode nothing is committed,
# so the quick view below has nothing to serve, and the first /api/next of a page ran a full selection: on a worker
# that had just started that took 13-99 s of silence. The page's next ask runs a fresh selection as before.
def _options_file():
    return Path(music.DB).with_name('last-options.json')   # beside its database: cache/ in the player


def _remember_options(answer):
    offered = [t for t in answer.get('tracks', []) + answer.get('exploration', []) + answer.get('spare', [])
               if t.get('audio_url')]
    try:
        path = _options_file()
        if not offered:   # an answer without audio leaves nothing to start from: the next first ask selects
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        draft = path.with_name(path.name + '.tmp')
        draft.write_text(json.dumps({'at': time.time(), 'answer': answer}), encoding='utf-8')
        os.replace(draft, path)
    except (OSError, TypeError, ValueError):
        pass   # only the next page's first track waits for a selection, as before


# When what is left of the remembered answer runs low, kept tracks fill it up without a selection (#580): a third open
# of the window in a row had used up the options and the spares, and its first skip waited 21-26 s for a selection on
# a busy worker. The real selection, with its order and share rules (#490, #553), still runs on the page's next ask.
REMEMBERED_MIN = 4    # fewer playable tracks left than this: kept tracks are added
REMEMBERED_FILL = 6   # up to this many in all


def _kept_fill(con, exclude, count, cloud_primary):
    """Up to `count` kept tracks (_favourite_rows) as playable answer entries, read on the caller's read-only
    connection without music._lock: a held file, or a Drive recording already in memory or on disk. Not started since,
    not rejected, audio present, as the remembered options are checked."""
    if count <= 0:
        return []
    rows = [r for r in _favourite_rows(con, exclude, limit=FAVOURITE_POOL * 2) if r[0] not in _recent_ids()]
    if not rows:
        return []
    try:   # known songs go last, as a kept song takes no kept slot in a selection (#447)
        scores = vocal.known(con, [vid for vid, _, _ in rows])
        rows.sort(key=lambda r: vocal.sung(scores.get(r[0])))
    except (sqlite3.Error, TypeError, ValueError):
        pass
    keyed = json.dumps([vid for vid, _, _ in rows])
    files = {vid: (p, url) for vid, p, url in con.execute(
        "select videoId,path,source_url from local_audio where state='ready' and videoId in (select value from json_each(?))",
        (keyed,))}
    cloud = drive_audio.recordings(con, [vid for vid, _, _ in rows])
    out = []
    for vid, title, artists in rows:
        track = dict(videoId=vid, title=title, artists=artists, source='', platform=catalog.player_identity(vid)[0],
                     favourite=True, why_pick='заходил раньше')
        if music.disliked(con, track):
            continue
        if vid in cloud:
            if vid not in files or not drive_audio.available(cloud[vid]):
                continue
            track.update(audio_url='/api/audio?v=' + quote(vid, safe=''), audio_storage='google_drive',
                         duration_s=cloud[vid]['duration'])
        else:
            path = None if cloud_primary or vid not in files else local_audio.complete_path(files[vid][0])
            if path is None:
                continue
            track = local_audio.with_audio(track, path, files[vid][1])
        out.append(track)
    out = _not_started(out)
    return out[:count]


def _remembered_options():
    """The options offered last, and their spares, without what was served or played since, what started meanwhile
    and what has no audio any more; None when nothing is left."""
    try:
        saved = json.loads(_options_file().read_text(encoding='utf-8'))
        answer = saved['answer']
        planned, options = list(answer['tracks']), list(answer['exploration'])
        spares = answer.get('spare')
        spares = list(spares) if isinstance(spares, list) else []   # a damaged list costs the spares only
    except (OSError, ValueError, KeyError, TypeError):
        return None
    uri = Path(music.DB).resolve().as_uri() + '?mode=ro'
    try:
        # Only the rows of the tracks offered (#428): right after a start every row fetched waited for busy threads,
        # and reading every Drive recording took 11 s.
        ids = [t['videoId'] for t in planned + options + spares
               if isinstance(t, dict) and isinstance(t.get('videoId'), str)]
        keyed = json.dumps(ids)
        with closing(sqlite3.connect(uri, uri=True, timeout=.1)) as con:
            con.execute('begin')
            unavailable = _blocked(con, ids)
            rejected = {r[0] for r in con.execute(
                'select videoId from disliked where videoId in (select value from json_each(?)) union '
                'select videoId from unplayable where videoId in (select value from json_each(?))', (keyed, keyed))}
            committed = {t['queue_id'] for t in play_queue.read_snapshot(con)}
            files = {vid: p for vid, p in con.execute(
                "select videoId,path from local_audio where state='ready' and videoId in (select value from json_each(?))",
                (keyed,))}
            cloud = drive_audio.recordings(con, ids)
            cloud_primary = drive_audio.primary(con)

            def playable(t):
                vid = t.get('videoId')
                if not isinstance(vid, str) or vid in unavailable or vid in rejected or not t.get('audio_url'):
                    return False
                if not isinstance(t.get('queue_id', 0), int) or music.disliked(con, t):   # Alt+X'ed since
                    return False
                if vid in cloud:
                    return drive_audio.available(cloud[vid])
                return not cloud_primary and vid in files and local_audio.complete_path(files[vid]) is not None

            planned, options, spares = (_not_started([t for t in part if isinstance(t, dict) and playable(t)])
                                        for part in (planned, options, spares))
            left = {t['videoId'] for t in planned + options + spares}
            try:   # a failing fill costs the fill only, not what is left of the remembered answer
                kept = (_kept_fill(con, left | unavailable | rejected, REMEMBERED_FILL - len(left), cloud_primary)
                        if len(left) < REMEMBERED_MIN else [])
            except (sqlite3.Error, TypeError, AttributeError, KeyError, ValueError):
                kept = []
    except (sqlite3.Error, TypeError, AttributeError, KeyError, ValueError):
        return None   # a damaged file: the selection runs, and its answer replaces the file
    # A committed track names its queue entry: one that has left the queue would drop the start, so it is offered
    # as an option. Options get fresh ids, as a selection gives them. Nothing of a skip burst carries over: no start
    # part way in, the usual reserve.
    options = [t for t in planned if t.get('queue_id') not in committed] + options
    planned = [t for t in planned if t.get('queue_id') in committed]
    fresh = lambda t, **more: dict(t, start_fraction=0, **more)
    planned = [fresh(t) for t in planned]
    options = [fresh(t, queue_id=-(secrets.randbits(52) or 1)) for t in options]
    # The spares come along, checked as the options are (#578): a window opened twice in a row had used up the options
    # left, and its first skip then waited 24 s for a selection on a busy worker.
    taken = {t['videoId'] for t in planned + options}
    spares = [fresh(t, queue_id=-(secrets.randbits(52) or 1), spare=True) for t in spares if t['videoId'] not in taken]
    taken |= {t['videoId'] for t in spares}
    spares += [fresh(t, queue_id=-(secrets.randbits(52) or 1), spare=True) for t in kept if t['videoId'] not in taken]
    if not planned and not options:
        if not spares:
            return None
        options, spares = spares[:1], spares[1:]   # one spare becomes the track to start with
        options[0].pop('spare', None)
    return {**answer, 'tracks': planned, 'exploration': options, 'spare': spares, 'single_next': True, 'skip_burst': 0,
            'discovery_reserve': play_queue.DISCOVERY_RESERVE}


def _ready_queue_view(current, settled):
    """Serve verified commitments from one WAL snapshot while recommendation work runs."""
    uri = Path(music.DB).resolve().as_uri() + '?mode=ro'
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=.1)) as con:
            con.execute('begin')
            committed = play_queue.read_snapshot(con)
            if not committed or not con.execute('select 1 from queue_policy where id=1').fetchone():
                return None
            now = time.time()
            plan = play_queue.read_policy(con, now)
            if settled and plan['skip_burst']:
                plan.update(skip_burst=0, discovery_reserve=play_queue.DISCOVERY_RESERVE, rapid_skipping=False)
            unavailable = _blocked(con) | {current}
            files = {vid: (p, url) for vid, p, url in con.execute(
                "select videoId,path,source_url from local_audio where state='ready'")}
            cloud = drive_audio.recordings(con)
            cloud_primary = drive_audio.primary(con)

            def ready(vid):
                if vid in cloud:
                    return drive_audio.available(cloud[vid])
                return not cloud_primary and local_audio.complete_path(files[vid][0]) is not None

            tracks = []
            for track in _eligible_committed(con, committed, current, unavailable):
                vid = track['videoId']
                # Left out before counting, so a start the snapshot does not show yet does not shorten the list.
                if vid not in files or not _not_started([track]) or not ready(vid):
                    continue
                raw_path, url = files[vid]
                if vid in cloud:
                    audio = dict(track, audio_url='/api/audio?v=' + quote(vid, safe=''),
                                 audio_storage='google_drive', duration_s=cloud[vid]['duration'])
                else:
                    path = local_audio.complete_path(raw_path)
                    if not path:
                        continue
                    audio = local_audio.with_audio(track, path, url)
                audio.update(start_fraction=_start_fraction(audio, plan['rapid_skipping']),
                             sources=source_graph.sources_for(con, vid) or track.get('sources', []))
                if vid.startswith('tt:'):
                    audio['excerpt'] = True
                tracks.append(audio)
                if len(tracks) >= plan['discovery_reserve'] + 1:
                    break
            tracks = _not_started(tracks)   # a start can also land while this loop runs
            if not tracks:
                return None
            artwork = catalog.artwork_urls(con, (t['videoId'] for t in tracks))
            for track in tracks:
                if images := artwork.get(track['videoId']):
                    track['artwork_urls'] = images
            size = con.execute('select count(*) from pool').fetchone()[0]
            # Trust coverage saturates at eight files. Avoid indexing the whole disk at startup.
            playable = (vid for vid in files if vid not in unavailable and ready(vid))
            prepared = sum(1 for _ in islice(playable, 8))
            profile = play_queue.trust_profile(con, now, 1, prepared, size)
            return {**profile, 'tracks': tracks[:1], 'exploration': tracks[1:], 'single_next': True,
                    'skip_burst': plan['skip_burst'], 'discovery_reserve': plan['discovery_reserve']}
    except sqlite3.OperationalError:
        # A new/older database is initialized or migrated by the normal selection path.
        return None


def next_tracks(n=None, current='', view=False, explore=False, settled=False, recent=(), held=()):
    """Fill the queue to the current trust depth without discarding admitted tracks. Also notes for this thread what
    the call waited for and how long its steps took (next_timing). recent: the ids the page played last, left out of
    what this call offers or admits even before their starts are recorded (#392). held: the spares the page holds
    beyond its options, left out too, so that an answer a skim waits for brings tracks the page does not have yet
    (#478); they are no plays, so the session's sound ignores them."""
    steps = _timing.steps = _timing.running = {}
    began = time.monotonic()
    _recent.ids = frozenset(list(recent)[:RECENT_MAX]) | frozenset(held)
    _recent.order = tuple(list(recent)[:RECENT_MAX])   # the page's order: oldest first, the latest play last
    try:
        answer = _next_tracks(n, current, view, explore, settled)
        steps['options'] = (len(answer.get('tracks', ())) + len(answer.get('exploration', ()))
                            if isinstance(answer, dict) else len(answer))
        return answer
    finally:
        if (waited := getattr(music.lock_waits, 'seconds', None)) is not None:
            steps['music lock'] = waited
        music.lock_waits.seconds = _timing.running = None
        _recent.ids, _recent.order = frozenset(), ()
        steps.update(total=time.monotonic() - began, drive=drive_audio.auth_state())


def _next_tracks(n, current, view, explore, settled):
    if view and explore and n != 0 and (not current or _selection_lock.locked()):
        with _open_view():
            ready = _timed('view', _ready_queue_view, current, settled)
            if not ready and not current:
                ready = _timed('remembered', _remembered_options)
        if ready:
            return ready
    music.lock_waits.seconds = 0.0   # from here each wait of this thread for music._lock counts (music._Lock)
    con = music.db()
    try:
        _tables(con)
        waiting = time.monotonic()
        with _selection_lock:
            _spent('selection lock', time.monotonic() - waiting)
            with music._lock:
                unavailable = _blocked(con)
                _forget_started()
            playable = local_audio.availability(con)   # read once, for the numbers and for the options below
            files = local_audio.status(con, unavailable | {current}, playable)
            with music._lock:
                now = time.time()
                plan = _timed('policy', play_queue.policy, con, now)
                con.commit()   # a new database's first policy row; no write transaction stays open across the reads
                # The catalog size is a count: no row per track of the pool (#292)
                size = con.execute('select count(*) from pool').fetchone()[0]
                profile = play_queue.trust_profile(con, now, plan['queue_target'], files['available'], size)
                committed = play_queue.snapshot(con)
                parked = {t['videoId'] for t in committed}
                blocked = unavailable | {current} | parked | _recent_ids()
                trust = profile['selection_trust'] / 100
                target = 1 if explore else profile['selection_depth']
                priced = con.execute('select pricing_key from queue_policy where id=1').fetchone()[0]
                anchor = con.execute("""select title,artists from tracks where videoId=?
                        union all select title,artists from local_audio where videoId=? limit 1""",
                                     (current, current)).fetchone() if current and target == 1 else None
            if view and explore:
                if settled and plan['skip_burst']:
                    plan.update(skip_burst=0, discovery_reserve=play_queue.DISCOVERY_RESERVE, rapid_skipping=False)
                reserve = plan['discovery_reserve']
                options = _exploration_options(con, current, blocked, parked, plan, profile, playable)
                spares = [t for t in options if t.get('spare')]
                options = [t for t in options if not t.get('spare')]
                planned = []
                if trust > .5 or plan['skip_burst'] or not options:
                    eligible = _not_started(list(_eligible_committed(con, committed, current, unavailable)))
                    accepted = local_audio.ready_tracks(con, eligible)[:reserve]
                    with music._lock:
                        artwork = catalog.artwork_urls(con, (t['videoId'] for t in accepted))
                        accepted = [dict(t, sources=source_graph.sources_for(con, t['videoId']),
                                         artwork_urls=artwork.get(t['videoId'], []),
                                         start_fraction=_start_fraction(t, plan['rapid_skipping'])) for t in accepted]
                    if plan['skip_burst'] or trust <= .5:
                        options = (options + accepted)[:reserve]
                    else:
                        planned = accepted[:1]
                        options = (accepted[1:] + play_queue.alternating_stakes(options,
                                   low_first=plan['next_low'], primary_since_soundcloud=plan['primary_since_soundcloud']))[:reserve]
                # A track that started while this selection ran is not offered again.
                taken = {t['videoId'] for t in planned + options}
                answer = {**profile, 'tracks': _not_started(planned), 'exploration': _not_started(options),
                          'spare': _not_started([t for t in spares if t['videoId'] not in taken]),
                          'selection_depth': 1, 'single_next': True,
                          'skip_burst': plan['skip_burst'], 'discovery_reserve': reserve}
                _remember_options(answer)
                return answer
            with music._lock:
                extra = (dict(videoId=current, title=anchor[0], artists=anchor[1],
                              source=_pool_sources(con, [current]).get(current) or ''),
                         retention.reward('early', 3, 0)) if anchor else None
                key = (f"{profile['selection_trust']}:{plan['rapid_skipping']}:{current if extra else ''}:"
                       f"{play_queue.pricing_key(con)}:{jev_mood.revision(con)}")
            if not explore and committed and key != priced and (n != 0 or target > 1):
                repriced = retention.pick(con, committed, len(committed), lock=music._lock,
                                          top=len(committed), extra=extra, sampling=False, trust=trust,
                                          probe_moments=plan['rapid_skipping'], mode=selection_mode())
                with music._lock:
                    play_queue.reprice(con, repriced, key)
                    con.commit()
                    committed = play_queue.snapshot(con)
            reserve_target = max(target, play_queue.WARM_RESERVE, plan['discovery_reserve'],
                                 local_audio.READY_RESERVE if music.preparation_allowed() else 0)
            admit = (n != 0 or target > 1) and len(committed) < target
            prepare_primary = (n == 0 and files['draft_available'] >= reserve_target
                               and not (files['primary_draft_available'] or files['primary_pending']))
            if admit or (n == 0 and files['draft_available'] < reserve_target) or prepare_primary:
                candidates = []
                pool = music.pool_ready(con)
                with music._lock:
                    origins = _pool_sources(con, [t['videoId'] for t in pool])
                if plan['rapid_skipping']:
                    pool = sorted(pool, key=lambda t: not t['videoId'].startswith('tt:'))
                for t in pool:
                    v = t['videoId']
                    if v in blocked or music.title_rules_fail(t.get('title'), t.get('artists') or ''):
                        continue
                    if ':' not in v and not music.re.fullmatch(r'[A-Za-z0-9_-]{11}', v):
                        continue
                    candidates.append(dict(t, source=(origins.get(v) or '')[:120],
                        platform='spotify' if v.startswith('sp:') else 'soundcloud' if v.startswith('sc:') else 'tiktok' if v.startswith('tt:') else 'youtube'))
                if target == 1 and not plan['rapid_skipping']:
                    candidates = _discovery_order(candidates)
                candidates = candidates[:plan['candidate_budget']]
                ranked = retention.pick(con, candidates, len(candidates), lock=music._lock,
                                        extra=extra, exploration=max(plan['exploration'], 1 - trust),
                                        sampling=admit and target == 1, trust=trust, probe_moments=plan['rapid_skipping'],
                                        mode=selection_mode())
                ordered = play_queue.alternating_stakes(ranked, low_first=plan['next_low'])
                if prepare_primary:
                    ordered = [t for t in ordered if not t['videoId'].startswith('sc:')]
                ready = play_queue.alternating_stakes(local_audio.ready_tracks(con, ranked),
                    low_first=plan['next_low'], primary_since_soundcloud=plan['primary_since_soundcloud']) if admit else []
                local_audio.prepare(con, ordered, reserve_target=reserve_target + int(prepare_primary),
                                    preserve_ids=parked, prune=not prepare_primary)
                if admit and not ready and not committed:
                    library = local_audio.library_tracks(con, n=None, exclude={current})
                    ready = play_queue.alternating_stakes(library, primary_since_soundcloud=plan['primary_since_soundcloud'])
                ready = _not_started(ready)   # a track that started while this selection ran is not admitted
                for t in ready[:target]:
                    with music._lock:
                        t['sources'] = source_graph.sources_for(con, t['videoId'])
                        if t['videoId'].startswith('sc:'):
                            r = con.execute('select source_url from local_audio where videoId=?', (t['videoId'],)).fetchone()
                            if r and r[0]:
                                t['url'] = r[0]
                with music._lock:
                    # Checked again under the lock that a start holds: neither can fall between check and admission.
                    if play_queue.append(con, _not_started(ready), target):
                        play_queue.reprice(con, [], key)
                    con.commit()
            with music._lock:
                result = play_queue.snapshot(con)
            audio = {t['videoId']:t for t in local_audio.ready_tracks(con, result)}
            result = [dict(t, **{k:audio[t['videoId']][k] for k in ('audio_platform','source_url','duration_s')
                                 if k in audio.get(t['videoId'], {})}) for t in result]
            # Metadata can be refreshed without changing committed sequence or file identity.
            with music._lock:
                result = [dict(t, start_fraction=_start_fraction(t, plan['rapid_skipping']),
                               **({'excerpt': True} if t['videoId'].startswith('tt:') else {}),
                               **({'sources': origins} if (origins := source_graph.sources_for(con, t['videoId'])) else {}))
                          for t in _not_started(result)]
                result = result if n is None else result[:max(0, n)]
                if not view:
                    return result
                artwork = catalog.artwork_urls(con, (t['videoId'] for t in result))
                for track in result:
                    if images := artwork.get(track['videoId']):
                        track['artwork_urls'] = images
                return {'tracks': result, **profile}
    finally:
        con.close()



def on_event(e):
    # No step here takes _selection_lock: the page sends its events one after another and asks for no new queue
    # while one is unanswered, so an event must not wait for a selection in flight. Each step is one short
    # transaction, begun and committed under music._lock; the selection reads and writes the same rows under
    # music._lock too, so neither sees half of the other's step.
    if e.get("kind") == "stalled":
        # The page gave up waiting for this track's audio and played a buffered one first (issue #98). Nothing was
        # heard and the listener did nothing: no skip, no reward, no ban. The track stays queued and eligible (H1).
        music.log(f"player: stalled, its audio did not start  {e.get('artists')} — {e.get('title')}")
        return
    con = music.db()
    _tables(con)
    kind, vid = e.get("kind"), e.get("videoId") or ""
    with music._lock:
        if _already_unheard(con, e):
            con.close()
            return  # A late acknowledgement or retry cannot turn navigation into listening.
    if kind in ('early', 'alt_x', 'end'):
        updates.track_boundary()   # a pending worker update restarts here, between tracks
        with music._lock:
            additions = play_queue.note_transition(con, e)
            con.commit()
        if additions is not None:
            music.log(f'player: requested {additions} queue additions ({kind})')
            if kind in ('early', 'alt_x'):
                jev_mood.WAKE.set()
    if kind in ('early', 'alt_x'):
        import sources
        sources.WAKE.set()
    if kind in ('early', 'alt_x') and e.get('manual_switch') and e.get('played') == [] and e.get('dwell') == 0:
        with closing(con), music._lock, con:
            if _already_unheard(con, e):
                return
            placed = con.execute('select reward from bet_forecast where queue_id=? and videoId=?',
                                 (e.get('queue_id'), vid)).fetchone()
            consumed = play_queue.consume(con, dict(e, kind='unheard'))
            if not consumed and (placed is None or placed[0] is not None):
                return
            # Keep navigation evidence and skip pressure, but no invented preference or forecast outcome.
            con.execute("insert into plays(videoId,title,artists,length_s,heard_s,outcome,at,dwell_s,reward,queue_id,bet_score) "
                        "values(?,?,?,?,0,'unheard',datetime('now'),0,null,?,?)",
                        (vid, e.get('title'), e.get('artists'), float(e.get('dur') or 0),
                         e.get('queue_id'), bet_forecast.placed(con, e)))
        return
    if kind == 'start' or kind.startswith('unplayable'):
        probe = type(e.get('queue_id')) is int and e['queue_id'] < 0
        ready = bool(local_audio.ready_tracks(con, [{'videoId':vid}])) if probe and kind == 'start' else False
        # Queue consumption and exclusion from future selection are one transition.
        with music._lock:
            consumed = play_queue.consume(con, e, probe_ready=ready)
            if kind == 'start' and not consumed:
                con.close()
                return  # duplicate/stale acknowledgement cannot consume another occurrence
            if kind == 'start':
                bet_forecast.start(con, e, retention.arms)
                _note_started(vid)   # for a selection that read the exclusions before this commit
            table = 'served' if kind == 'start' else 'unplayable'
            con.execute(f"insert or replace into {table} values(?,datetime('now'))", (vid,))
            con.commit()
    local_audio.finish(con, e)
    if kind.startswith("unplayable"):  # "unplayable:<YT error code>" (101/150 = embedding off, 100 = removed)
        music.log(f"player: {kind}  {e.get('artists')} — {e.get('title')}")
        con.close()
        return
    if kind == "start":
        # Every platform should know genuine listening (The owner 25.10). Submit after
        # a completed interval reports actual dwell, not a brief start/seek.
        con.close()
        return
    pos, dur = float(e.get("pos") or 0), float(e.get("dur") or 0)
    dwell = float(e["dwell"]) if e.get("dwell") is not None else pos  # seconds really listened (no seek jumps)
    reaction = e.get('reaction_ms')
    if not ((e.get('manual_switch') or kind == 'alt_x') and type(reaction) is int and reaction >= 0):
        reaction = None
    outcome = "done" if kind == "end" or (dur and dwell >= 0.8 * dur) else kind
    retention_kind = 'end' if outcome == 'done' else outcome
    halfskip = bool(e.get('halfskip'))
    with closing(con), music._lock, con:
        # A like is a preference. A page close or an undone preview is not a decided skip.
        confirmed = kind == 'end' or (kind in ('early', 'alt_x') and e.get('manual_switch') and e.get('dwell') is not None)
        # M54: a skip before the listener could hear anything is a suspected misskip, not a confident rejection.
        suspect, why = misskip.for_event(con, e, intro.onset) if outcome != 'done' else (0.0, '')
        if confirmed and not bet_forecast.settle(con, e, misskip.soften(retention.reward(retention_kind, dwell, dur, halfskip), suspect)):
            return
        src = (con.execute("select source from pool where videoId=?", (vid,)).fetchone() or [""])[0]
        r = retention.record(con, nullcontext(), dict(e, source=src), retention_kind, dwell, dur, halfskip, commit=False)
        r = misskip.soften(r, suspect)
        intro.observe(con, e)
        con.execute("insert into plays(videoId,title,artists,length_s,heard_s,outcome,at,dwell_s,reward,queue_id,bet_score,reaction_ms,misskip,played_json) "
                    "values(?,?,?,?,?,?,datetime('now'),?,?,?,?,?,?,?)",
                    (vid, e.get("title"), e.get("artists"), dur, pos, outcome, dwell, r, e.get("queue_id"), bet_forecast.placed(con, e), reaction,
                     suspect or None, played_segments(e.get("played"))))
    if suspect >= misskip.SUSPECT:
        music.log(f"player: suspected misskip {suspect:.2f} ({why})  {e.get('artists')} — {e.get('title')}")
    music.log(f"player: {outcome} heard {round(dwell)} of {round(dur)} s, reward {r:+.2f}  {e.get('artists')} — {e.get('title')}")
    if kind in ('end', 'early', 'alt_x') and dwell >= 1:
        feedback.submit(vid, e.get('queue_id'))


def track_info(vid):
    """Why this track: both rule modules with evidence, where it was found, listening history of its artist."""
    con = music.db()
    with music._lock:
        r = con.execute("select modern_score, modern_evidence, vocal_score, vocal_evidence, verdict, reason, earliest, "
                        "vtype, lyrics_chars, artists from tracks where videoId=?", (vid,)).fetchone()
        p = con.execute("select source, src_pl, added_at from pool where videoId=?", (vid,)).fetchone()
        pl = con.execute("select title, query, yield from pl where id=?", (p[1],)).fetchone() if p and p[1] else None
    out = {}
    with music._lock:
        out['sources'] = source_graph.sources_for(con, vid)
        out['platform_feedback'] = feedback.for_track(con, vid)
    if r:
        keys = ["modern_score", "modern_evidence", "vocal_score", "vocal_evidence", "verdict", "reason", "earliest",
                "vtype", "lyrics_chars", "artists"]
        out.update(dict(zip(keys, r)))
    if p:
        out.update(source=p[0], added_at=p[2])
    if pl:
        out.update(src_playlist=pl[0], query=pl[1], playlist_yield=pl[2])
    try:
        out["affinity"] = music.affinity(con).get(vid, 0)
    except Exception:
        pass
    return out


_stats_refresh = threading.Lock()   # held while the one collection runs
_stats_snapshot = None              # (database, fresh until, numbers) of the last finished collection
_STATS_TTL = 5.0  # Diagnostics poll every five seconds.
_first_pick = threading.Event()     # set once /api/next has answered: the worker's first pick is over
_worker_started = time.monotonic()
_FIRST_PICK_WAIT = 90.0             # after this, collect even if no /api/next has answered
_LOG_TAIL_BYTES = 64 * 1024         # the end of worker.log a collection reads for the log's last lines


def first_pick_answered():
    """server.py, after an answer to /api/next (with tracks or without): stats() may collect from now on."""
    _first_pick.set()


def _first_pick_running():
    return not _first_pick.is_set() and time.monotonic() - _worker_started < _FIRST_PICK_WAIT


def stats(fresh=False):
    """The last collected numbers, at once: a request never waits for a collection.

    A missing or expired snapshot starts one collection in the background; so does fresh=True (the page asks so when
    its track changed, and the numbers before the change are no longer the ones it wants). Only one collection runs at
    a time. Until it ends every call gets what was collected before: None when nothing was yet, which the page shows as
    still loading.

    While the worker picks its first track (no answer to /api/next yet, at most 90 s after it started) nothing is
    collected: a start is the slow part, and the page asks for the numbers from its first second (issue #135)."""
    cached = _stats_snapshot
    known = cached is not None and cached[0] == music.DB
    if (not (known and time.monotonic() < cached[1] and not fresh) and not _first_pick_running()
            and _stats_refresh.acquire(blocking=False)):
        try:
            threading.Thread(target=_refresh_stats, args=(music.DB,), name="stats", daemon=True).start()
        except RuntimeError:  # no thread to spare: the next call tries again
            _stats_refresh.release()
    return cached[2] if known else None


def _refresh_stats(database):
    """One collection; stats() took _stats_refresh for it. A failure keeps the last snapshot: the next call retries."""
    global _stats_snapshot
    try:
        snapshot = _collect_stats()
        _stats_snapshot = database, time.monotonic() + _STATS_TTL, snapshot
    except Exception as error:
        music.log("player: stats collection failed", type(error).__name__)
    finally:
        _stats_refresh.release()


def _log_tail(path, count=25):
    """The last count lines of a log, read from its last _LOG_TAIL_BYTES only; [] when there is no log.

    A collection runs every few seconds while a panel is open, and worker.log grows up to worklog.MAX_BYTES: a whole
    read would cost more time and memory as the log grows (issue #185). A window that starts inside the log starts
    inside a line, so that first, cut line is left out; a byte that is not UTF-8 shows as a replacement character.
    Just after the log moved to worker.log.1 (#252) it holds fewer lines than count: the rest come from the end of .1."""
    lines, whole = _log_window(path)
    if whole and len(lines) < count:
        lines = _log_window(os.fspath(path) + ".1")[0] + lines
    return lines[-count:]


def _log_window(path):
    """(lines, whole) of a log's last _LOG_TAIL_BYTES, whole when that window is the whole file; ([], True) when there
    is no such file."""
    try:
        with open(path, "rb") as log_file:
            start = max(0, log_file.seek(0, os.SEEK_END) - _LOG_TAIL_BYTES)
            log_file.seek(start)
            lines = log_file.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return [], True
    return (lines[1:] if start else lines), not start


def _collect_stats():
    """One scan of the library for the diagnostics and the algorithm panel; slow on a big library.

    Its own reads go through a read-only connection without music._lock: they see committed rows only, and a scan of
    the whole source graph must not keep the queue's writers waiting. The lock stays where this code writes."""
    con = music.db()
    try:
        _tables(con)  # also creates every table the read-only connection is asked for
        with closing(sqlite3.connect(Path(music.DB).resolve().as_uri() + '?mode=ro', uri=True)) as reader:
            plays = dict(reader.execute("select outcome, count(*) from plays where at > datetime('now','-1 day') "
                                        "group by outcome").fetchall()) if reader.execute(
                "select 1 from sqlite_master where name='plays'").fetchone() else {}
            counts = {"pool": reader.execute("select count(*) from pool").fetchone()[0],
                      "liked": reader.execute("select count(*) from liked").fetchone()[0],
                      "disliked": reader.execute("select count(*) from disliked").fetchone()[0]}
            tail = _log_tail(music.os.path.join(music.HERE, "cache", "worker.log"))
            qualified = music.pool_ready(con)
            blocked = _blocked(reader)
            ready = local_audio.ready_tracks(con, [t for t in qualified if t['videoId'] not in blocked])
            source_rows = [r for r in source_graph.report(reader, [t['videoId'] for t in ready]) if r['kind'] != 'historical']
            files = local_audio.status(con, blocked)
            with music._lock:
                plan = play_queue.policy(con)  # writes the policy's first row when it is missing
                con.commit()
            discovery = play_queue.discovery_workload(reader)
            jev = jev_mood.stats(reader)
            profile = play_queue.trust_profile(reader, time.time(), plan['queue_target'], files['available'], counts['pool'])
            queued = len(play_queue.read_snapshot(reader))
            history = [dict(zip(('queue_id','videoId','title','bet_score','reward'), row)) for row in
                       reader.execute('select queue_id,videoId,title,bet_score,reward from plays '
                                      'where bet_score is not null and reward is not null order by id desc limit 15')]
            history.reverse()
            # #538: the latest plays as the listener made them, unheard skips included, with how long each was held
            # (reaction_ms: audible milliseconds up to the skip key), for the algorithm panel. Keyed by id: no scan.
            listening = [dict(zip(('queue_id', 'videoId', 'title', 'artists', 'outcome', 'dwell_s', 'length_s',
                                   'reaction_ms', 'reward', 'at'), row)) for row in
                         reader.execute('select queue_id,videoId,title,artists,outcome,dwell_s,length_s,reaction_ms,reward,at '
                                        "from plays where coalesce(outcome, '') <> 'like' order by id desc limit 15")]
            # A like writes a row of its own beside the play it was given in: not a play of its own.
            finish = retention.finish_rate(reader)   # #566: the player's main measure, first on the panel
        return {"bet_history": history, "listening": listening, "finish_rate": finish,
                "sound": {"measured": retention.sound_measured(con)}, "queued": queued, **plan, **profile, "discovery_workload": discovery, "jev": jev,
                "counts": counts, "candidates": len(qualified), "ready": len(ready), "plays_24h": plays,
                "sources": source_rows, "worker_log": tail, **files,
                "reserve_target": max(profile['selection_depth'], play_queue.WARM_RESERVE, plan['discovery_reserve']),
                "health": retention.health(con, music._lock)}
    finally:
        con.close()


def on_rate(e):
    vid, rating = e.get("videoId"), e.get("rating")
    if rating not in ("LIKE", "DISLIKE"):
        # A missing or unknown rating is not a dislike: it changes nothing here or on the platforms.
        music.log(f"player: rating {repr(rating)[:40]} ignored, not LIKE or DISLIKE {e.get('artists')} — {e.get('title')}")
        return
    con = music.db()
    table = "liked" if rating == "LIKE" else "disliked"
    if rating == 'DISLIKE':
        with music._lock:
            suspect, why = misskip.for_event(con, dict(e, kind='alt_x'), intro.onset) if (
                e.get('dwell') is not None or e.get('pos') is not None or e.get('played')) else (0.0, '')
            con.commit()
        if suspect >= misskip.SUSPECT:
            # M54: neither a permanent local dislike nor a YouTube Music DISLIKE; the track may come back.
            music.log(f"player: DISLIKE ignored as suspected misskip {suspect:.2f} ({why}) {e.get('artists')} — {e.get('title')}")
            con.close()
            return
    with music._lock:
        if table == "liked":
            con.execute("create table if not exists liked(videoId text primary key, title text, artists text, at text)")
        con.execute(f"insert or ignore into {table} values(?,?,?,datetime('now'))", (vid, e.get("title"), e.get("artists")))
        con.commit()
    with music._lock:
        local_audio.table(con)
        targets = feedback.targets(con, vid)
    # Each exact known copy receives the explicit preference: YT rating,
    # Spotify save/unsave, SoundCloud like/unlike. Listening alone is not a like.
    if rating == 'DISLIKE' and 'youtube' in targets:
        heard = e.get('dwell') if e.get('dwell') is not None else e.get('pos')
        if retention.late_dislike(heard, e.get('dur')):
            targets.pop('youtube')
            music.log(f"player: late DISLIKE kept local, not sent to YouTube Music "
                      f"({retention.heard_fraction(heard, e.get('dur')):.0%} heard) {e.get('artists')} — {e.get('title')}")
    for platform, remote in targets.items():
        try:
            if platform == 'spotify':
                import spotify
                spotify.call('PUT' if rating == 'LIKE' else 'DELETE', 'me/library', params={'uris':'spotify:track:'+remote})
            elif platform == 'soundcloud':
                import sc
                (sc.like if rating == 'LIKE' else sc.unlike)(remote)
            elif platform == 'youtube':
                music.retry(music.api().rate_song, remote, rating)
        except Exception as ex:
            music.log('player: rate failed', vid, platform, type(ex).__name__, getattr(ex, 'code', ''))
    con.close()
    music.log(f"player: {rating} {e.get('artists')} — {e.get('title')}")
