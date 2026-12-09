# -*- coding: utf-8 -*-
"""Source: tracks straight from YouTube Music SEARCH (The owner 2026-10-24: "поиск нужно использовать как источник треков").
Search ranks official songs by relevance and popularity, so a good query returns real releases, not farms.

Queries live in table st_q and evolve:
  - start: genre / style + year ("techno 2026", "darksynth 2025", "drum and bass instrumental"…)
  - from what he listens through and 👍: the artist name ("<artist>") and "<artist> type" style queries
  - names of user playlists people made (any wording)
  - from what passes: a query is repeated more often the more of its results pass the filters (yield)
One step = QUERIES_PER_STEP queries, SONGS_PER_QUERY songs each, all through every rule (music.verdict).
Search itself goes through ytsearch.py (the single search module)."""
import music
import ytsearch
from rules.titles import FARM
from .common import to_pool

NAME = "search_tracks"
QUERIES_PER_STEP, SONGS_PER_QUERY = 3, 40
START = [
    "techno 2026", "techno 2025", "hard techno 2026", "melodic techno 2026", "dark techno", "industrial techno 2025",
    "drum and bass 2026", "drum and bass instrumental", "neurofunk 2025", "liquid drum and bass 2026",
    "synthwave 2026", "darksynth 2025", "cyberpunk instrumental", "retrowave 2025", "midtempo bass 2025",
    "phonk instrumental 2025", "drift phonk 2026", "dubstep 2026", "electro house 2026", "progressive house 2025",
    "breakbeat 2025", "trance 2026", "afro house instrumental", "game soundtrack 2025", "doom metal soundtrack",
    "electronic instrumental 2026", "cinematic electronic 2025", "hybrid trailer music 2025",
]


def _tables(con):
    with music._lock:
        con.execute("create table if not exists st_q(query text primary key, origin text, runs integer default 0, "
                    "found integer default 0, passed integer default 0, last_run text)")
        con.executemany("insert or ignore into st_q(query, origin) values(?, 'start')", [(q,) for q in START])
        con.commit()


def _grow(con):
    """Artists he listened through / 👍'd become queries; so do the NAMES of user playlists people made (table pl) —
    how people name music is a good search query (The owner 2026-10-24: "по любым запросам")."""
    with music._lock:
        if con.execute("select 1 from sqlite_master where name='pl'").fetchone():
            titles = [r[0] for r in con.execute("select title from pl where title not like '(author%' "
                                                "order by random() limit 30")]
            con.executemany("insert or ignore into st_q(query, origin) values(?, 'user playlist name')",
                            [(t[:80],) for t in titles if t])
            con.commit()
    with music._lock:
        arts = [r[0] for r in con.execute(
            "select artists from plays where outcome='done' and artists<>'' union select artists from liked")] \
            if con.execute("select 1 from sqlite_master where name='plays'").fetchone() else \
            [r[0] for r in con.execute("select artists from liked")]
        new = []
        for a in arts:
            a0 = (a or "").replace(" і ", ",").replace(" & ", ",").split(",")[0].strip()
            if a0 and not FARM.search(a0):
                new.append((a0, "listened/liked artist"))
        con.executemany("insert or ignore into st_q(query, origin) values(?,?)", new)
        con.commit()


def step(con):
    _tables(con)
    _grow(con)
    with music._lock:  # never-run first, then the best yield, then least run
        qs = [r[0] for r in con.execute(
            "select query from st_q order by runs>0, (passed+1.0)/(found+2.0) desc, runs, coalesce(last_run,'') "
            "limit ?", (QUERIES_PER_STEP,))]
    res = {}
    for q in qs:
        try:
            hits = ytsearch.songs(q, SONGS_PER_QUERY)
        except Exception as e:
            music.log(f"search_tracks: '{q}' failed: {str(e)[:60]}")
            hits = []
        r = to_pool(con, hits, NAME, f"«{q}»")
        res[q] = r
        with music._lock:
            con.execute("update st_q set runs=runs+1, found=found+?, passed=passed+?, last_run=datetime('now') "
                        "where query=?", (r["candidates"], r["passed"], q))
            con.commit()
    return res
