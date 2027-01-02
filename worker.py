# -*- coding: utf-8 -*-
"""The background worker: one long-running, hidden, single-instance process.

It owns the Windows volume (volume/owner.py), serves the player (server.py on 127.0.0.1:8791), keeps the keys running,
and starts every background job as a thread: audio reserve, catalogue, Jev labels, source feeds, the recommendation
archive, opening analysis. Then it loops forever over small upkeep steps (taste fingerprints, re-assessing older pool
tracks with rules/, release types, style fingerprints), each pass yielding while a player page is open
(music.preparation_allowed).

Started as `music.py worker` (Task Scheduler, the exe, updates.py) or `music.py ensure-worker`; `music.py player`
starts it in the background when it is not running.
"""
import json
import os
import sqlite3
from contextlib import closing
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import player_paths
import desktop
import music

LOCK = player_paths.WORKER_LOCK
PASS_PAUSE_S = 10   # between two upkeep passes
KEYS_CHECK_S = 30   # between two checks that the keys run; on Windows each check lists every process


# The interpreter hands the GIL to a waiting thread after this long (Python's default is 5 ms). The HTTP thread waits
# for it after every system call, so with a dozen busy threads a key press waited 1-3 s for its answer; at 1 ms the
# answer came in about a fifth of that on Linux, for about a fifth less background throughput (#429). On Windows a
# wait ends on the 15.6 ms system tick unless the process asks for a fine timer, so it asks. The full fix, the
# background work in its own process, is #370.
SWITCH_INTERVAL_S = 0.001


def share_the_interpreter():
    if not desktop.fine_timer():
        music.log("worker: the system refused a 1 ms timer; waits end on its own tick")
    sys.setswitchinterval(SWITCH_INTERVAL_S)


