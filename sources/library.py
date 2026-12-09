# -*- coding: utf-8 -*-
"""Source: his own library as a map of taste — artists of his YT likes and of his own playlists (Blue Stahli,
Zardonic, Celldweller, Heilung, Wardruna, Circle of Dust…). For each artist (one per step): their own releases from
2022 on, then the same for their related artists. The tracks of his library are never added themselves."""
import music
from .common import to_pool

NAME = "library"
RELATED, RELEASES = 5, 4


def _artists(con):
    y = music.api()
    names = {}
    try:
        for t in y.get_liked_songs(limit=2000).get("tracks") or []:
            for a in t.get("artists") or []:
                if a.get("id"):
                    names[a["id"]] = a.get("name")
    except Exception:
        pass
    try:
        for p in y.get_library_playlists(limit=100):
            if p.get("title") in music.OWN_PLAYLISTS_SKIP or p.get("playlistId") in ("LM", music.target()):
                continue
            for t in music.retry(y.get_playlist, p["playlistId"], limit=500).get("tracks") or []:
                for a in t.get("artists") or []:
                    if a.get("id"):
                        names[a["id"]] = a.get("name")
    except Exception:
        pass
    return names


def _recent_tracks(aid):
    art = music.retry(music.anon().get_artist, aid)
    rels = [r for k in ("singles", "albums") for r in ((art.get(k) or {}).get("results") or [])
            if str(r.get("year") or "").isdigit() and int(r["year"]) >= music.MODERN_FROM]
    tracks = []
    for r in rels[:RELEASES]:
        try:
            alb = music.retry(music.anon().get_album, r["browseId"])
            yr = int(alb["year"]) if str(alb.get("year") or "").isdigit() else None
            tracks += [dict(t, album={"id": r["browseId"], "name": alb.get("title")}, album_year=yr)
                       for t in alb.get("tracks") or []]
        except Exception:
            pass
    related = [x for x in ((art.get("related") or {}).get("results") or []) if x.get("browseId")][:RELATED]
    return tracks, related


def step(con):
    with music._lock:
        con.execute("create table if not exists lib_artists(artist_id text primary key, name text, done_at text)")
        con.commit()
        known = {r[0] for r in con.execute("select artist_id from lib_artists")}
    new = {k: v for k, v in _artists(con).items() if k not in known}
    with music._lock:
        con.executemany("insert or ignore into lib_artists values(?,?,null)", list(new.items()))
        con.commit()
        row = con.execute("select artist_id, name from lib_artists where done_at is null limit 1").fetchone()
    if not row:
        return {}
    aid, name = row
    res = {}
    try:
        tracks, related = _recent_tracks(aid)
        res[name] = to_pool(con, tracks, NAME, f"{name} (from his library)")
        for ra in related:
            try:
                rt, _ = _recent_tracks(ra["browseId"])
                res[ra.get("title")] = to_pool(con, rt, NAME, f"{ra.get('title')} (related to {name})")
            except Exception:
                pass
    except Exception as e:
        music.log(f"library: {name}: {str(e)[:60]}")
    with music._lock:
        con.execute("update lib_artists set done_at=datetime('now') where artist_id=?", (aid,))
        con.commit()
    return res
