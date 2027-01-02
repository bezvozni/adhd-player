"""Bounded provider feeds, distinct from text search; eight candidates per step.

Each job visits one page/playlist/artist/seed. Cursors survive restarts. Missing
capabilities cool down instead of retrying in a tight loop. No account writes.
"""
from dataclasses import dataclass
import re
import time

import catalog
import music
import sc
import source_graph
import spotify
from platforms import soundcloud as sc_facts, spotify as sp_facts
from . import common, foreign

LIMIT = 8


def _get(con, key, default="0"):
    with music._lock:
        con.execute("create table if not exists feed_state(k text primary key,v text)")
        row = con.execute("select v from feed_state where k=?", (key,)).fetchone()
    return row[0] if row else default


def _put(con, key, value):
    with music._lock:
        con.execute("insert or replace into feed_state(k,v) values(?,?)", (key, str(value)))
        con.commit()


def _turn(con, key):
    n = int(_get(con, key))
    _put(con, key, n + 1)
    return n


def _page(con, key, fetch, limit=LIMIT):
    offset = int(_get(con, key))
    data = fetch(offset)
    items = (data.get("items") or [])[:limit]
    _put(con, key, offset + len(items) if data.get("next") and items else 0)
    return items


def _seeds(con, platform):
    """Local likes and completed full-duration events; map foreign IDs to twins."""
    with music._lock:
        rows = con.execute("""select videoId from liked order by at desc limit 100""").fetchall()
        rows += con.execute("""select videoId from plays where outcome='done'
            and length_s>0 and heard_s>=length_s-.25 order by id desc limit 100""").fetchall()
        twins = dict(con.execute("select videoId,yt_twin from tracks where yt_twin is not null")) if platform == 'youtube' else {}
    out = []
    for (vid,) in rows:
        seed = (twins.get(vid) or vid) if platform == 'youtube' else vid
        valid = (isinstance(seed, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{11}", seed))) if platform == 'youtube' else str(seed).startswith('sc:')
        if valid and seed not in out:
            out.append(seed)
    return out


def _deliver(con, job, key, title, tracks, kind=None):
    with music._lock:
        sid = source_graph.register(con, job.platform, kind or job.kind, str(key), title)
        con.commit()
    unique = {}
    field = 'videoId' if job.platform == 'youtube' else 'id'
    for t in tracks:
        if isinstance(t, dict) and t.get(field) and (job.platform != 'spotify' or t.get('type', 'track') == 'track'):
            unique.setdefault(t[field], t)
    tracks = list(unique.values())
    with music._lock:
        catalog.capture_page(con, job.platform, tracks, sid)
        con.commit()
    tracks = tracks[:LIMIT]
    if job.platform == 'youtube':
        result = common.to_pool(con, tracks, job.NAME, title, source_id=sid)
    else:
        facts = sc_facts if job.platform == 'soundcloud' else sp_facts
        result = foreign.to_pool(con, [facts.facts(t) for t in tracks], job.NAME, title, source_id=sid)
    return {'feed': dict(result, source_id=sid, platform=job.platform,
                         kind=kind or job.kind, key=str(key))}


def _sp_recommendations(con, job):
    seeds = spotify.get('me/top/tracks', limit=5).get('items') or []
    ids = [str(t['id']) for t in seeds if t.get('id')][:5]
    if not ids:
        return {'skipped': 'Spotify: no recommendation seeds available'}
    data = spotify.get('recommendations', seed_tracks=','.join(ids), limit=LIMIT)
    return _deliver(con, job, ','.join(ids), 'Spotify: рекомендации', data.get('tracks') or [])


def _sp_saved(con, job):
    rows = _page(con, job.NAME + ':tracks', lambda off: spotify.get('me/tracks', limit=LIMIT, offset=off))
    return _deliver(con, job, 'me', 'Spotify: сохранённые треки', [x.get('track') or x.get('item') for x in rows])


def _sp_playlists(con, job):
    lists = [p for p in _page(con, job.NAME + ':lists', lambda off: spotify.get('me/playlists', limit=1, offset=off), limit=1) if p]
    if not lists:
        return {'skipped': 'Spotify: нет плейлистов на этой странице'}
    p = lists[0]
    rows = _page(con, job.NAME + ':' + p['id'], lambda off: spotify.get(
        'playlists/' + p['id'] + '/items', limit=LIMIT, offset=off))
    # Current Web API responses use item; older envelopes use track.
    tracks = [x.get('item') or x.get('track') for x in rows if isinstance(x, dict) and not x.get('is_local')]
    return _deliver(con, job, p['id'], 'Spotify: плейлист ' + (p.get('name') or p['id']), tracks)


# What Spotify's time ranges cover, as the track card names them (#559): about 4 weeks, 6 months and a year.
TOP_SPANS = {'short_term': 'за месяц', 'medium_term': 'за полгода', 'long_term': 'за год'}


def _sp_top_tracks(con, job):
    ranges = ('short_term', 'medium_term', 'long_term')
    time_range = ranges[_turn(con, job.NAME + ':range') % len(ranges)]
    rows = _page(con, f'{job.NAME}:{time_range}',
                 lambda off: spotify.get('me/top/tracks', limit=LIMIT, offset=off, time_range=time_range))
    span = TOP_SPANS[time_range]
    if not rows:
        return {'skipped': f'Spotify: нет топ треков {span}'}
    return _deliver(con, job, f'me:{time_range}', f'Spotify: топ треков {span}', rows)


def _sp_recent(con, job):
    before = _get(con, job.NAME + ':before', '')
    params = {'limit': LIMIT, **({'before': before} if before else {})}
    data = spotify.get('me/player/recently-played', **params)
    rows = data.get('items') or []
    nxt = ((data.get('cursors') or {}).get('before') or '') if rows else ''
    _put(con, job.NAME + ':before', nxt if nxt and nxt != before else '')
    tracks = [x.get('track') or x.get('item') for x in rows if isinstance(x, dict)]
    if not tracks:
        return {'skipped': 'Spotify: история прослушиваний пуста'}
    return _deliver(con, job, 'me', 'Spotify: недавние треки', tracks)


def _sp_playlist_queries(con):
    from .search_tracks import start_queries
    queries = []
    with music._lock:
        for sql in (
            "select distinct artists from liked where artists is not null and artists<>'' order by at desc limit 15",
            "select distinct artists from plays where outcome='done' and artists is not null and artists<>'' order by id desc limit 15",
        ):
            try:
                for (artists,) in con.execute(sql).fetchall():
                    first = artists.split(',')[0].strip()
                    if first and first not in queries:
                        queries.append(first)
            except Exception:
                pass
    for q in start_queries():
        clean = re.sub(r'\b20\d\d\b', '', q).strip()
        if clean and clean not in queries:
            queries.append(clean)
    return queries or ['electronic instrumental', 'drum and bass', 'techno']


def _sp_public_playlists(con, job):
    """Discover tracks from public Spotify playlists via search (dev-mode limit<=10) + /items (M68)."""
    queries = _sp_playlist_queries(con)
    query = queries[_turn(con, job.NAME + ':query') % len(queries)]
    data = spotify.get('search', q=query, type='playlist', limit=10)
    playlists = [p for p in ((data.get('playlists') or {}).get('items') or []) if isinstance(p, dict) and p.get('id')]
    if not playlists:
        return {'skipped': f'Spotify: публичные плейлисты не найдены ({query})'}
    p = playlists[_turn(con, job.NAME + ':pick:' + query) % len(playlists)]
    rows = _page(con, job.NAME + ':' + p['id'],
                 lambda off: spotify.get('playlists/' + p['id'] + '/items', limit=LIMIT, offset=off))
    tracks = [x.get('item') or x.get('track') for x in rows if isinstance(x, dict) and not x.get('is_local')]
    if not tracks:
        return {'skipped': 'Spotify: пустой публичный плейлист'}
    return _deliver(con, job, p['id'], 'Spotify: плейлист ' + (p.get('name') or p['id']), tracks)


def _sp_artists(con, job):
    followed = _turn(con, job.NAME + ':channel') % 2
    if followed:
        after = _get(con, job.NAME + ':after', '')
        data = spotify.get('me/following', type='artist', limit=1, **({'after': after} if after else {})).get('artists') or {}
        rows = data.get('items') or []
        after = ((data.get('cursors') or {}).get('after') or '') if data.get('next') else ''
        _put(con, job.NAME + ':after', after)
    else:
        rows = _page(con, job.NAME + ':top', lambda off: spotify.get('me/top/artists', limit=1, offset=off), limit=1)
    if not rows:
        return {'skipped': 'Spotify: нет исполнителей в выбранной библиотеке'}
    artist = rows[0]
    albums = _page(con, job.NAME + ':albums:' + artist['id'], lambda off: spotify.get(
        'artists/' + artist['id'] + '/albums', limit=1, offset=off, include_groups='album,single'), limit=1)
    if not albums:
        return {'skipped': 'Spotify: нет релизов исполнителя'}
    album = albums[0]
    tracks = _page(con, job.NAME + ':album:' + album['id'], lambda off: spotify.get(
        'albums/' + album['id'] + '/tracks', limit=LIMIT, offset=off))
    tracks = [dict(t, album=album) for t in tracks]
    return _deliver(con, job, artist['id'], 'Spotify: каталог ' + (artist.get('name') or artist['id']), tracks)


def _sc_related(con, job):
    seeds = _seeds(con, 'soundcloud')
    if not seeds:
        return {'skipped': 'SoundCloud: нужны лайк или полное прослушивание'}
    seed = seeds[_turn(con, job.NAME + ':seed') % len(seeds)]
    tracks = [t for t in sc.related(seed[3:], n=LIMIT + 1) if str(t.get('id')) != seed[3:]]
    return _deliver(con, job, seed, 'SoundCloud: похожие на ' + seed, tracks)


def _sc_playlists(con, job):
    offset = int(_get(con, job.NAME + ':own'))
    data = sc.call('users/' + str(sc.me()['id']) + '/playlists', limit=1, offset=offset)
    rows = data.get('collection') or []
    _put(con, job.NAME + ':own', offset + len(rows) if rows and data.get('next_href') else 0)
    if not rows:
        queries = ('instrumental techno', 'liquid drum and bass', 'darksynth')
        query = queries[_turn(con, job.NAME + ':query') % len(queries)]
        key = job.NAME + ':search:' + query
        off = int(_get(con, key))
        data = sc.call('search/playlists', q=query, limit=1, offset=off)
        rows = data.get('collection') or []
        _put(con, key, off + len(rows) if rows and data.get('next_href') else 0)
    if not rows:
        return {'skipped': 'SoundCloud: плейлисты не найдены'}
    p = sc.call('playlists/' + str(rows[0]['id']))
    key = job.NAME + ':playlist:' + str(p['id'])
    start = int(_get(con, key))
    entries = (p.get('tracks') or [])[start:start + LIMIT]
    _put(con, key, start + len(entries) if start + len(entries) < len(p.get('tracks') or []) else 0)
    # Playlist responses contain ID-only stubs beyond their first tracks.
    ids = [str(x['id']) for x in entries if x.get('id')]
    tracks = sc.call('tracks', ids=','.join(ids)) if ids else []
    return _deliver(con, job, p['id'], 'SoundCloud: плейлист ' + (p.get('title') or str(p['id'])), tracks)


def _yt_home(con, job):
    y = music.api()
    shelves = y.get_home(limit=20)
    if not shelves:
        return {'skipped': 'YouTube Music: главная пуста'}
    shelf = shelves[_turn(con, job.NAME + ':shelf') % len(shelves)]
    title = shelf.get('title') or 'Главная'
    contents = [x for x in shelf.get('contents') or [] if isinstance(x, dict)]
    songs = [x for x in contents if x.get('videoId')]
    lists = [x for x in contents if x.get('playlistId')]
    use_songs = songs and (not lists or _turn(con, job.NAME + ':channel:' + title) % 2 == 0)
    if use_songs:
        start = int(_get(con, job.NAME + ':songs:' + title))
        part = songs[start:start + LIMIT]
        _put(con, job.NAME + ':songs:' + title, start + len(part) if start + len(part) < len(songs) else 0)
        return _deliver(con, job, 'shelf:' + title, 'YouTube Music: ' + title, part)
    lists = [x for x in contents if x.get('playlistId')]
    if not lists:
        return {'skipped': 'YouTube Music: полка без треков или плейлистов'}
    p = lists[_turn(con, job.NAME + ':lists:' + title) % len(lists)]
    pid = p['playlistId']
    data = y.get_watch_playlist(playlistId=pid, limit=100) if pid.startswith('RD') else y.get_playlist(pid, limit=100)
    tracks = data.get('tracks') or []
    key = job.NAME + ':playlist-tracks:' + pid
    start = int(_get(con, key))
    part = tracks[start:start + LIMIT]
    _put(con, key, start + len(part) if start + len(part) < len(tracks) else 0)
    return _deliver(con, job, pid, 'YouTube Music: ' + title + ' / ' + (p.get('title') or pid), part)


def _yt_radio(con, job):
    seeds = _seeds(con, 'youtube')
    if not seeds:
        return {'skipped': 'YouTube Music: нужен известный YouTube-трек или точный twin'}
    seed = seeds[_turn(con, job.NAME + ':seed') % len(seeds)]
    data = music.api().get_watch_playlist(videoId=seed, radio=True, limit=LIMIT + 1)
    tracks = [t for t in data.get('tracks') or [] if t.get('videoId') != seed]
    return _deliver(con, job, seed, 'YouTube Music: радио ' + seed, tracks)


@dataclass(frozen=True)
class Job:
    NAME: str
    platform: str
    kind: str
    run: object

    def step(self, con):
        until = float(_get(con, self.NAME + ':cooldown'))
        if until > time.time():
            return {'skipped': 'HTTP ' + _get(con, self.NAME + ':status', '?') + ': источник временно недоступен'}
        try:
            return self.run(con, self)
        except Exception as e:
            # HTTPError, or a provider refusal that carries its HTTP status (sc.SoundCloudChallenge is 403).
            code = getattr(e, 'code', None)
            if isinstance(code, int):
                retry = (getattr(e, 'headers', None) or {}).get("Retry-After", "")
                delay = int(retry) if code == 429 and retry.isdecimal() else 3600 if code in (401,403,404) else 300
                _put(con, self.NAME + ':status', code)
                _put(con, self.NAME + ':cooldown', time.time() + delay)
                return {'skipped': 'HTTP ' + str(code) + ': возможность платформы недоступна'}
            # Never expose request URLs/authorization or immediately retry.
            _put(con, self.NAME + ':status', type(e).__name__)
            _put(con, self.NAME + ':cooldown', time.time() + 60)
            return {'skipped': type(e).__name__ + ': ошибка чтения источника'}


JOBS = [Job('soundcloud_related', 'soundcloud', 'related', _sc_related),
        Job('soundcloud_playlists', 'soundcloud', 'playlist', _sc_playlists),
        Job('spotify_recommendations', 'spotify', 'recommendations', _sp_recommendations),
        Job('spotify_saved', 'spotify', 'saved', _sp_saved),
        Job('spotify_top_tracks', 'spotify', 'top', _sp_top_tracks),
        Job('spotify_recently_played', 'spotify', 'history', _sp_recent),
        Job('spotify_playlists', 'spotify', 'playlist', _sp_playlists),
        Job('spotify_public_playlists', 'spotify', 'playlist', _sp_public_playlists),
        Job('spotify_artist_catalog', 'spotify', 'artist', _sp_artists),
        Job('youtube_home', 'youtube', 'home', _yt_home),
        Job('youtube_radio', 'youtube', 'radio', _yt_radio)]
