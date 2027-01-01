# -*- coding: utf-8 -*-
"""music: the shared core of the background worker and the command line.

What stays here:
  * the music database (cache/music.sqlite): db() creates and upgrades its tables; _lock guards every write
    (and counts a thread's waits for it while asked: _Lock);
  * the pool of candidate tracks and its filter: pool_add(), pool_ready(), disliked();
  * verdict(): every rule for one track (official release, content farm, rules/modernity, rules/vocal);
  * what the listener plays and likes: plays_table(), affinity(), taste_*() and embedding();
  * preparation_allowed(): bulk work yields while a player page is open;
  * main(): the command line (`player` (default), `worker`, `ensure-worker`, `login`, `whoami`, `names`, `sources`).

Other parts live in their own modules: worker.py (the background loop), server.py (the local HTTP API on
127.0.0.1:8791), ytm.py (YouTube Music clients), rules/ (title rules, modernity, vocals and the evidence they
read), voice_audio.py (listening with PANNs) and sources/ (where candidates come from).
Most modules still reach these through `music` (music.db, music.api, music._lock, ...), and the tests patch them
there, so moved names are re-exported here.
"""
import argparse, json, os, re, sqlite3, sys, threading, time, warnings

warnings.filterwarnings("ignore")
if sys.stdout:  # None under pythonw (hidden worker)
    sys.stdout.reconfigure(encoding="utf-8")

import player_paths  # noqa: E402  the player folder, the database path and the port

# A swap of an update that the last run left half done (a shutdown, a crash) is finished or undone before anything
# else of the player loads (U13 of the update module plan, #330). Only a worker start does this, whenever a swap
# journal exists (a finished swap leaves its journal), and it never stops the start: updater/boot.py logs a failure,
# and a failure to load updater/ itself (a swap cut off inside updater/) is logged here.
if __name__ == "__main__" and sys.argv[1:2] in (["worker"], ["ensure-worker"]) and os.path.exists(
        os.path.join(player_paths.CACHE, "update", "journal.json")):
    try:
        from updater import boot as _update_boot  # noqa: E402
        _update_boot.recover_at_start(player_paths.HERE)
    except Exception as _error:
        try:
            with open(os.path.join(player_paths.CACHE, "update", "boot.log"), "a", encoding="utf-8") as _log:
                _log.write(f"recover could not load: {type(_error).__name__}: {_error}\n")
        except OSError:
            pass
import desktop  # noqa: E402  everything OS-specific: keys, volume, window, autostart, process flags
import voice_audio  # noqa: E402  listening to a whole track (PANNs)

HERE = player_paths.HERE
# MUSIC_TOOLS: the Windows .exe points this at its tools folder (a separate copy of ffmpeg when there is one:
# ffmpeg_tool.py); a checkout keeps the shared tools folder next to the workspace.
TOOLS = os.environ.get("MUSIC_TOOLS") or os.path.abspath(os.path.join(HERE, "..", "..", "tools"))
DB = player_paths.DB

MODERN_FROM = 2022            # The owner: modern = earliest known release 2022+; any earlier evidence -> out
# Any lyrics text on YT Music = vocals.
WORKERS = 12

# Title rules live in rules/titles.py. music.py itself uses CALM_TITLE, CLASSICAL, COVER, FARM, OFFICIAL and REISSUE;
# player.py calls music.title_rules_fail; sources/user_playlists.py reads CALM_TITLE and NO_VOCALS_TITLE through
# `from music import *` (sources/seeds.py does the same import and uses none of them). Only tests read music.FEAT
# and music.REISSUE, and nothing reads VARIANT through music.
from rules.titles import (CALM_TITLE, CLASSICAL, COVER, FARM, FEAT, NO_VOCALS_TITLE, OFFICIAL,  # noqa: E402,F401
                          REISSUE, VARIANT, title_rules_fail)  # noqa: F401

