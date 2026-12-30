# -*- coding: utf-8 -*-
"""Source: own search over community (user) playlists — queries evolve from what works, every playlist title is
kept (table pl, `music.py names`), 15-track samples, harvest of good playlists, related playlists ("the wave"),
other playlists of good authors, 👍 boosts its source playlist. All of its code lives here (moved out of music.py 2026-10-24)."""
import re
from concurrent.futures import ThreadPoolExecutor

import music
from music import *  # noqa: F401,F403  shared helpers: retry, anon, api, log, names, verdict, pool_table, constants…
from music import _lock
import ytsearch
from .common import retire_seeds, seed_queries

# ---------------- 1. source: user playlists found by search ----------------
# The owner 2026-10-23: tracks come from user (community) playlists found by YT Music search for work/coding/focus queries;
# every track of each playlist (up to PER_PLAYLIST). {year} is this year and {last_year} the year before, on the day of
# the search (sources/common.seed_queries, #247).
QUERY_TEMPLATES = [
    # What people play in the car, at the gym and so on: listening situations (mostly energetic, often instrumental)
    "car music", "driving music", "night drive", "music for the road", "car bass", "racing music", "gym music",
    "workout music", "running music", "cardio music", "gaming music", "music for gaming", "cyberpunk music",
    "hacking music", "midnight city drive", "highway music", "boxing training music",
    "музыка в машину", "музыка в дорогу", "ночная езда", "музыка для зала", "музыка для бега", "музыка для игр",
    "музика в машину", "музика в дорогу", "музика для спортзалу",
    # genre + year: users who put the year in the title collect fresh music (2026-10-23 stats)
    "techno {last_year}", "techno {year}", "drum and bass {last_year}", "drum and bass {year}", "synthwave {last_year}",
    "synthwave {year}", "darksynth", "cyberpunk {last_year}", "cyberpunk {year}", "dark techno {year}",
    "phonk instrumental", "midtempo bass", "melodic techno {year}", "progressive house {year}", "hard techno {year}",
    "electronic instrumental {year}", "instrumental {last_year}", "instrumental {year}", "gaming music {year}",
    # music that makes you want to work: drive, not background
    "grind music", "hustle music", "adrenaline music", "motivation instrumental",
    "beast mode instrumental", "high energy instrumental",
    "энергичная музыка без слов", "музика для мотивації",
    # restored 2026-10-24 (any query is allowed): work / coding / focus — track rules filter the result
    "music for work", "work music", "music for coding", "coding music", "programming music", "deep work music",
    "focus music", "concentration music", "productivity music", "techno for work", "музыка для работы",
    "музыка для программирования", "музика для роботи", "музика для програмування",
]
PLAYLISTS_PER_QUERY, PER_PLAYLIST = 12, 300


def queries(day=None):
    """Today's seed queries: "techno {year}" asks for "techno 2027" from 2027-01-01 on."""
    return seed_queries(QUERY_TEMPLATES, day)


def collect_search(y, skip_playlist):
    found, seeds = {}, queries()
    for q in seeds:
        try:
            for x in ytsearch.playlists(q, PLAYLISTS_PER_QUERY):
                pid = str(x.get("browseId") or "")
                pid = pid[2:] if pid.startswith("VL") else pid
                if pid and pid != skip_playlist:
                    found.setdefault(pid, (q, x.get("title")))
        except Exception as e:
            log(f"search '{q}' failed: {str(e)[:80]}")
    log(f"search: {len(seeds)} queries -> {len(found)} user playlists")

    def one(item):
        pid, (q, title) = item
        try:
            return q, title, retry(y.get_playlist, pid, limit=PER_PLAYLIST).get("tracks") or []
        except Exception as e:
            log(f"skip playlist {title}: {str(e)[:80]}")
            return q, title, []
    tracks = {}
    with ThreadPoolExecutor(WORKERS) as ex:
        for q, title, ts in ex.map(one, found.items()):
            for t in ts[:PER_PLAYLIST]:
                if t.get("videoId"):
                    tracks.setdefault(t["videoId"], dict(t, src=f"search «{q}» / {title}"))
    log(f"collected {len(tracks)} unique tracks from user playlists")
    return tracks



