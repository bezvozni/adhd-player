# -*- coding: utf-8 -*-
"""The ONE place that talks to YouTube Music search (2026-10-24: search is a module of its own, used
by the user-playlist search, the modernity rules and everything else).

  songs(query, n)            — songs (official tracks) for a query; also the base of the search_tracks source
  playlists(query, n)        — community (user) playlists for a query            -> sources/user_playlists
  videos(query, n)           — videos (music videos, live footage, uploads)      -> track_media (clip, live)
  artist_id(name)            — channel id of an artist by exact name             -> rules/evidence.artist_id, singer checks
  versions(artist, title, n) — the same title by this artist across albums       -> rules/modernity (earlier releases)
  title_elsewhere(title, n)  — the same title by anyone                          -> rules/modernity (covers)
  resolve(artist, title)     — one song for "artist — title"                      -> YouTube twins (sources/foreign,
                                                                                   sources/tiktok, local_audio), seeds
search_tracks, user_playlists and seeds get no source turns now (sources/__init__.py).

Logged-out client (public data; no account load), retries, a small gap between calls, and a cache in table
search_cache (results kept SEARCH_TTL_H hours) so the same query is not repeated by different modules.
"""
import json, threading, time

import music

SEARCH_TTL_H, MIN_GAP_S = 72, 0.3
_gap_lock, _last = threading.Lock(), [0.0]


def _cache(con):
    con.execute("create table if not exists search_cache(key text primary key, result text, at real)")


def _search(query, kind, n):
    con = music.db()
    _cache(con)
    key = f"{kind}|{n}|{query.strip().lower()}"
    with music._lock:
        r = con.execute("select result, at from search_cache where key=?", (key,)).fetchone()
    if r and time.time() - r[1] < SEARCH_TTL_H * 3600:
        return json.loads(r[0])
    with _gap_lock:  # be gentle with YouTube: one call at a time, a short gap
        wait = MIN_GAP_S - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
    res = music.retry(music.anon().search, query, filter=kind, limit=n)[:n]
    with music._lock:
        con.execute("insert or replace into search_cache values(?,?,?)", (key, json.dumps(res, ensure_ascii=False), time.time()))
        con.commit()
    return res


def songs(query, n=20):
    return _search(query, "songs", n)


def playlists(query, n=20):
    return _search(query, "community_playlists", n)


def videos(query, n=20):
    return _search(query, "videos", n)


def artist_id(name):
    hits = _search(name, "artists", 3)
    return next((h.get("browseId") for h in hits if (h.get("artist") or "").lower() == (name or "").lower()), None)


def versions(artist, title, n=20):
    return songs(f"{artist} {title}", n)


def title_elsewhere(title, n=10):
    return songs(title, n)


def resolve(artist, title):
    hits = songs(f"{artist} {title}", 5)
    low = (title or "").lower()
    return next((h for h in hits if low in (h.get("title") or "").lower()), hits[0] if hits else None)