class _Lock:
    """_lock: a threading.Lock that also adds each wait of a thread for it to that thread's lock_waits.seconds while it
    is a number. player.next_tracks counts so, so a slow /api/next says how long it waited for the database lock,
    whichever module took it (issue #288). For every other thread it is a plain lock."""

    def __init__(self):
        self._held = threading.Lock()

    def acquire(self, blocking=True, timeout=-1):
        if getattr(lock_waits, "seconds", None) is None:
            return self._held.acquire(blocking, timeout)
        began = time.monotonic()
        try:
            return self._held.acquire(blocking, timeout)
        finally:
            lock_waits.seconds += time.monotonic() - began

    __enter__ = acquire

    def release(self):
        self._held.release()

    def __exit__(self, *failure):
        self._held.release()

    def locked(self):
        return self._held.locked()


lock_waits = threading.local()   # .seconds: this thread's waits for _lock while counted; unset or None otherwise
_lock = _Lock()
NO_WINDOW = desktop.NO_WINDOW  # hidden worker: ffmpeg must not flash console windows
desktop.hide_child_consoles()
from worklog import log  # noqa: E402


# ---------------- account ----------------
# The YouTube Music clients live in ytm.py; music re-exports them for the modules and tests that use music.api etc.
from ytm import PROFILE, STATE, UA, account, anon, api, login, names, report_play, retry, target  # noqa: E402,F401


# ---------------- cache ----------------

# Columns added to the first tables over time, in the order they were added (an old database gets each missing one;
# a new one gets them all in this order).
_UPGRADES_BEFORE_POOL = (
    ("artists", "source", "text"),
    ("artists", "heard_n", "integer"),
    ("tracks", "full_seconds", "real"),      # vocal seconds over the whole track
    ("tracks", "full_share", "real"),
    ("tracks", "full_at", "text"),
    ("tracks", "modern_score", "real"),      # rules/modernity.py and rules/vocal.py results
    ("tracks", "modern_evidence", "text"),
    ("tracks", "vocal_score", "real"),
    ("tracks", "vocal_evidence", "text"),
    ("tracks", "vtype", "text"),             # MUSIC_VIDEO_TYPE_ATV / OMV / UGC
    ("tracks", "cover_of", "text"),          # '' = checked, no older song with this title
    ("tracks", "full_method", "text"),       # 'panns' (fast); older rows were Demucs
    ("tracks", "features", "text"),          # JSON of the whole-track PANNs answer (voice_audio.voice_fast)
)
_UPGRADES_AFTER_POOL = (
    ("pool", "src_pl", "text"),
    ("tracks", "yt_twin", "text"),
    ("tracks", "url", "text"),
)


def add_missing_columns(con, upgrades):
    """Add each (table, column, type) the database does not have yet."""
    known = {}
    for table, column, kind in upgrades:
        if table not in known:
            known[table] = {r[1] for r in con.execute(f"pragma table_info({table})")}
        if column not in known[table]:
            con.execute(f"alter table {table} add column {column} {kind}")
            known[table].add(column)


def db():
    """A connection to the music database (WAL, long busy timeout), with its tables created or upgraded."""
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=120, check_same_thread=False)
    c.execute("pragma journal_mode=WAL")   # worker + keys + manual runs write at once (2026-10-24: "database is locked")
    c.execute("pragma busy_timeout=120000")
    c.executescript("""
    create table if not exists albums(album_id text primary key, year integer);
    create table if not exists seeds(videoId text primary key, title text, artists text, artist_id text,
        origin text, expanded_at text);
    create table if not exists artists(artist_id text primary key, name text, top_checked integer, top_sung integer,
        singer integer, checked_at text);
    create table if not exists tracks(videoId text primary key, title text, artists text, album_id text,
        lyrics_chars integer, earliest integer, evidence text, voice_active real, verdict text, reason text,
        checked_at text);
    """)
    add_missing_columns(c, _UPGRADES_BEFORE_POOL)
    # tracks skipped as unwanted, never added again
    c.execute("create table if not exists disliked(videoId text, title text, artists text, at text, "
              "primary key(videoId, title))")
    # Recovery 2026-11-22: the old installation had these tables/columns from
    # previous runs. The restored player must also work with a new, empty DB.
    c.execute("create table if not exists liked(videoId text primary key, title text, artists text, at text)")
    pool_table(c)
    plays_table(c)
    add_missing_columns(c, _UPGRADES_AFTER_POOL)
    c.commit()
    return c