# ---------------- own search over user playlists ----------------
# 2026-10-23: a search of our own, over user playlists.
# Self-learning loop over community playlists:
#   queries  (table q)  — seeds (queries(); last year's retire on January 1) + generated: words of titles of
#                          high-yield playlists, artists of passed tracks;
#   playlists (table pl) — every playlist found; first a SAMPLE of SAMPLE_N tracks spread over it is checked
#                          (year / lyrics / singer / mid clip); only playlists whose sample yield is good are HARVESTED
#                          (all tracks -> pool); authors of good playlists are expanded (their other playlists);
#   feedback — pool.src_pl remembers the source playlist; Alt+X skips lower its score, Alt+C likes raise it.
SAMPLE_N, HARVEST_MIN_YIELD = 15, 0.2
# small steps in a loop (2026-10-23 evening: 120 samples per cycle took ~1.5 h before anything reached the playlist)
QUERIES_PER_CYCLE, NEW_PLAYLISTS_PER_CYCLE, HARVEST_PER_CYCLE = 4, 10, 3
# No years here: grow_queries skips every word made of digits, so "2027" never becomes a query either (#247).
STOP = set("""music mix playlist playlists songs song best top new the for and of to in on a by with your my from
focus work working study studying music's hour hours vol part feat official video
музыка музыки для работы работа музика для роботи плейлист лучшие песни и в на по""".split())


def disc_tables(con):
    con.executescript("""
    create table if not exists q(query text primary key, origin text, runs integer default 0, found integer default 0,
        last_run text);
    create table if not exists pl(id text primary key, title text, author text, author_id text, query text,
        n integer, sampled integer, passed integer, yield real, harvested integer default 0,
        kept integer default 0, skipped integer default 0, liked integer default 0, seen_at text);
    -- remember query -> playlist -> track; every search hit and every track of every opened playlist
    create table if not exists q_pl(query text, playlist_id text, rank integer, title text, found_at text,
        primary key(query, playlist_id));
    create table if not exists pl_tr(playlist_id text, videoId text, pos integer, title text, artists text,
        primary key(playlist_id, videoId));
    """)
    if "priority" not in [r[1] for r in con.execute("pragma table_info(pl)")]:
        con.execute("alter table pl add column priority integer default 0")  # 1 = a liked track came from here
    if "src_pl" not in [r[1] for r in con.execute("pragma table_info(pool)")]:
        con.execute("alter table pool add column src_pl text")
    with _lock:
        con.executemany("insert or ignore into q(query, origin) values(?, 'seed')", [(x,) for x in queries()])
        retire_seeds(con, "q", QUERY_TEMPLATES, origin="seed")
        con.commit()


def pl_score(row):
    """Playlist priority: sample yield, corrected by the owner's feedback on tracks that came from it."""
    y_, kept, skipped, liked = row
    return (y_ or 0) + 0.05 * kept + 0.15 * liked - 0.02 * skipped  # skips only nudge (The owner 2026-10-24)


def feedback_to_playlists(con):
    """Alt+X / Alt+C -> counters on the source playlists (pool.src_pl)."""
    with _lock:
        con.execute("update pl set skipped=(select count(*) from pool p join disliked d on d.videoId=p.videoId "
                    "where p.src_pl=pl.id)")
        con.execute("update pl set liked=(select count(*) from pool p join liked l on l.videoId=p.videoId "
                    "where p.src_pl=pl.id)")
        con.commit()