def _prepare_process():
    """Folders, model caches inside the project, few CPU threads for numeric libraries, and somewhere for a hidden
    (pythonw) process to print to, so libraries that print do not crash it and a crash leaves a trace."""
    os.makedirs(os.path.join(music.HERE, "cache"), exist_ok=True)
    os.makedirs(os.path.join(music.HERE, "dev"), exist_ok=True)
    for key, folder in (("HF_HOME", "huggingface"), ("TORCH_HOME", "torch"), ("MPLCONFIGDIR", "matplotlib")):
        os.environ[key] = os.path.join(music.HERE, "cache", folder)
    for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(key, "2")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    share_the_interpreter()
    if sys.stdout is None or sys.stderr is None:
        err = open(os.path.join(music.HERE, "cache", "worker.err"), "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or err
        sys.stderr = sys.stderr or err
        import faulthandler
        faulthandler.enable(err)
        err.write(time.strftime("\n%Y-%m-%d %H:%M:%S worker start\n"))


def _prepare_database():
    import intro
    import jev_mood
    import source_graph
    import sources
    con = music.db()
    music.pool_table(con)
    music.plays_table(con)
    with music._lock:
        source_graph.backfill(con)
        sources.tiktok.release_visible_browser_hold(con)
        jev_mood.ensure(con)
        intro.ensure(con)
        con.commit()
    con.close()


def _thread(target, name=None, args=()):
    threading.Thread(target=target, args=args, name=name, daemon=True).start()


def _start_volume_owner():
    """The one owner of the Windows volume (volume/owner.py, ADR-0009), before the server, so the volume routes find
    it from the first request. Off Windows it runs without a system volume, and so does a soak copy (#617), which must
    never move the listener's Windows volume. If it cannot start, the player plays on and the old volume routes answer
    as they did before it."""
    try:
        from volume import owner
        if player_paths.SOAK:
            owner.start(music.HERE, endpoint_factory=None)
        else:
            owner.start(music.HERE)
    except Exception as e:
        music.log(f"worker: volume owner failed to start: {str(e)[:200]}")


def _start_background_jobs(started):
    """The volume owner and the server first (24.11: serve cached files and commands before the model warms up), then
    the jobs.

    `started` is the process start on time.monotonic(): "worker up" in the first-sound log line counts from it, so
    the figure includes the database preparation before the server (#89)."""
    import catalog_sync
    import codex_planner
    import ffmpeg_tool
    import jev_mood
    import local_audio
    import recommendation_archive
    import retention
    import server
    import sources
    _start_volume_owner()
    server.WORKER_STARTED = started
    _thread(server.serve, args=(server.open_server(),))
    _thread(retention.warm_source_history, 'music-source-history', (music.DB,))   # the first /api/next reads it (#83)
    _thread(ffmpeg_tool.maintain, 'music-ffmpeg')   # the exe carries no ffmpeg: find the system one or install one
    if player_paths.SOAK:
        # A soak copy (#617) serves and plays what its copied folder holds. The jobs below reach the listener's
        # accounts and Drive, fetch candidates or fill the archive, and would also share the PC with the live player.
        music.log(f"worker: soak copy on port {player_paths.PORT}: no collection, archive, updates, keys or Windows volume")
        return
    _thread(codex_planner.monitor_quota, 'music-codex-quota')
    _thread(local_audio.maintain, 'music-audio-reserve')
    _thread(catalog_sync.maintain, 'music-catalog')
    _thread(jev_mood.maintain, 'music-jev-mood')
    _thread(sources.maintain, name='music-source-feeds')
    _thread(recommendation_archive.maintain, 'music-recommendation-archive')
    _thread(maintain_vocal_labels, 'music-vocal-labels')   # issue #447: runs while the page is open too


def _warm_up_style_model(check_keys):
    """The style model (torch + sentence_transformers) loads in the main thread, before any other heavy work: loading
    it in a side thread while the main one was busy crashed the whole process (access violation, 25.10). While a
    player page keeps it waiting, the keys stay watched."""
    import diversity
    while not music.preparation_allowed():
        check_keys()
        time.sleep(1)
    try:
        music.log("worker: loading local style model")
        diversity._encode(["warm up"])
        music.log("worker: style model ready")
    except Exception as e:
        music.log(f"worker: style model failed to load: {str(e)[:150]}")


def _keys_watch():
    """A check that the keys run (desktop.ensure_hotkeys) for loops that tick about once a second: it looks at most
    every KEYS_CHECK_S, and at once when an update changed the keys' code, so the old copy is replaced without delay."""
    checked_at = code_at = None

    def check_keys():
        nonlocal checked_at, code_at
        code, now = desktop.keys_code_time(), time.monotonic()
        if code == code_at and now - checked_at < KEYS_CHECK_S:
            return
        checked_at, code_at = now, code
        desktop.ensure_hotkeys(music.log)
    return check_keys


def _upkeep_pass():
    """One bounded pass of background upkeep; every step yields while a player page is open."""
    import diversity
    import play_queue
    con = None
    try:
        con = music.db()
        music.pool_table(con)
        tr = music.taste_refresh(con, budget=20)
        if tr.get("fingerprinted_now"):
            music.log(f"worker: taste {tr}")
        n_re = reassess_pool(con)
        if n_re:
            music.log(f"worker: re-assessed {n_re} pool tracks with rules/modernity + rules/vocal")
        n_vt = fill_vtypes(con)
        if n_vt:
            music.log(f"worker: release type known for {n_vt} more pool tracks")
        ready = music.pool_ready(con)
        try:  # style fingerprints for "after a skip play something fundamentally different" (diversity.py)
            src = dict(con.execute("select videoId, source from pool").fetchall())
            workload = play_queue.discovery_workload(con)
            candidates = [dict(t, source=(src.get(t["videoId"]) or "")[:120]) for t in ready]
            count = diversity.prepare_missing(con, candidates, workload['local_fingerprints'], music._lock)
            if count:
                music.log(f"worker: prepared {count} new style fingerprints; "
                          f"{workload['manual_switches_per_minute']} manual skips/min")
        except Exception as e:
            music.log(f"worker: diversity fingerprints failed {str(e)[:120]}")
        music.log(f"worker: pass done; metadata candidates {len(ready)}")
    except Exception as e:
        music.log(f"worker error: {str(e)[:200]}")
    finally:
        if con is not None:
            con.close()


def run():
    """Run the worker in this process, forever. Returns at once when another worker holds the lock."""
    started = time.monotonic()   # the process start, for "worker up" in the first-sound log line (#89)
    _prepare_process()
    lockf = desktop.single_instance(LOCK)  # held for the life of the process
    if lockf is None:
        music.log("worker already running")
        return
    import updates
    if not player_paths.SOAK:   # a soak copy keeps the code it was copied with (#617)
        updates.watch()   # updates install themselves, following state/update-settings.json (#486)
    preparing = time.monotonic()
    _prepare_database()   # the page gets no answer until it ends (#89), so its length goes to the log
    prepared_s = time.monotonic() - preparing
    _start_background_jobs(started)
    updates.serving()   # pages can reach the worker now: the update moments count from here (#368)
    music.log(f"worker: database prepared in {prepared_s:.1f} s before the server started")
    if player_paths.SOAK:   # no keys, no models, no upkeep: the robot drives the page (#617)
        while True:
            time.sleep(3600)
    check_keys = _keys_watch()
    check_keys()
    _warm_up_style_model(check_keys)
    import intro
    _thread(intro.maintain, 'music-intro-upgrade')
    while True:
        check_keys()
        if not music.preparation_allowed():
            time.sleep(1)
            continue
        _upkeep_pass()
        time.sleep(PASS_PAUSE_S)


VTYPE_RETRY_S = 24 * 3600   # an id whose release type YT could not give is asked again a day later
_vtype_waiting = {}         # videoId -> time.monotonic() after which fill_vtypes asks it again


def fill_vtypes(con, limit=150):
    """Pool tracks taken before 2026-10-24 have no release type: ask YT (anonymous watch playlist), one request per
    id and pass. Ids of other services (sp:, sc:, tt:) are not YT's to answer and are left out. An id whose request
    fails waits a day, so ids that keep failing neither cost every pass nor hold back the pool tracks after them."""
    now = time.monotonic()
    for vid in [v for v, after in _vtype_waiting.items() if after <= now]:
        del _vtype_waiting[vid]
    with music._lock:
        rows = con.execute("select p.videoId from pool p left join tracks t on t.videoId=p.videoId "
                           "where t.vtype is null and instr(p.videoId, ':') = 0").fetchall()
    todo = [r[0] for r in rows if r[0] not in _vtype_waiting][:limit]

    def one(vid):
        if not music.preparation_allowed():
            return vid, None   # yielded to an open page: not a failure, asked again next pass
        try:
            tr = (music.anon().get_watch_playlist(videoId=vid, limit=1).get("tracks") or [{}])[0]
            return vid, tr.get("videoType") or "?"
        except Exception:
            _vtype_waiting[vid] = now + VTYPE_RETRY_S
            return vid, None
    with ThreadPoolExecutor(6) as ex:
        res = [r for r in ex.map(one, todo) if r[1]]
    with music._lock:
        for vid, vt in res:
            con.execute("insert or ignore into tracks(videoId) values(?)", (vid,))
            con.execute("update tracks set vtype=? where videoId=?", (vt, vid))
        con.commit()
    return len(res)


_reassess_after = [0]   # pool rowid reassess_pool has passed; back to 0 after the last row (#254)


def reassess_pool(con, limit=60):
    """Pool tracks judged before rules/modernity + rules/vocal existed: run the two modules on them.
    Tracks music.verdict already settled without the modules (disliked, ugc, farm) are left out, and so are calm and
    cover tracks, which pool_ready leaves out whatever the modules say. The walk goes on in pool row order from where
    the last pass stopped, so rows verdict() leaves unsettled (its 'unknown' answers, TikTok sounds with no reference)
    do not hold back the tracks behind them pass after pass (#254); after the last row it starts again."""
    with music._lock:
        rows = con.execute("select p.rowid, p.videoId, p.title, p.artists, t.vtype, p.source from pool p join tracks t "
                           "on t.videoId=p.videoId where p.rowid > ? and t.modern_score is null "
                           "and coalesce(t.verdict,'') not in ('ugc','farm','disliked','calm','cover') "
                           "order by p.rowid limit ?", (_reassess_after[0], limit)).fetchall()
    count = 0
    for row in rows:
        if not music.preparation_allowed():
            return count   # yielded to an open page: the next pass goes on from the last row judged
        rowid, vid, title, arts, vt, src = row
        t = {"videoId": vid, "title": title, "videoType": vt,
             "artists": [{"name": a.strip()} for a in (arts or "").split(",") if a.strip()]}
        music.verdict(con, t, src or "")
        _reassess_after[0] = rowid
        count += 1
    if len(rows) < limit:
        _reassess_after[0] = 0   # reached the last row; the next pass starts again from the first
    return count


# Issue #447: the picks leave out tracks whose vocals are known (retention.pick_by_source), from stored evidence only.
# This job stores it: the lyrics length YouTube Music has for recently played tracks first, then for the recordings
# held locally, then the rest of the playable archive (#474), walked in local_audio row order a chunk at a time so no
# read covers the whole table. Unlike the metadata upkeep it runs while the page is open (the page
# is almost always open), gently: one lookup (two light requests) every VOCAL_LABEL_PACE_S. A track whose lookup
# fails waits a day and the next one goes on; several failures in a row pause the job.
VOCAL_LABEL_PACE_S = 6.0        # about ten YouTube Music lookups a minute, so the source feeds keep their share
VOCAL_LABEL_ROUND = 20
VOCAL_LABEL_IDLE_S = 300.0      # nothing left to label, or YouTube Music refused: look again this much later
VOCAL_LABEL_PLAYS = 500
VOCAL_LABEL_LOG_EVERY_S = 600.0
VOCAL_LABEL_FAILS = 3           # failures in a row that pause the round
VOCAL_RETRY_S = 24 * 3600
_vocal_waiting = {}             # videoId -> time.monotonic() after which a failed lookup is tried again
VOCAL_ARCHIVE_CHUNK = 200       # archive rows read per step
VOCAL_ARCHIVE_STEPS = 10        # steps per round at most, so one round reads at most 2,000 archive rows
_vocal_archive_after = [0]      # local_audio rowid the archive walk has passed; back to 0 after the last row


def vocal_label_ids(con, held, limit=VOCAL_LABEL_ROUND):
    """Tracks still without a stored lyrics length, recently played ones first, then the held ones (`held`: ids read
    beforehand, outside the lock), then the next ones of the playable archive, without those waiting after a failure.
    The caller holds music._lock."""
    from rules import vocal
    now = time.monotonic()
    played = json.loads(con.execute("select json_group_array(videoId) from (select videoId from plays "
                                    "order by id desc limit ?)", (VOCAL_LABEL_PLAYS,)).fetchone()[0] or "[]")
    for vid in [v for v, until in _vocal_waiting.items() if until <= now]:
        del _vocal_waiting[vid]
    ids = [v for v in played + list(held) if v not in _vocal_waiting]
    todo = vocal.unlabelled(con, ids, limit)
    for _ in range(VOCAL_ARCHIVE_STEPS):
        if len(todo) >= limit:
            break
        try:
            rows = json.loads(con.execute(
                "select json_group_array(json_array(rowid, videoId, state)) from (select rowid, videoId, state "
                "from local_audio where rowid > ? order by rowid limit ?)",   # one chunk read, however few are ready
                (_vocal_archive_after[0], VOCAL_ARCHIVE_CHUNK)).fetchone()[0] or "[]")
        except sqlite3.OperationalError:   # no archive table yet
            break
        if not rows:
            _vocal_archive_after[0] = 0   # walked it all; the next round starts again from the first row
            break
        fresh = (set(vocal.unlabelled(con, [vid for _, vid, state in rows if state == 'ready']))
                 - _vocal_waiting.keys() - set(todo))
        for rowid, vid, _ in rows:
            if len(todo) >= limit:
                break
            _vocal_archive_after[0] = rowid
            if vid in fresh:
                todo.append(vid)
    return todo


def label_vocals(con, *, sleep=time.sleep, lyrics=None, limit=VOCAL_LABEL_ROUND):
    """One round: (labelled, with lyrics, paused) for up to `limit` tracks."""
    import drive_audio
    from rules import vocal
    held = list(drive_audio.cached_recordings(con, drive_audio.local_copies()))   # the folder listing, unlocked
    with music._lock:
        todo = vocal_label_ids(con, held, limit)
    done = sung = fails = 0
    for vid in todo:
        try:
            sung += vocal.label(con, vid, lyrics=lyrics) >= 300
            done, fails = done + 1, 0
        except Exception as e:
            _vocal_waiting[vid] = time.monotonic() + VOCAL_RETRY_S
            fails += 1
            if fails >= VOCAL_LABEL_FAILS:
                music.log(f"worker: vocal labels paused: {type(e).__name__}")
                return done, sung, True
        sleep(VOCAL_LABEL_PACE_S)
    return done, sung, False


def maintain_vocal_labels():  # pragma: no cover - a daemon thread in the worker
    totals, logged = [0, 0], time.monotonic()
    while True:
        done, paused = 0, True
        try:
            with closing(music.db()) as con:
                done, sung, paused = label_vocals(con)
            totals[0] += done
            totals[1] += sung
        except Exception as e:
            music.log(f"worker: vocal labels failed: {type(e).__name__}")
        if totals[0] and time.monotonic() - logged >= VOCAL_LABEL_LOG_EVERY_S:
            music.log(f"worker: vocal labels: {totals[0]} tracks looked up, {totals[1]} with song lyrics")
            totals, logged = [0, 0], time.monotonic()
        time.sleep(VOCAL_LABEL_IDLE_S if paused or not done else 1.0)


def alive():
    """Does a worker hold the lock right now?"""
    return desktop.is_locked(LOCK)


def start():
    """Start the worker as a detached background process (`music.py worker`)."""
    desktop.spawn_detached([sys.executable, "-X", "utf8", "-B", os.path.join(music.HERE, "music.py"), "worker"],
                           cwd=music.HERE)


def ensure(*, foreground=False):
    """Start the worker only when no running worker owns its lock; True when one was started."""
    if alive():
        return False
    (run if foreground else start)()
    return True