def _nt(x):
    import unicodedata
    return unicodedata.normalize("NFC", x or "").strip().casefold()


_dis_cache = {"at": 0.0, "ids": set(), "titles": set(), "pairs": set()}


def _dis_refresh(con):
    if time.time() - _dis_cache["at"] < 2:
        return
    ids, titles, pairs = set(), set(), set()
    for vid, title, arts in con.execute("select videoId, title, artists from disliked").fetchall():
        if vid:
            ids.add(vid)
        else:
            titles.add(_nt(title))
        base = _nt(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", title or ""))
        a0 = _nt((arts or "").replace(" і ", ",").replace(" & ", ",").split(",")[0])
        if base:
            pairs.add((a0, base))
    _dis_cache.update(at=time.time(), ids=ids, titles=titles, pairs=pairs)


def disliked(con, t):
    """Alt+X'ed (or 👎 on YT): by videoId; by title when skipped outside the playlist (Chrome gives only the title);
    and by first artist + title without brackets — the same song uploaded under another videoId (2026-10-24: a
    skipped «Rip And Tear» came back as a second upload). Titles compared Unicode-normalized."""
    _dis_refresh(con)
    if t.get("videoId") in _dis_cache["ids"] or _nt(t.get("title")) in _dis_cache["titles"]:
        return True
    arts = t.get("artists")
    arts = names(t) if isinstance(arts, list) else (arts or "")
    base = _nt(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", t.get("title") or ""))
    a0 = _nt(arts.replace(" і ", ",").replace(" & ", ",").split(",")[0])
    return (a0, base) in _dis_cache["pairs"]


# Switch for listening candidates (whole-track check). History: off/on 2026-10-23; OFF again 2026-10-24: listening to
# candidates is postponed until there are enough Alt+C likes to learn from. So candidates pass by
# year / lyrics / title / singer / cover / official release / farm rules only. With AUDIO off nothing is listened to,
# the tracks he 👍 included: taste_refresh() fingerprints no new track, so taste_scores() works only with the
# fingerprints made while AUDIO was on. Verdicts made by ear earlier stay remembered (vocal / calm stay out).
AUDIO = False


def pool_table(con):
    con.execute("create table if not exists pool(videoId text primary key, title text, artists text, "
                "added_at text, source text)")


def pool_add(con, rows, source):
    pool_table(con)
    with _lock:
        con.executemany("insert or ignore into pool(videoId,title,artists,added_at,source) values(?,?,?,datetime('now'),?)",
                        [(r["videoId"], r.get("title"), r.get("artists"), source) for r in rows])
        con.commit()


def pool_ready(con):
    """Tracks for the playlist: in the pool, heard in full and clean, never skipped with Alt+X, not from a singer,
    not found vocal by any check. Newest first."""
    from rules import evidence
    pool_table(con)
    sing = {r[0].lower() for r in con.execute("select name from artists where singer=1 and name is not null")}
    vtypes = dict(con.execute("select videoId, vtype from tracks where vtype is not null").fetchall())
    out = []
    for vid, title, arts in con.execute(
            "select p.videoId, p.title, p.artists from pool p join tracks t on t.videoId=p.videoId "
            "where (? = 0 or (t.full_method='panns' and t.full_seconds < ? and t.full_share < ?)) "
            "and coalesce(t.verdict,'ok') not in ('vocal','old','calm','cover') order by p.added_at desc",
            (int(AUDIO), evidence.FULL_SECONDS, evidence.FULL_SHARE)).fetchall():
        if disliked(con, {"videoId": vid, "title": title, "artists": arts}):  # artists: catch other uploads too
            continue
        if COVER.search(title or "") or CLASSICAL.search(f"{title} {arts}"):  # rules added after it was checked
            continue
        if REISSUE.search(title or ""):
            continue  # the reissue words of rules/titles.py (for tracks judged before the rule existed)
        if CALM_TITLE.search(f"{title} {arts}"):  # "Chill Beats Lofi — Coffee at Night", "Study Calm Sounds"…
            continue
        if FARM.search(arts or "") or vtypes.get(vid) not in OFFICIAL + ("SPOTIFY", "SOUNDCLOUD", "TIKTOK"):  # farms; uploads / type unknown
            continue
        if {a.strip().lower() for a in (arts or "").split(",")} & sing:
            continue
        out.append({"videoId": vid, "title": title, "artists": arts})
    # Music that makes you want to work: the most driving tracks (by sound) go first
    with _lock:
        en = {v: json.loads(f).get("energy", 0) for v, f in con.execute(
            "select videoId, features from tracks where features like '%\"energy\"%'")}
    out.sort(key=lambda t: -en.get(t["videoId"], 0))
    try:
        aff = affinity(con)   # listened-through artists / sources first (listening to the end is a big plus)
    except Exception:
        aff = {}
    sc = taste_scores(con, [t["videoId"] for t in out])
    if sc:  # What hooks the listener: closest to what they like first, the least like it left out
        out.sort(key=lambda t: -sc.get(t["videoId"], -1))
        scored = [t for t in out if t["videoId"] in sc]
        if len(scored) >= 40:
            cut = sorted(sc[t["videoId"]] for t in scored)[int(len(scored) * TASTE_CUT)]
            out = [t for t in out if sc.get(t["videoId"], cut) >= cut]
    if aff:
        rank = {t["videoId"]: i for i, t in enumerate(out)}
        out.sort(key=lambda t: (-aff.get(t["videoId"], 0), rank[t["videoId"]]))
    seen_t, uniq = set(), []
    for t in out:  # the same song uploaded twice (different videoIds) appears once
        k = (_nt((t.get("artists") or "").split(",")[0]), _nt(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", t.get("title") or "")))
        if k not in seen_t:
            seen_t.add(k)
            uniq.append(t)
    out = uniq
    per, capped = {}, []
    for t in out:  # at most MAX_PER_ARTIST per (first) artist, most driving kept
        a0 = (t.get("artists") or "").split(",")[0].strip().lower()
        per[a0] = per.get(a0, 0) + 1
        if per[a0] <= MAX_PER_ARTIST:
            capped.append(t)
    return capped


def verdict(con, t, source_title=""):
    """Every rule for one track -> (verdict, reason). The two main criteria are separate modules (rules/):
    modernity (2022+ original, confidence 0..1) and vocal (strength of distracting vocals 0..1).
    The decision is stored in tracks.verdict / tracks.reason (a calm or cover verdict stays), the early ones
    (disliked, ugc, farm) too, so worker.reassess_pool can skip them."""
    from rules import evidence, modernity, vocal
    if str(t.get('videoId') or '').startswith('tt:'):
        from sources import tiktok
        return tiktok.judge(con, t, source_title)
    try:
        title = t.get("title")
        title = title if title and title.strip() else None
        artists = names(t)
        artists = artists if artists.strip() else None
        with _lock:
            con.execute("insert into tracks(videoId,title,artists) values(?,?,?) "
                        "on conflict(videoId) do update set title=coalesce(excluded.title,tracks.title), "
                        "artists=coalesce(excluded.artists,tracks.artists)",
                        (t["videoId"], title, artists))
            con.commit()

        def early(out, why):  # decided before modernity and vocal run
            with _lock:
                con.execute("update tracks set verdict=case when verdict in ('calm','cover') then verdict else ? end, "
                            "reason=? where videoId=?", (out, why[:500], t["videoId"]))
                con.commit()
            return out, why
        if disliked(con, t):
            return early("disliked", "Alt+X")
        vt = t.get("videoType")
        if vt:
            with _lock:
                con.execute("insert or ignore into tracks(videoId,title) values(?,?)", (t["videoId"], t.get("title")))
                con.execute("update tracks set vtype=? where videoId=?", (vt, t["videoId"])); con.commit()
            if vt not in OFFICIAL:
                return early("ugc", f"not an official release ({vt})")
        if FARM.search(names(t)):
            return early("farm", f"content-farm artist name: {names(t)}")
        m = modernity.assess(con, t)
        v = None
        if m.score >= modernity.PASS:
            if AUDIO:
                evidence.heard(con, t)  # listening feeds the vocal module's audio signal
            v = vocal.assess(con, t, source_title)
        out = "old" if m.score < modernity.PASS else ("vocal" if v.score >= vocal.OUT else "ok")
        why = f"modern {m.score:.2f} [{m.text()}]" + (f" | vocal {v.score:.2f} [{v.text()}]" if v else "")
        with _lock:
            con.execute("insert or ignore into tracks(videoId,title,artists) values(?,?,?)",
                        (t["videoId"], t.get("title"), names(t)))
            con.execute("update tracks set modern_score=?, modern_evidence=?, vocal_score=?, vocal_evidence=?, "
                        "verdict=case when verdict in ('calm','cover') then verdict else ? end, reason=? where videoId=?",
                        (m.score, m.text(), v.score if v else None, v.text() if v else None, out, why[:500], t["videoId"]))
            con.commit()
        return out, why
    except Exception as e:
        return "unknown", f"error {str(e)[:80]}"


# ---------------- shared filter constants (used by rules, pool_ready and the sources) ----------------
MAX_PER_ARTIST = 3  # no "12 tracks of one improviser" among the ready tracks


# ---------------- what the owner actually listens to ----------------
# 2026-10-24: a track listened to the end is already a big plus for it and for similar tracks, before any Alt+C.
# The player page reports how each track ended, and player.on_event writes it to table `plays`: played to its end
# or >= 80 % of it really heard -> 'done' (strong plus); skipped earlier -> 'early' / 'alt_x' (weak minus, never a
# ban); skipped before anything was heard -> 'unheard'. Per artist and per source the done counts feed the playlist
# order (`affinity`), and tracks heard in full seed the radio and related-track feeds (sources/feeds.py `_seeds`).


def plays_table(con):
    con.execute("create table if not exists plays(id integer primary key autoincrement, videoId text, title text, "
                "artists text, length_s real, heard_s real, outcome text, at text)")


def _first_artist(arts):
    """The first artist of an artist string, Unicode-normalized: 'A, B', 'A & B' and 'A і B' all give 'a'."""
    return _nt((arts or "").replace(" і ", ",").replace(" & ", ",").split(",")[0])


def affinity(con):
    """Lasting preference: +1 for a completed artist, +0.5 for its source, +3 for a liked artist. Plays, likes and
    pool rows are matched by the same first-artist key (_first_artist), so finishing 'A & B' lifts 'A & B' too."""
    with _lock:
        rows = con.execute("select artists, videoId from plays where outcome='done'").fetchall()
        src_of = dict(con.execute("select videoId, coalesce(src_pl, source) from pool").fetchall())
        liked_arts = [r[0] for r in con.execute("select artists from liked")]
    art, src = {}, {}
    for arts, vid in rows:
        a0 = _first_artist(arts)
        art[a0] = art.get(a0, 0) + 1
        if vid and src_of.get(vid):
            src[src_of[vid]] = src.get(src_of[vid], 0) + 0.5
    for arts in liked_arts:
        a0 = _first_artist(arts)
        art[a0] = art.get(a0, 0) + 3
    with _lock:
        pool = con.execute("select videoId, artists, coalesce(src_pl, source) from pool").fetchall()
    return {vid: art.get(_first_artist(a), 0) + src.get(s, 0) for vid, a, s in pool}


# ---------------- taste: what hooks the owner ----------------
# 2026-10-24: the playlist is even and decent, but the player has to learn to pick what really hooks the listener.
# PANNs gives a 2048-d embedding per 5 s window = a "sound fingerprint" (timbre, rhythm, density, mood). Whole-track
# mean embeddings of what he LIKES (YT likes, tracks of his own playlists, Alt+C, his 5 references) and of what he
# THREW AWAY (Alt+X) form two reference sets. A candidate's score = closeness to the liked set − half its closeness to
# the thrown-away set (mean cosine to the k nearest of each). The playlist is ordered by this score; the weakest part
# is left out. Taste tracks are only fingerprinted: no verdicts, no singer marks (they may be old or sung).
TASTE_K, TASTE_CUT = 5, 0.25   # k nearest; drop the lowest-scoring quarter once enough is ready
# 2026-10-24: a skipped (Alt+X) track never comes back, but its author / genre / similar sound must NOT be cut:
# similarity to skipped tracks only nudges the score down a little.
DISLIKE_WEIGHT = 0.2
OWN_PLAYLISTS_SKIP = ("Работа: современное без вокала", "Episodes for Later")


def emb_table(con):
    con.execute("create table if not exists emb(videoId text primary key, vec blob, at text)")


def embedding(con, vid):
    """Cached whole-track PANNs embedding (float16, L2-normalised) or None."""
    import numpy as np
    emb_table(con)
    with _lock:
        r = con.execute("select vec from emb where videoId=?", (vid,)).fetchone()
    if r:
        return np.frombuffer(r[0], dtype=np.float16).astype(np.float32)
    a = voice_audio.audio32(vid)
    if a is None:
        return None
    e = voice_audio.embedding_of(a)
    with _lock:
        con.execute("insert or replace into emb values(?,?,datetime('now'))", (vid, e.astype(np.float16).tobytes()))
        con.commit()
    return e


def taste_sets(con, y=None):
    """videoIds he likes / threw away. Account calls only for his own likes and playlists."""
    likes = set()
    if AUDIO:
        y = y or api()
        try:
            likes |= {t["videoId"] for t in (y.get_liked_songs(limit=2000).get("tracks") or []) if t.get("videoId")}
        except Exception as e:
            log(f"taste: liked songs failed {str(e)[:60]}")
        try:
            for p in y.get_library_playlists(limit=100):
                if p.get("title") in OWN_PLAYLISTS_SKIP or p.get("playlistId") in ("LM", target()):
                    continue
                ts = retry(y.get_playlist, p["playlistId"], limit=500).get("tracks") or []
                likes |= {t["videoId"] for t in ts if t.get("videoId")}
        except Exception as e:
            log(f"taste: own playlists failed {str(e)[:60]}")
    with _lock:
        likes |= {r[0] for r in con.execute("select videoId from liked")}
        likes |= {r[0] for r in con.execute("select videoId from seeds where origin='Ars reference'")}
        dis = {r[0] for r in con.execute("select videoId from disliked where videoId<>''")}
        if not AUDIO:  # only Alt+C 👍 tracks stay taste tracks (The owner 2026-10-24); none is listened to now
            likes = {r[0] for r in con.execute("select videoId from liked")}
            dis = set()
        # a 👍 on Spotify / SoundCloud / TikTok enters the sound taste under the id of its YouTube twin (tracks.yt_twin,
        # stored by the source's own check or by local_audio; older rows may not be exact), so it meets a fingerprint
        # made of that twin; a track with no twin has no fingerprint to meet and stays out. Only ids are mapped here: with AUDIO off
        # nothing is listened to (see AUDIO above), and which audio plays is local_audio's rule (dev/SPEC.md 8.1)
        twin = dict(con.execute("select videoId, yt_twin from tracks where videoId like '%:%' and yt_twin is not null"))
        likes = {twin.get(v, v) for v in likes if ":" not in v or v in twin}
        dis = {twin.get(v, v) for v in dis if ":" not in v or v in twin}
    return likes - dis, dis


def taste_refresh(con, budget=60):
    """Fingerprint up to `budget` not-yet-fingerprinted taste tracks (likes first)."""
    likes, dis = taste_sets(con)
    emb_table(con)
    with _lock:
        have = {r[0] for r in con.execute("select videoId from emb")}
    todo = [v for v in list(likes) + list(dis) if v not in have][:budget]
    done = sum(1 for v in todo if preparation_allowed() and embedding(con, v) is not None) if AUDIO else 0
    with _lock:
        con.execute("create table if not exists taste(videoId text primary key, side integer)")  # 1 like, -1 dislike
        con.execute("delete from taste")
        con.executemany("insert or replace into taste values(?,1)", [(v,) for v in likes])
        con.executemany("insert or replace into taste values(?,-1)", [(v,) for v in dis])
        con.commit()
    return {"likes": len(likes), "dislikes": len(dis), "fingerprinted_now": done, "waiting": len(todo) - done}


def taste_scores(con, vids):
    """{videoId: score} for candidates that have a fingerprint; needs at least 10 liked fingerprints."""
    import numpy as np
    emb_table(con)
    with _lock:
        con.execute("create table if not exists taste(videoId text primary key, side integer)")
        rows = con.execute("select t.side, e.vec from taste t join emb e on e.videoId=t.videoId").fetchall()
        cand = dict(con.execute("select videoId, vec from emb where videoId in (select value from json_each(?))",
                                (json.dumps(list(vids)),)).fetchall()) if vids else {}
    pos = [np.frombuffer(v, dtype=np.float16).astype(np.float32) for s, v in rows if s == 1]
    neg = [np.frombuffer(v, dtype=np.float16).astype(np.float32) for s, v in rows if s == -1]
    if len(pos) < 10 or not cand:
        return {}
    P = np.stack(pos)
    N = np.stack(neg) if neg else None
    out = {}
    for vid, v in cand.items():
        e = np.frombuffer(v, dtype=np.float16).astype(np.float32)
        sp = np.sort(P @ e)[-TASTE_K:].mean()
        sn = np.sort(N @ e)[-TASTE_K:].mean() if N is not None else 0.0
        out[vid] = float(sp - DISLIKE_WEIGHT * sn)
    return out


def preparation_allowed():
    """Bulk work yields to any live player page; called between bounded units."""
    pages = sys.modules.get('page_bus')
    return pages is None or pages.alive()['pages'] == 0


def main():
    sys.modules.setdefault("music", sys.modules[__name__])  # sources/* do `import music`: reuse this instance
    p = argparse.ArgumentParser(
        description="ADHD Player (Music That Works): плеер поверх Spotify/YouTube Music/SoundCloud/TikTok.\n"
                    "worker — поиск и локальный сервер; player — открыть плеер и запустить фон при необходимости.\n"
                    "login — вход в YouTube Music для проверок; вход в Spotify: spotify.py login.\n"
                    "Настройка и ограничения: README.md.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd")
    for c in ("worker", "ensure-worker", "player", "login", "whoami", "names", "sources"):
        sp.add_parser(c)
    a = p.parse_args()
    cmd = a.cmd or "player"
    import worker   # after the alias above, so worker.py shares this module
    if cmd == "worker":
        return worker.run()
    if cmd == "ensure-worker":
        worker.ensure(foreground=True)
        return
    if cmd == "player":  # open the own player (starting the worker that serves it if needed)
        if worker.ensure():
            time.sleep(4)
        desktop.open_player(desktop.PLAYER_URL)
        log("opened player page " + desktop.PLAYER_URL)
        return
    if cmd == "login":
        return login()
    if cmd == "whoami":
        return print(json.dumps({"account": api().get_account_info().get("accountName")}, ensure_ascii=False))
    if cmd == "sources":  # what each source gives: found / passed / in pool / ready / 👍 / Alt+X
        from sources import common as src_common
        return print("\n".join(json.dumps(r, ensure_ascii=False) for r in src_common.report(db())))
    if cmd == "names":  # how users name their playlists: every title found, with the query and the sample yield
        from sources.user_playlists import disc_tables
        con = db(); disc_tables(con)
        rows = con.execute("select p.title, p.query, p.yield, p.n from pl p where p.title not like '(author%' "
                           "order by coalesce(p.yield,-1) desc, p.title").fetchall()
        print(f"{len(rows)} user playlists, {con.execute('select count(*) from q').fetchone()[0]} queries")
        return print("\n".join(f"{'' if y_ is None else round(y_ * 100):>4}%  {t}   ← {q}" for t, q, y_, n in rows))


if __name__ == "__main__":
    main()