def boost_from_likes(con):
    """When a track is liked, look for more in the same place. For every 👍 track: its playlists (pl_tr) get priority
    (harvested fully, their authors expanded), the queries that found them run again first, and their titles
    become queries."""
    with _lock:
        pls = con.execute("select distinct t.playlist_id, p.title from pl_tr t join liked l on l.videoId=t.videoId "
                          "join pl p on p.id=t.playlist_id where coalesce(p.priority,0)=0").fetchall()
        for pid, title in pls:
            con.execute("update pl set priority=1, yield=max(coalesce(yield,0), ?) where id=?", (HARVEST_MIN_YIELD, pid))
            con.execute("update q set runs=0 where query in (select query from q_pl where playlist_id=?)", (pid,))
            if title:
                con.execute("insert or ignore into q(query, origin) values(?, 'liked playlist title')", (title[:60],))
        con.commit()
    return len(pls)


def find_playlists(con, y):
    """Run the least-used queries; new playlists into `pl`."""
    with _lock:
        qs = [r[0] for r in con.execute(
            "select q.query from q left join (select query, count(*) n, sum(coalesce(passed,0)) ok, "
            "avg(coalesce(yield,0)) y from pl where sampled>0 group by query) s on s.query=q.query "
            "where not (coalesce(s.n,0)>=8 and coalesce(s.ok,0)=0) "          # dead: 8+ playlists, nothing usable
            "order by q.runs>0, coalesce(s.y,0) desc, q.runs, coalesce(q.last_run,'') limit ?",  # new first, then best
            (QUERIES_PER_CYCLE,))]
    new = 0
    for query in qs:
        try:
            hits = ytsearch.playlists(query, 20)
        except Exception as e:
            log(f"search '{query}' failed: {str(e)[:60]}"); hits = []
        rows, links = [], []
        for rank, h in enumerate(hits):
            pid = str(h.get("browseId") or "")
            pid = pid[2:] if pid.startswith("VL") else pid
            if pid:
                rows.append((pid, h.get("title"), h.get("author"), query))
                links.append((query, pid, rank, h.get("title")))
        with _lock:
            con.executemany("insert or ignore into q_pl values(?,?,?,?,datetime('now'))", links)
            before = con.execute("select count(*) from pl").fetchone()[0]
            con.executemany("insert or ignore into pl(id,title,author,query,seen_at) values(?,?,?,?,datetime('now'))", rows)
            got = con.execute("select count(*) from pl").fetchone()[0] - before
            con.execute("update q set runs=runs+1, found=found+?, last_run=datetime('now') where query=?", (got, query))
            con.commit()
        new += got
    return {"queries": len(qs), "new_playlists": new}


# Only playlists whose NAME promises instrumental / driving electronic music are opened (2026-10-23: the "wave" through
# an aggregator author led into country hit charts — Punjabi, Turkish, J-pop… — one minute wasted on each).
WANT_TITLE = re.compile(r"\b(instrumental\w*|no vocals?|without vocals|without words|без слов|без слів|без вокала|"
                        r"beats|techno|electronic|electro|edm|house music|tech house|trance|dnb|drum ?(and|&|n) ?bass|"
                        r"jungle|dubstep|bass music|synth\w*|darksynth|retrowave|outrun|cyberpunk|cyber|phonk|midtempo|"
                        r"breakbeat|industrial|idm|ost|soundtracks?|game music|gaming music|video game|coding|"
                        r"programming|hacker|hacking|deep work|техно|электрон\w*|електрон\w*|програм\w*)\b", re.I)
BAD_TITLE = re.compile(r"\b(songs?|hits|top ?\d+|all time|[5-9]0s|20[01]0s|greatest|classics?|best of|charts?|trending|"
                       r"viral|karaoke|lyrics|песни|пісні|хиты|хіти|rap|hip ?hop|r&b|pop|rock|metal|country|latin|kpop|k-pop)\b", re.I)


def remember_tracks(con, pid, ts):
    with _lock:
        con.executemany("insert or ignore into pl_tr values(?,?,?,?,?)",
                        [(pid, t["videoId"], i, t.get("title"), names(t)) for i, t in enumerate(ts) if t.get("videoId")])
        con.commit()


