# -*- coding: utf-8 -*-
"""Sources: Spotify search and SoundCloud search (2026-10-25: Spotify and SoundCloud, through the listener's own accounts).

Queries are shared with the YouTube search source (st_q: genres + years, artists he listened through / 👍'd,
names of user playlists); each platform keeps its own record of what each query gave (table fq), so a query
that works on SoundCloud but not on Spotify is repeated only there.
  Spotify: "<query without years> year:2022-<this year>" — the year filter is Spotify's own (release date), one
           page of 10 (development-mode limit).
  SoundCloud: the query, 2–10 min tracks only (no DJ sets), 50 per page.
Every candidate goes through sources/foreign.py (platform facts + the same song on YouTube Music).
"""
import re
import time
from urllib.error import HTTPError

import catalog
import music
import source_graph
from platforms import soundcloud as sc_facts, spotify as sp_facts
from . import foreign
from .feeds import _get, _put
from .common import retire_seeds
from .search_tracks import START_TEMPLATES, start_queries

QUERIES_PER_STEP = 1


def _tables(con, platform):
    with music._lock:
        con.execute("create table if not exists fq(platform text, query text, runs integer default 0, "
                    "found integer default 0, passed integer default 0, last_run text, primary key(platform, query))")
        qs, theirs = start_queries(), set()
        if con.execute("select 1 from sqlite_master where name='st_q'").fetchone():
            rows = con.execute("select query, origin from st_q where origin in ('listened/liked artist','start') "
                               "or passed > 0").fetchall()
            qs += [q for q, _ in rows]
            theirs = {q for q, origin in rows if origin != "start"}  # playlist names and artists keep their years
        con.executemany("insert or ignore into fq(platform, query) values(?,?)", [(platform, q) for q in qs])
        # fq has no origin: last year's start queries retire by their shape, also the ones st_q still holds while
        # search_tracks gets no turns
        retire_seeds(con, "fq", START_TEMPLATES, keep=theirs)
        con.commit()


def _pick(con, platform):
    with music._lock:
        return [r[0] for r in con.execute(
            "select query from fq where platform=? order by runs>0, (passed+1.0)/(found+2.0) desc, runs, "
            "coalesce(last_run,'') limit ?", (platform, QUERIES_PER_STEP))]


def _done(con, platform, q, r):
    with music._lock:
        con.execute("update fq set runs=runs+1, found=found+?, passed=passed+?, last_run=datetime('now') "
                    "where platform=? and query=?", (r["candidates"], r["passed"], platform, q))
        con.commit()


def _capture(con, platform, query, items):
    with music._lock:
        sid = source_graph.register(con, platform, "search", query, f"«{query}»")
        catalog.capture_page(con, platform, items, sid)
        con.commit()
    return sid


def spotify_step(con):
    import spotify
    if not spotify.connected():
        return {"skipped": "Spotify not connected"}
    cooldown = "spotify_search:cooldown"
    if float(_get(con, cooldown)) > time.time():
        return {"skipped": "Spotify search is cooling down"}
    _tables(con, "spotify")
    res = {}
    years = f"year:{music.MODERN_FROM}-{time.gmtime().tm_year}"  # up to this year, so new releases are found
    for q in _pick(con, "spotify"):
        base = re.sub(r"\b20\d\d\b", "", q).strip() or q
        items = []
        for off in (0,):
            try:
                items += spotify.get("search", q=f"{base} {years}", type="track", limit=10,
                                     offset=off)["tracks"]["items"]
            except Exception as e:
                if isinstance(e, HTTPError) and e.code == 429:
                    retry = (e.headers or {}).get("Retry-After", "")
                    _put(con, cooldown, time.time() + (int(retry) if retry.isdecimal() else 300))
                    return {"skipped": "Spotify search rate limited (HTTP 429)"}
                music.log(f"spotify search '{q}' failed: {str(e)[:80]}")
                break
        sid = _capture(con, "spotify", q, items)
        r = foreign.to_pool(con, [sp_facts.facts(t) for t in items[:8] if t and t.get("id")],
                            "spotify", f"«{q}»", source_id=sid)
        _done(con, "spotify", q, r)
        res[q] = r
    return res


def soundcloud_step(con):
    import sc
    cooldown = "soundcloud_search:cooldown"
    if float(_get(con, cooldown)) > time.time():
        return {"skipped": "SoundCloud search is cooling down"}
    _tables(con, "soundcloud")
    res = {}
    for q in _pick(con, "soundcloud"):
        try:
            items = sc.call("search/tracks", auth=False, q=q, limit=50, **{"filter.duration": "medium"}).get("collection", [])
        except Exception as e:
            # HTTPError, or sc.SoundCloudChallenge (a bot check, 403): cool down like the feeds instead of retrying.
            code = getattr(e, "code", None)
            if code in (403, 429):
                retry = (getattr(e, "headers", None) or {}).get("Retry-After", "")
                _put(con, cooldown, time.time() + (int(retry) if code == 429 and retry.isdecimal()
                                                   else 3600 if code == 403 else 300))
                return {"skipped": f"SoundCloud search refused (HTTP {code})"}
            music.log(f"soundcloud search '{q}' failed: {str(e)[:80]}")
            items = []
        sid = _capture(con, "soundcloud", q, items)
        r = foreign.to_pool(con, [sc_facts.facts(t) for t in items[:8] if t.get("id")],
                            "soundcloud", f"«{q}»", source_id=sid)
        _done(con, "soundcloud", q, r)
        res[q] = r
    return res
