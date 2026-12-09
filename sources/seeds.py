# -*- coding: utf-8 -*-
"""Source: the owner's references (Nitroverts — Lockdown, Future Fate — Dangerous Data, Adam Port — Planet 9,
Parov Stelar — Chambermaid Swing, Uppermost — Uprising) and every Alt+C 👍 track: the track's YT radio and related
artists' releases from 2022 on. All of its code lives here (moved out of music.py 2026-10-24)."""
from concurrent.futures import ThreadPoolExecutor

import music
from music import *  # noqa: F401,F403  shared helpers: retry, anon, api, log, names, verdict, pool_table, constants…
from music import _lock
import ytsearch

# ---------------- taste seeds ----------------
# The owner 2026-10-24 gave reference tracks (after "треки не назову"): Nitroverts — Lockdown, Future Fate — Dangerous Data,
# Adam Port — Planet 9, Parov Stelar — Chambermaid Swing, Uppermost — Uprising. They are not added themselves (some are
# older than 2022); discovery grows FROM them: the track's YT radio, related artists' releases from 2022 on, and the
# artist names as playlist queries. Seeds live in table `seeds`; Alt+C 👍 tracks are used as seeds too.
SEED_TRACKS = [("Nitroverts", "Lockdown"), ("Future Fate", "Dangerous Data"), ("Adam Port", "Planet 9"),
               ("Parov Stelar", "Chambermaid Swing"), ("Uppermost", "Uprising")]
RADIO_N, RELATED_ARTISTS, RELEASES_PER_ARTIST = 60, 8, 4


def seed_tables(con):
    con.executescript("""
    create table if not exists seeds(videoId text primary key, title text, artists text, artist_id text,
        origin text, expanded_at text);
    create table if not exists seed_artists(artist_id text primary key, name text, from_seed text, expanded_at text);
    """)


def add_seeds(con):
    """Resolve SEED_TRACKS (and 👍 tracks) to videoIds once."""
    seed_tables(con)
    with _lock:
        have = {(r[0] or "").lower() for r in con.execute("select title from seeds")}
    for artist, title in SEED_TRACKS:
        if title.lower() in have:
            continue
        try:
            h = ytsearch.resolve(artist, title)
        except Exception:
            h = None
        if h:
            aid = next((a.get("id") for a in h.get("artists") or [] if a.get("id")), None)
            with _lock:
                con.execute("insert or ignore into seeds values(?,?,?,?,?,null)",
                            (h["videoId"], h.get("title"), names(h), aid, "The owner reference"))
                con.commit()
    with _lock:  # 👍 (Alt+C) tracks become seeds as well
        con.execute("insert or ignore into seeds(videoId,title,artists,origin) "
                    "select videoId, title, artists, 'liked' from liked")
        con.execute("insert or ignore into q(query, origin) select distinct "
                    "trim(substr(artists, 1, instr(artists||',', ',')-1)), 'seed artist' from seeds where artists<>''")
        con.commit()


def _to_pool(con, tracks, source):
    """Run every rule on candidate tracks; good ones (and audio-later ones) go to the pool."""
    tracks = [t for t in tracks if t.get("videoId")]
    with ThreadPoolExecutor(WORKERS) as ex:
        res = list(ex.map(lambda t: (t, *verdict(con, t)), tracks))
    good = [t for t, v, _ in res if v == "ok"]
    later = [t for t, v, why in res if v == "unknown" and "audio" in why]
    pool_table(con)
    with _lock:
        con.executemany("insert or ignore into pool(videoId,title,artists,added_at,source) values(?,?,?,datetime('now'),?)",
                        [(t["videoId"], t.get("title"), names(t), source) for t in good + later])
        con.commit()
    return len(good), len(later), len(tracks)


def expand_seeds(con, max_seeds=2):
    """Per call: up to `max_seeds` not-yet-expanded seeds -> radio + related artists' recent releases."""
    seed_tables(con)
    with _lock:
        todo = con.execute("select videoId, title, artists, artist_id from seeds where expanded_at is null "
                           "limit ?", (max_seeds,)).fetchall()
    out = []
    for vid, title, arts, aid in todo:
        # 1. radio: what YT plays after this track
        try:
            radio = (retry(anon().get_watch_playlist, videoId=vid, radio=True, limit=RADIO_N).get("tracks") or [])
        except Exception:
            radio = []
        g, l_, n = _to_pool(con, radio[1:], f"radio of «{arts} — {title}»")
        out.append(f"radio {title}: {g}/{n}")
        # 2. related artists -> their releases from MODERN_FROM on
        rel = []
        if aid:
            try:
                rel = ((retry(anon().get_artist, aid).get("related") or {}).get("results") or [])[:RELATED_ARTISTS]
            except Exception:
                rel = []
        for ra in rel:
            rid = ra.get("browseId")
            with _lock:
                if not rid or con.execute("select 1 from seed_artists where artist_id=?", (rid,)).fetchone():
                    continue
                con.execute("insert or ignore into seed_artists values(?,?,?,datetime('now'))", (rid, ra.get("title"), title))
                con.execute("insert or ignore into q(query, origin) values(?, 'related artist')", (ra.get("title"),))
                con.commit()
            try:
                art = retry(anon().get_artist, rid)
            except Exception:
                continue
            rels = []
            for kind in ("singles", "albums"):
                for r in ((art.get(kind) or {}).get("results") or []):
                    yr = str(r.get("year") or "")
                    if yr.isdigit() and int(yr) >= MODERN_FROM:
                        rels.append(r)
            tracks = []
            for r in rels[:RELEASES_PER_ARTIST]:
                try:
                    alb = retry(anon().get_album, r["browseId"])
                    tracks += [dict(t, album={"id": r["browseId"], "name": alb.get("title")},
                                    album_year=int(alb["year"]) if str(alb.get("year") or "").isdigit() else None)
                               for t in alb.get("tracks") or []]
                except Exception:
                    pass
            g, l_, n = _to_pool(con, tracks, f"related artist {ra.get('title')} (from «{title}»)")
            out.append(f"{ra.get('title')}: {g}/{n}")
        with _lock:
            con.execute("update seeds set expanded_at=datetime('now') where videoId=?", (vid,))
            con.commit()
    return out



NAME = "seeds"


def step(con):
    from .user_playlists import disc_tables  # seed artists become queries of the playlist search
    music.pool_table(con)
    disc_tables(con)
    add_seeds(con)
    with music._lock:
        before = con.execute("select count(*) from pool").fetchone()[0]
    r = expand_seeds(con, max_seeds=1)
    with music._lock:
        con.execute("update pool set source='seeds: '||source where source like 'radio of%' or source like 'related artist%'")
        con.commit()
        after = con.execute("select count(*) from pool").fetchone()[0]
    return {"step": r, "pool": {"candidates": 0, "passed": after - before}}