def sample_playlists(con, y, target_pid):
    """Sample unsampled playlists: SAMPLE_N tracks spread over the list -> yield."""
    with _lock:
        todo = con.execute("select id, title from pl where sampled is null and id<>? "
                           "order by (query like 'related:%' or query like 'author:%') desc, seen_at limit ?",
                           (target_pid, NEW_PLAYLISTS_PER_CYCLE)).fetchall()
    done = 0
    for pid, title in todo:
        if False and not playlist_title_ok(title):  # The owner 2026-10-24: search anywhere; only track rules decide
            with _lock:
                con.execute("update pl set sampled=0, passed=0, yield=0 where id=?", (pid,)); con.commit()
            continue
        try:
            p = retry(y.get_playlist, pid, limit=400)
        except Exception:
            with _lock:
                con.execute("update pl set sampled=0, passed=0, yield=0 where id=?", (pid,)); con.commit()
            continue
        ts = [t for t in p.get("tracks") or [] if t.get("videoId")]
        remember_tracks(con, pid, ts)
        step = max(1, len(ts) // SAMPLE_N)
        pick = ts[::step][:SAMPLE_N]
        with ThreadPoolExecutor(WORKERS) as ex:
            res = list(ex.map(lambda t: verdict(con, t, title or "")[0], pick))
        ok = sum(1 for v in res if v == "ok")
        author = p.get("author") or {}
        with _lock:
            con.execute("update pl set n=?, sampled=?, passed=?, yield=?, author_id=? where id=?",
                        (len(ts), len(pick), ok, ok / max(1, len(pick)), author.get("id") if isinstance(author, dict)
                         else None, pid))
            con.commit()
        done += 1
        log(f"sample {ok}/{len(pick)}  {title}")
        if ok / max(1, len(pick)) >= HARVEST_MIN_YIELD:  # catch the wave: follow a good playlist's neighbours
            try:
                rel = retry(anon().get_playlist, pid, limit=1, related=True).get("related") or []
            except Exception:
                rel = []
            rows = [(r["playlistId"], r.get("title"), None, f"related:{pid}") for r in rel
                    if str(r.get("playlistId") or "").startswith("PL")]  # user playlists only
            with _lock:
                con.executemany("insert or ignore into pl(id,title,author,query,seen_at) values(?,?,?,?,datetime('now'))", rows)
                con.commit()
            if rows:
                log(f"wave: +{len(rows)} related playlists of «{title}»")
    return done


def harvest_playlists(con, y, target_pid):
    """Best sampled playlists (yield + feedback) -> every track checked -> pool with src_pl."""
    feedback_to_playlists(con)
    with _lock:
        rows = con.execute("select id, title, yield, kept, skipped, liked, priority from pl where harvested=0 "
                           "and (yield>=? or priority=1) and id<>? and substr(id,1,8)<>'_author_'",
                           (HARVEST_MIN_YIELD, target_pid)).fetchall()
    rows.sort(key=lambda r: (-(r[6] or 0), -pl_score(r[2:6])))
    added = 0
    for pid, title, *_ in rows[:HARVEST_PER_CYCLE]:
        log(f"harvest: {title}")
        try:
            ts = [t for t in retry(y.get_playlist, pid, limit=400).get("tracks") or [] if t.get("videoId")]
        except Exception:
            ts = []
        remember_tracks(con, pid, ts)
        with ThreadPoolExecutor(WORKERS) as ex:
            res = list(ex.map(lambda t: (t, *verdict(con, t, title or "")), ts))
        good = [t for t, v, _ in res if v == "ok"]
        # year/lyrics/singer passed, only the audio was not available now: the worker listens again later
        later = [t for t, v, why in res if v == "unknown" and "audio" in why]
        pool_table(con)
        with _lock:
            con.executemany("insert or ignore into pool(videoId,title,artists,added_at,source,src_pl) "
                            "values(?,?,?,datetime('now'),?,?)",
                            [(t["videoId"], t.get("title"), names(t), f"playlist «{title}»", pid) for t in good + later])
            con.execute("update pl set harvested=1, kept=? where id=?", (len(good), pid))
            con.commit()
        added += len(good)
        log(f"harvest {len(good)}/{len(ts)} (+{len(later)} to re-listen)  {title}")
    return added


def grow_queries(con):
    """New queries from what works: frequent words in titles of high-yield playlists + artists of pool tracks."""
    import collections
    with _lock:
        titles = [r[0] for r in con.execute("select title from pl where yield>=? order by yield desc limit 60",
                                            (HARVEST_MIN_YIELD,))]
        arts = [r[0] for r in con.execute("select artists from pool where artists<>'' order by added_at desc limit 300")]
    words = collections.Counter()
    for t in titles:
        for w in re.findall(r"[\w'-]{3,}", (t or "").lower()):
            if w not in STOP and not w.isdigit():
                words[w] += 1
    new = [f"{w} music" for w, n in words.most_common(15) if n >= 2]
    # how users name good playlists is itself the best query (The owner: queries must evolve)
    new += [re.sub(r"\s+", " ", re.sub(r"[^\w\s'&-]", " ", t)).strip()[:60] for t in titles[:20]]
    new += [a.split(",")[0].strip() for a, _ in collections.Counter(arts).most_common(15)]
    new = [x for x in new if x]  # any query is allowed (2026-10-24)
    with _lock:
        before = con.execute("select count(*) from q").fetchone()[0]
        con.executemany("insert or ignore into q(query, origin) values(?, 'generated')", [(x,) for x in new if x])
        con.commit()
        return con.execute("select count(*) from q").fetchone()[0] - before


def expand_authors(con, y):
    """Other playlists of authors whose playlists had a good yield."""
    with _lock:
        authors = [r[0] for r in con.execute("select distinct author_id from pl where yield>=? and author_id is not null "
                                             "and author_id not in (select coalesce(author_id,'') from pl where "
                                             "query='author:'||author_id) limit 10", (HARVEST_MIN_YIELD,))]
    added = 0
    for aid in authors:
        try:
            u = retry(y.get_user, aid)
            items = ((u.get("playlists") or {}).get("results") or [])
        except Exception:
            items = []
        rows = [(i["playlistId"], i.get("title"), None, f"author:{aid}") for i in items if i.get("playlistId")]
        rows.append((f"_author_{aid}", "(author expanded)", None, f"author:{aid}"))  # marks the author as done
        with _lock:
            before = con.execute("select count(*) from pl").fetchone()[0]
            con.executemany("insert or ignore into pl(id,title,author,query,seen_at) values(?,?,?,?,datetime('now'))", rows)
            con.execute("update pl set sampled=0, yield=0, author_id=? where id=?", (aid, f"_author_{aid}"))
            added += con.execute("select count(*) from pl").fetchone()[0] - before - 1
            con.commit()
    return added



WORKLIKE = re.compile(r"work|coding|code|programm|study|focus|concentrat|productiv|background|работ|програм|фокус|концентр|роботи", re.I)


def playlist_title_ok(title):
    """Open a playlist only if its name promises our music. An explicit "instrumental / no vocals" outweighs
    words like "songs" or "hits" (e.g. "TikTok Instrumental Music 2026 – Best TikTok Instrumentals Song")."""
    t = title or ""
    if CALM_TITLE.search(t) or not WANT_TITLE.search(t):
        return False
    return bool(NO_VOCALS_TITLE.search(t)) or not BAD_TITLE.search(t)



NAME = "user_playlists"


def step(con):
    pub, target = music.anon(), music.target()
    music.pool_table(con)
    disc_tables(con)
    with music._lock:
        before = con.execute("select count(*) from pool").fetchone()[0]
    r = {"liked_boost": boost_from_likes(con), "found": find_playlists(con, pub),
         "authors": expand_authors(con, pub), "sampled": sample_playlists(con, pub, target),
         "new_in_pool": harvest_playlists(con, pub, target), "new_queries": grow_queries(con)}
    with music._lock:  # tag what harvest added with this source (harvest writes "playlist «…»")
        con.execute("update pool set source='user_playlists: '||source where source like 'playlist «%'")
        con.commit()
        after = con.execute("select count(*) from pool").fetchone()[0]
    return {"step": r, "pool": {"candidates": 0, "passed": after - before}}
