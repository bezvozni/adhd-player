# -*- coding: utf-8 -*-
"""Source: YouTube Music "New releases" (explore): fresh albums and singles (2022+ by definition, still checked).
Logged-in client, so the selection follows his account region/language."""
import music
from .common import to_pool

NAME = "new_releases"


def step(con):
    y = music.api()
    e = music.retry(y.get_explore)
    with music._lock:
        con.execute("create table if not exists rec_seen(id text primary key, at text)")
        seen = {r[0] for r in con.execute("select id from rec_seen")}
    res = {}
    for a in (e.get("new_releases") or [])[:24]:
        bid = a.get("browseId")
        if not bid or bid in seen:
            continue
        try:
            alb = music.retry(y.get_album, bid)
            yr = int(alb["year"]) if str(alb.get("year") or "").isdigit() else None
            ts = [dict(t, album={"id": bid, "name": alb.get("title")}, album_year=yr) for t in alb.get("tracks") or []]
            res[a.get("title", "?")[:60]] = to_pool(con, ts, NAME, a.get("title", "?"))
        except Exception as ex:
            music.log(f"new_releases: {a.get('title')}: {str(ex)[:60]}")
        with music._lock:
            con.execute("insert or replace into rec_seen values(?, datetime('now'))", (bid,))
            con.commit()
    return res
