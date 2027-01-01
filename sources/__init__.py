# -*- coding: utf-8 -*-
"""Track sources, each kept separate (2026-10-24: recommendations, user playlists and the rest stay separate).

Every source job has `NAME` and `step(con) -> dict`: one bounded portion of work. Candidates found by a source go
through the same rules (music.verdict; TikTok sounds through tiktok.judge) and land in the pool tagged
"<source>: …" in pool.source. Per-source steps are counted in table `source_stats` (steps / found / passed), and
`choose` reads the listener's likes, plays and skips per platform and kind from source_graph, so the worker gives
more turns to sources that work for the listener.

Jobs that get turns (`ALL`, dev/SPEC.md 7.2); only jobs of active platforms run (platform_scope.py, SPEC 7.1):
  spotify_search           — Spotify search with Spotify's own year filter (platform_search.py)
  soundcloud_search        — SoundCloud search, 2–10 min tracks (platform_search.py)
  feeds.JOBS               — bounded provider feeds (feeds.py):
      soundcloud_related, soundcloud_playlists
      spotify_recommendations, spotify_saved, spotify_top_tracks, spotify_recently_played, spotify_playlists,
      spotify_public_playlists, spotify_artist_catalog
      youtube_home, youtube_radio
  tiktok_foryou            — TikTok For You library sounds (tiktok.py); TikTok is opt-in
  youtube_public           — M09: public YouTube Music charts, moods and releases with no sign-in (public_youtube.py)

The older YouTube Music modules (`YOUTUBE`: recommendations, user_playlists, seeds, library, new_releases,
search_tracks) are kept importable but get no turns (since 25.10; whether they stay is the owner's call, #171).

All YouTube Music search calls of every module go through ytsearch.py (one search module).
"""
from . import recommendations, user_playlists, seeds, library, new_releases, search_tracks
from . import spotify_search, soundcloud_search, tiktok, public_youtube
from .feeds import JOBS
import math
import threading
import time
import music
import platform_scope
import source_graph

# The older YouTube Music modules get no turns since 25.10 and stay importable. YouTube Music comes through the feeds
# youtube_home and youtube_radio (feeds.JOBS) and public_youtube, and it still checks year / vocals of Spotify and
# SoundCloud tracks through their twins there. platform_scope decides which platforms run (M66).
YOUTUBE = [recommendations, user_playlists, seeds, library, new_releases, search_tracks]
ALL = [spotify_search, soundcloud_search, *JOBS, tiktok, public_youtube]  # public_youtube: M09, no sign-in
WAKE = threading.Event()


def choose(con, now=None):
    """Rotate on recent skips; otherwise learn preference without repeating a job."""
    from .common import stats_table
    now = time.time() if now is None else now
    with music._lock:
        stats_table(con)
        rows = con.execute('select source,steps,last_step from source_stats').fetchall()
        stats = {n: int(s or 0) for n, s, _ in rows}
        last = {n: at for n, _, at in rows}
        cooldowns = {}
        if con.execute("select 1 from sqlite_master where type='table' and name='feed_state'").fetchone():
            for key, value in con.execute("select k,v from feed_state where k like '%:cooldown'"):
                try:
                    cooldowns[key.removesuffix(':cooldown')] = float(value)
                except (ValueError, TypeError):
                    continue
        # Shelved platforms (M66: TikTok unless MUSIC_PLATFORMS turns it on) get no turns at all.
        available = [job for job in ALL if cooldowns.get(job.NAME, 0) <= now
                     and platform_scope.active(platform_scope.of_job(job))]
        if not available:
            return None
        rapid_skips = False
        if con.execute("select 1 from sqlite_master where type='table' and name='plays'").fetchone():
            rapid_skips = con.execute("""select 1 from plays where outcome in ('early','alt_x')
                and at>=datetime(?,'unixepoch','-45 seconds')
                and at<=datetime(?,'unixepoch') limit 1""", (now, now)).fetchone() is not None
    for job in available:
        if not stats.get(job.NAME):
            return job
    if rapid_skips:
        # Try native TikTok sooner during frequent skips; retain rotation between attempts.
        columns = {r[1] for r in con.execute('pragma table_info(plays)')}
        if 'dwell_s' in columns:
            recent = con.execute("select outcome,coalesce(dwell_s,heard_s,0) from plays "
                                 "where at>=datetime(?,'unixepoch','-45 seconds') and at<=datetime(?,'unixepoch') "
                                 "order by id desc limit 3", (now,now)).fetchall()
            newest = max((last.get(job.NAME) or '' for job in ALL), default='')
            if (len(recent)==3 and all(k in ('early','alt_x') and d<=8 for k,d in recent)
                    and tiktok in available and (last.get(tiktok.NAME) or '') != newest):
                return tiktok
        return min(available, key=lambda job: (last.get(job.NAME) or '', stats[job.NAME]))
    # Learned source quality must not permanently hide another available feed.
    cutoff = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(now - 15 * 60))
    overdue = [job for job in available if last.get(job.NAME) and last[job.NAME] <= cutoff]
    if overdue:
        return min(overdue, key=lambda job: last[job.NAME])
    last_job = max((job for job in ALL if last.get(job.NAME)),
                   key=lambda job: last[job.NAME], default=None)
    if len(available) > 1 and last_job is not None:
        available = [job for job in available if job.NAME != last_job.NAME]
    total = sum(stats.values())
    # Only this learned choice reads the feedback: one grouped query, not the full per-source report.
    with music._lock:
        feedback = source_graph.kind_totals(con)
    no_feedback = dict(liked=0, played=0, done=0, skipped=0, skip_events=0)
    def score(job):
        platform = getattr(job, 'platform', job.NAME.split('_')[0])
        kind = getattr(job, 'kind', 'search')
        r = feedback.get((platform, kind), no_feedback)
        skipped = r['skip_events'] + r['skipped'] * .5
        quality = (3*r['liked'] + r['done'] - skipped) / (2 + r['liked'] + r['played'])
        return quality + .8 * math.sqrt(math.log(total + 2) / (stats[job.NAME] + 1))
    return max(available, key=score)


def maintain(stop=None):
    """One source writer, independent of model warmup and ready-audio serving."""
    from .common import record
    stop = stop if stop is not None else threading.Event()
    while not stop.is_set():
        if not music.preparation_allowed():
            stop.wait(1)
            continue
        con = None
        job = None
        try:
            con = music.db()
            music.pool_table(con)
            job = choose(con)
            if job is not None:
                result = job.step(con)
                record(con, job.NAME, result if isinstance(result, dict) else {})
                music.log('sources: completed', job.NAME)
        except (Exception, SystemExit) as error:
            # Provider exceptions may contain credentials or signed URLs.
            music.log('sources: step failed', type(error).__name__)
            if con is not None and job is not None:
                try:
                    record(con, job.NAME, {'skipped': type(error).__name__})
                    with music._lock:
                        con.execute('create table if not exists feed_state(k text primary key,v text)')
                        con.execute('insert or replace into feed_state values(?,?)',
                                    (job.NAME + ':cooldown', str(time.time() + 60)))
                        con.commit()
                except Exception:
                    pass
        finally:
            if con is not None:
                con.close()
        WAKE.wait(10 if not stop.is_set() else 0)
        WAKE.clear()
