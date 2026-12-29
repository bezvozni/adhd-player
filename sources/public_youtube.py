# -*- coding: utf-8 -*-
"""M09: seed the catalog from what YouTube Music shows WITHOUT any personal sign-in.

A fresh installation (or a guest) has no account. ytmusicapi works anonymously for public surfaces, so this
source rotates through them, one bounded portion per step:
    charts     get_charts(): top songs / trending of the configured country
    moods      get_mood_categories() -> get_mood_playlists(params) -> one public playlist
    releases   get_explore(): new albums and singles -> one album
Candidates go through the same rules (music.verdict) and land in the pool tagged "youtube_public: …".
No cookies, no account, no personal history are used or created. Requires only network access to YouTube Music.

Which sources need what (recorded for M09):
    YouTube Music public surfaces    nothing (anonymous)                  this module
    YouTube Music home / mixes       the listener's YouTube Music sign-in recommendations, youtube_home
    Spotify search / recommendations Spotify app credentials (client id) + user sign-in for saved/playlists
    SoundCloud search                a SoundCloud client id (app credential)
    TikTok For You                   the listener's TikTok session (opt-in since M66)
"""
import os
import threading

import catalog
import music
import source_graph
from .common import to_pool

NAME = "youtube_public"
platform, kind = 'youtube', 'public'
SURFACES = ('charts', 'moods', 'releases')
COUNTRY = os.environ.get('MUSIC_CHARTS_COUNTRY', 'ZZ')   # ZZ = global charts
_local = threading.local()


def anonymous():
    """Per-thread YouTube Music client with no authentication at all."""
    if not hasattr(_local, 'y'):
        from ytmusicapi import YTMusic
        _local.y = YTMusic()
    return _local.y


def _state(con):
    with music._lock:
        con.execute("create table if not exists feed_state(k text primary key,v text)")
        con.execute("create table if not exists rec_seen(id text primary key, at text)")


def _turn(con, key):
    with music._lock:
        row = con.execute("select v from feed_state where k=?", (key,)).fetchone()
        n = int(row[0]) if row and str(row[0]).isdigit() else 0
        con.execute("insert or replace into feed_state(k,v) values(?,?)", (key, str(n + 1)))
        con.commit()
    return n


def _unseen(con, ids):
    with music._lock:
        seen = {r[0] for r in con.execute("select id from rec_seen")}
    return [i for i in ids if i and i not in seen]


def _mark(con, item_id):
    with music._lock:
        con.execute("insert or replace into rec_seen values(?, datetime('now'))", (item_id,))
        con.commit()


def _pool(con, tracks, detail):
    """Pool one portion under this job's own source: platform 'youtube', kind 'public', one key per surface.
    sources.choose learns a job from the sources of its platform and kind, so likes and full plays of these
    tracks count for youtube_public. Without source_id, to_pool would register kind 'youtube_public'."""
    page = {}
    for t in tracks:
        if t.get('videoId'):
            page.setdefault(t['videoId'], t)
    with music._lock:
        sid = source_graph.register(con, platform, kind, detail, detail)
        catalog.capture_page(con, platform, [t for t in page.values() if ':' not in t['videoId']], sid)
        con.commit()
    return to_pool(con, tracks, NAME, detail, source_id=sid)


def _charts(con, y):
    charts = music.retry(y.get_charts, COUNTRY) or {}
    songs = (charts.get('songs') or {}).get('items') or []
    videos = (charts.get('videos') or {}).get('items') or []
    tracks = [t for t in songs + videos if t.get('videoId')]
    return {'charts ' + COUNTRY: _pool(con, tracks, 'charts ' + COUNTRY)} if tracks else {}


def _moods(con, y):
    categories = music.retry(y.get_mood_categories) or {}
    params = [(group, c.get('title'), c.get('params')) for group, items in categories.items() for c in items or []]
    params = [p for p in params if p[2]]
    if not params:
        return {}
    group, title, param = params[_turn(con, NAME + ':mood') % len(params)]
    playlists = music.retry(y.get_mood_playlists, param) or []
    for p in _unseen(con, [pl.get('playlistId') for pl in playlists])[:1]:
        tracks = (music.retry(y.get_playlist, p, limit=100) or {}).get('tracks') or []
        _mark(con, p)
        return {f'{group} · {title}': _pool(con, tracks, f'mood {title}')}
    return {}


def _releases(con, y):
    explore = music.retry(y.get_explore) or {}
    albums = explore.get('new_releases') or []
    for bid in _unseen(con, [a.get('browseId') for a in albums])[:1]:
        album = music.retry(y.get_album, bid) or {}
        year = int(album['year']) if str(album.get('year') or '').isdigit() else None
        tracks = [dict(t, album={'id': bid, 'name': album.get('title')}, album_year=year) for t in album.get('tracks') or []]
        _mark(con, bid)
        return {'release ' + str(album.get('title') or bid)[:60]: _pool(con, tracks, 'new release')}
    return {}


def step(con):
    _state(con)
    surface = SURFACES[_turn(con, NAME + ':surface') % len(SURFACES)]
    try:
        return {surface: {'anonymous': True}, **{'charts': _charts, 'moods': _moods, 'releases': _releases}[surface](con, anonymous())}
    except Exception as e:
        music.log(f'{NAME}: {surface}: {type(e).__name__}')
        return {'skipped': type(e).__name__ + ': публичный раздел YouTube Music недоступен'}
