# -*- coding: utf-8 -*-
"""Shared plumbing for the sources: run every rule on candidates, put the good ones into the pool, count per source,
and the year in the genre + year search queries."""
import datetime
import json
import re

import catalog
import music
import source_graph

# Genre + year search queries name the year as {year} (this year) and {last_year} (the year before) instead of writing
# it (#247): written years went stale every January 1 and the search kept asking for last year's music.
YEAR_FIELD = re.compile(r"\{(?:year|last_year)\}")


def today():
    """The listener's calendar day (local time), so the queries ask for the new year from their January 1."""
    return datetime.date.today()


def seed_queries(templates, day=None):
    """The queries for `day` (default today): "techno {year}" is "techno 2027" during 2027. Built at every call, so a
    worker that runs across New Year's Eve asks for the new year without a restart."""
    year = (day or today()).year
    return [t.format(year=year, last_year=year - 1) for t in templates]


def stale_seeds(queries, templates, day=None):
    """The queries that a year template made on an earlier day and no longer makes: "techno 2025" once
    "techno {last_year}" means 2026. A query of any other shape is kept, whatever year it names."""
    current = set(seed_queries(templates, day))
    shapes = [re.compile(r"20\d\d".join(re.escape(part) for part in YEAR_FIELD.split(t)))
              for t in templates if YEAR_FIELD.search(t)]
    return [q for q in queries if q not in current and any(s.fullmatch(q or "") for s in shapes)]


def retire_seeds(con, table, templates, origin=None, keep=(), day=None):
    """Delete the rows of `table` (keyed by its column `query`) whose query a year template made in an earlier year,
    so last year's seeds stop competing with this year's. A playlist title that happens to read the same is the
    listeners' data, not our seed: only rows of `origin` go, when given, and never a query in `keep`. The caller holds
    music._lock and commits."""
    sql = f"select query from {table} where query glob '*20[0-9][0-9]*'" + (" and origin=?" if origin else "")
    rows = [r[0] for r in con.execute(sql, (origin,) if origin else ()) if r[0] not in keep]
    old = stale_seeds(rows, templates, day)
    con.executemany(f"delete from {table} where query=?", [(q,) for q in old])
    return old


def stats_table(con):
    con.execute("create table if not exists source_stats(source text primary key, steps integer default 0, "
                "found integer default 0, passed integer default 0, last_step text, last_result text)")


def to_pool(con, tracks, source, detail="", source_id=None):
    """Rules for each candidate; good ones (and ones whose audio is temporarily unavailable) -> pool.
    pool.source = "<source>: <detail>"."""
    from concurrent.futures import ThreadPoolExecutor
    seen, cand = set(), []
    for t in tracks:
        v = t.get("videoId")
        if v and v not in seen:
            seen.add(v)
            cand.append(t)
    with music._lock:
        sid = source_id or source_graph.register(con, 'youtube', source, detail or source, detail or source)
        # Feeds with an explicit source registered and saved their raw page before selection.
        if source_id is None:
            catalog.capture_page(con, 'youtube', [t for t in cand if ':' not in t['videoId']], sid)
        for t in cand:
            con.execute('insert or ignore into tracks(videoId,title,artists) values(?,?,?)', (t['videoId'], t.get('title'), music.names(t)))
            source_graph.link(con, t['videoId'], sid)
        con.commit()
        have = {r[0] for r in con.execute("select videoId from pool where videoId in (select value from json_each(?))",
                                          (json.dumps([t["videoId"] for t in cand]),))}
    cand = [t for t in cand if t["videoId"] not in have]
    with ThreadPoolExecutor(music.WORKERS) as ex:
        res = list(ex.map(lambda t: (t, *music.verdict(con, t, detail)), cand))
    good = [t for t, v, _ in res if v == "ok"]
    later = [t for t, v, why in res if v == "unknown" and "audio" in why]
    music.pool_table(con)
    with music._lock:
        con.executemany("insert or ignore into pool(videoId,title,artists,added_at,source) values(?,?,?,datetime('now'),?)",
                        [(t["videoId"], t.get("title"), music.names(t), f"{source}: {detail}"[:200]) for t in good + later])
        con.commit()
    return {"candidates": len(cand), "passed": len(good), "audio_later": len(later)}


def record(con, source, result):
    stats_table(con)
    found = sum(r.get("candidates", 0) for r in result.values() if isinstance(r, dict)) if isinstance(result, dict) else 0
    passed = sum(r.get("passed", 0) for r in result.values() if isinstance(r, dict)) if isinstance(result, dict) else 0
    with music._lock:
        con.execute("insert or ignore into source_stats(source) values(?)", (source,))
        con.execute("update source_stats set steps=steps+1, found=found+?, passed=passed+?, last_step=datetime('now'), "
                    "last_result=? where source=?", (found, passed, json.dumps(result, ensure_ascii=False)[:500], source))
        con.commit()


def report(con):
    """Per source: steps, found, passed, in the pool, ready for the playlist, 👍 and Alt+X among its tracks."""
    stats_table(con)
    ready = {t["videoId"] for t in music.pool_ready(con)}
    out = []
    for src, steps, found, passed in con.execute("select source, steps, found, passed from source_stats"):
        vids = [r[0] for r in con.execute("select videoId from pool where source like ?", (src + ":%",))]
        liked = con.execute("select count(*) from liked where videoId in (select value from json_each(?))", (json.dumps(vids),)).fetchone()[0] if vids else 0
        skipped = con.execute("select count(*) from disliked where videoId in (select value from json_each(?))", (json.dumps(vids),)).fetchone()[0] if vids else 0
        out.append({"source": src, "steps": steps, "found": found, "passed": passed, "pool": len(vids),
                    "ready": sum(1 for v in vids if v in ready), "liked": liked, "skipped": skipped})
    return out
