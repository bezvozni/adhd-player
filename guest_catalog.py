"""Local audition catalogue of downloaded provider tracks. No listener profile is involved."""
from contextlib import closing
from itertools import zip_longest
import json
import math
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qs, quote, urlsplit

import catalog
import drive_audio
import highlights
import intro
import jev_mood
import local_audio
import music


def _recording_provider(url):
    try:
        link = urlsplit(url or '')
        host = link.hostname or ''
        if link.scheme != 'https' or link.username or link.password or link.fragment:
            return None
        params = parse_qs(link.query, keep_blank_values=True)
    except ValueError:
        return None
    if host in {'youtube.com', 'www.youtube.com', 'music.youtube.com'} and link.path == '/watch':
        if params.keys() <= {'v', 't', 'si'} and re.fullmatch(r'[\w-]{11}', params.get('v', [''])[0], re.ASCII):
            return 'youtube'
    if host == 'youtu.be' and re.fullmatch(r'/[\w-]{11}', link.path, re.ASCII) and params.keys() <= {'t','si'}:
        return 'youtube'
    if params:
        return None
    if host in {'soundcloud.com', 'www.soundcloud.com'} and re.fullmatch(r'/[\w-]+/[\w-]+/?', link.path):
        if link.path.strip('/').split('/')[0] not in {'sets', 'discover', 'search','stations','you'}:
            return 'soundcloud'
    if host in {'www.tiktok.com', 'tiktok.com'} and re.fullmatch(r'/music/[^/]*-\d+/?', link.path):
        return 'tiktok'
    return None


def _track_fields(con, track, tables):
    vid = track['videoId']
    if 'jev_mood' in tables:
        for mood, confidence, energy, energy_confidence in con.execute(
            "select mood,confidence,energy,energy_confidence from jev_mood where videoId=? and status='ready' "
            "and recipe in (?,?) order by updated desc limit 2", (vid, jev_mood.RECIPE, jev_mood.AUDIO_RECIPE)):
            if mood in jev_mood.MOODS and mood != 'unknown' and (confidence or 0) >= .6:
                track.setdefault('mood', mood)
            if energy in jev_mood.ENERGY and energy != 'unknown' and (energy_confidence or 0) >= .6:
                track.setdefault('energy', energy)
    if {'catalog_entity','catalog_observation'} <= tables:
        platform, identifier = catalog.player_identity(vid)
        # catalog.capture_page writes 'discovery:<kind>' for every source page (search, related, playlist, ...);
        # the account library sync ('api:...') and player pages ('player:...') stay out of guest mode.
        rows = con.execute("""select o.metadata_json from catalog_entity e join catalog_observation o on o.entity_id=e.id
            where e.platform=? and e.kind='track' and e.external_id=? and o.source like 'discovery:%'
            order by o.last_seen desc limit 3""", (platform, identifier))
        for (raw,) in rows:
            data = json.loads(raw)
            genre = data.get('genre') if isinstance(data, dict) else None
            if isinstance(genre, str) and genre.strip():
                track['genre'] = genre.strip()[:80]
                break
    if {'intro_track','intro_signature','intro_moment'} <= tables:
        try:
            measured = intro.mood_evidence(con, vid)
        except (TypeError, ValueError):
            measured = None
        if measured:
            track['acoustic'] = {key: value for key, value in measured['opening_8_seconds'].items() if math.isfinite(value)}


def tracks():
    uri = Path(music.DB).resolve().as_uri() + '?mode=ro'
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=.3)) as con:
            con.execute('begin')
            tables = {row[0] for row in con.execute("select name from sqlite_master where type='table'")}
            if 'local_audio' not in tables:
                return []
            if 'jev_mood' in tables:
                columns = {r[1] for r in con.execute('pragma table_info(jev_mood)')}
                if not {'energy', 'energy_confidence'} <= columns:
                    tables.remove('jev_mood')
            # M03: with the Drive backend ready rows have no disk path; a guest plays them through the same
            # local /api/audio route (RAM-buffered from the archive). Only catalog facts leave the database.
            cloud = drive_audio.recordings(con)
            groups = []
            for pattern in ('sp:*', 'sc:*', 'tt:*', '???????????'):
                groups.append(con.execute("""select videoId,title,artists,path,source_url from local_audio
                    where state='ready' and videoId glob ? and title != '' and source_url like 'https://%'
                    order by videoId limit 96""", (pattern,)).fetchall())
            out = []
            seen = set()
            for group in zip_longest(*groups):
                for row in group:
                    if not row:
                        continue
                    vid, title, artists, raw_path, url = row
                    audio_provider = _recording_provider(url)
                    platform, identifier = catalog.player_identity(vid)
                    if vid in seen or not audio_provider or platform == 'local' or not re.fullmatch(r'[A-Za-z0-9_-]+', identifier):
                        continue
                    track = dict(videoId=vid, title=title, artists=artists or '', platform=platform)
                    if vid in cloud:
                        track.update(audio_platform=audio_provider, audio_url='/api/audio?v=' + quote(vid, safe=''))
                        if isinstance(cloud[vid].get('duration'), (int, float)) and cloud[vid]['duration'] > 0:
                            track['duration_s'] = cloud[vid]['duration']
                    else:
                        path = local_audio.complete_path(raw_path)
                        if not path:
                            continue
                        audio = local_audio.with_audio(track, path, url)
                        track.update(audio_platform=audio_provider, audio_url=audio['audio_url'])
                        if 'duration_s' in audio:
                            track['duration_s'] = audio['duration_s']
                    seen.add(vid)
                    if audio_provider == 'tiktok':
                        track['excerpt'] = True
                    _track_fields(con, track, tables)
                    out.append(track)
                if len(out) >= 48:
                    break
            out = out[:48]
            moments = highlights.for_tracks(con, (t['videoId'] for t in out), guest=True)
            for track in out:
                if marks := moments.get(track['videoId']):
                    track['moments'] = marks
            return out
    except sqlite3.OperationalError:
        return []
