"""Complete audio files before playback; retain only a genuinely completed listen."""
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import sqlite3
import stat
import subprocess
import threading
import time
from contextlib import closing
from functools import lru_cache
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import ProxyHandler, Request, build_opener

import audio_features
import audio_staging
import ffmpeg_tool
import intro
import music
import catalog
import recording_identity
import drive_audio
import platform_scope
from play_queue import PRIMARY_TRACKS_BETWEEN_SOUNDCLOUD
from rules.titles import OFFICIAL

_jobs = queue.Queue()
_pending = set()
_guard = threading.Lock()
_runners = []
_progress = {}
READY_RESERVE = 24
DOWNLOAD_WORKERS = 2
MIN_AUDIO_BYTES = 1024
# The audio files this module accepts: a download, a stream, a draft it prunes.
# drive_audio.py still writes the same list out for itself.
ALLOWED_AUDIO_EXTS = ('.m4a', '.mp3', '.opus', '.ogg', '.webm', '.wav', '.flac')
# ready_tracks() looks recordings up by id up to this many; beyond it one pass over the tables is cheaper.
# Measured on 55,000-row tables: 10,000 lookups take about a third of a full pass, 55,000 take 2.5 times one.
KEYED_LOOKUPS = 10000
# A retention that cannot complete yet (the library name is taken, the source file is gone) stays journaled.
# Reads of the reserve retry it at most this often, so it is not retried, logged and written on every read.
RETENTION_RETRY_S = 300
_retention_retried = {}   # (videoId, source_path, target_path) -> time.monotonic() of the last failed retry from a read


def maintain():
    """Refill the disk reserve even while a full browser queue needs no requests."""
    while True:
        maintain_once()
        time.sleep(2)


def maintain_once():
    """One reserve pass, unless it would only hold up the page (#87). Returns whether it ran.

    A pass is a whole selection, player.next_tracks(0): it holds the selection lock that the page's /api/next waits
    for, and with a thin reserve it ranks the whole pool. So it yields:
    - while the worker picks its first track (no answer to /api/next yet, at most 90 s after the start; the same gate
      holds back /api/stats, player._first_pick_running). The first pass would otherwise start with the server;
    - while a selection holds the lock: a page's request goes first, and the loop tries again 2 s later;
    - with Drive as the only store, while the Drive sign-in is expired: there a pass only queues Drive prefetches,
      which cannot download until the next sign-in (drive_audio.fill_once waits for it too)."""
    import player
    if player._first_pick_running() or player._selection_lock.locked():
        return False
    if drive_audio.auth_state() != 'ok' and _drive_is_the_store():
        return False
    try:
        player.next_tracks(0, explore=True)
    except Exception as e:
        music.log('audio: reserve update failed', type(e).__name__)
    return True


def _drive_is_the_store():
    """drive_audio.primary, read on a read-only connection so that a busy writer does not hold up the check."""
    uri = Path(music.DB).resolve().as_uri() + '?mode=ro'
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as con:
            return drive_audio.primary(con)
    except sqlite3.Error:
        return False   # no database yet, or it is busy: the pass decides, as before


def table(con):
    con.execute("create table if not exists local_audio(videoId text primary key, state text, path text, "
                "title text, artists text, source_url text, error text, retained integer default 0, updated real)")
    con.execute("create table if not exists audio_retention(videoId text primary key, source_path text not null, "
                "target_path text not null)")
    con.commit()
    _recover_retention(con, from_read=True)


def _recover_retention(con, from_read=False):
    """Resume committed moves. Callers own the media lock; read-only serving never enters here.

    finish() tries every journaled move at once, and so does the first table() call of a process (worker start).
    A later table() call skips a move that failed in a table() call less than RETENTION_RETRY_S ago, so a move
    that cannot complete yet costs one attempt per period and still completes once the obstacle is gone."""
    now = time.monotonic()
    for vid, source, target in con.execute('select videoId,source_path,target_path from audio_retention').fetchall():
        key = (vid, source, target)
        if from_read and now - _retention_retried.get(key, -math.inf) < RETENTION_RETRY_S:
            continue
        try:
            source, target = _safe_path(source), _safe_path(target)
            if not target.is_relative_to(Path(music.HERE, 'library').resolve()):
                raise ValueError('retention destination outside library')
            facts, destination = source.parent / 'source.json', target.parent / 'source.json'
            if facts != destination and facts.is_file():
                facts = _safe_path(facts)
                if destination.exists():
                    raise FileExistsError('retention metadata already exists')
            target.parent.mkdir(parents=True, exist_ok=True)
            if source != target and source.exists():
                if target.exists():
                    raise FileExistsError('retention destination already exists')
                os.replace(source, target)
            if complete_path(target) is None:
                raise FileNotFoundError('retained audio unavailable')
            con.execute("update local_audio set path=?,state='ready',retained=1,error=null,updated=? where videoId=?",
                        (str(target), time.time(), vid))
            con.commit()
            if facts != destination and facts.is_file():
                os.replace(facts, destination)
            con.execute('delete from audio_retention where videoId=?', (vid,))
            con.commit()
            _retention_retried.pop(key, None)
            music.log('audio: retained full listen', vid)
        except (OSError, ValueError) as error:
            if from_read:
                _retention_retried[key] = now
            con.execute('update local_audio set error=? where videoId=?', ('retention:' + type(error).__name__, vid))
            con.commit()
            music.log('audio: retention pending', vid, type(error).__name__)


def _key(vid):
    return hashlib.sha256(vid.encode()).hexdigest()


def _safe_path(value):
    p = Path(value).resolve()
    roots = [Path(music.HERE, 'cache', 'audio').resolve(), Path(music.HERE, 'library').resolve()]
    if not any(p.is_relative_to(root) for root in roots):
        raise ValueError('audio path outside music storage')
    return p


def _stored_path(value):
    """The stored path in music storage, or None when it lies outside.

    local_audio keeps absolute paths, so a database copied from another folder still points into that folder.
    Such a row counts as not ready and is left alone, as complete_path() treats it, instead of failing the request.
    """
    try:
        return _safe_path(value)
    except ValueError:
        return None


def _stored_file(value):
    path = _stored_path(value) if value else None
    return path is not None and path.is_file()


def complete_path(value):
    if not value:
        return None
    try:
        path = _safe_path(value)
        attrs = path.stat()
    except (ValueError, OSError):
        return None
    if stat.S_ISREG(attrs.st_mode) and attrs.st_size >= MIN_AUDIO_BYTES:
        return path


@lru_cache(maxsize=512)
def _duration_from_source(path, modified_ns):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))['duration']
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        return None
    return value if type(value) in (int, float) and 0 < value < math.inf else None


def availability(con):
    """One reading of what can play right now, shared by the status numbers and the exploration walk of a request.

    Drive recordings come from one listing of the disk cache plus the RAM entries, so only the rows of cached
    recordings are loaded and no file is checked per ready recording. Local files keep their own check; while
    Drive is the only store they cannot play and are not read. The result is a new dict for the caller alone:
    nothing is kept between calls, so there is no shared state to protect.
    """
    copies = drive_audio.local_copies()   # the directory listing stays outside the database lock
    with music._lock:
        table(con)
        cloud = drive_audio.cached_recordings(con, copies)
        cloud_primary = drive_audio.primary(con)
        complete = con.execute("select videoId,retained from local_audio where state='ready' "
                               "and videoId in (select value from json_each(?))", (json.dumps(list(cloud)),)).fetchall()
        files = []
        if not cloud_primary:
            unregistered = (" and not exists(select 1 from drive_audio d where d.videoId=a.videoId)"
                            if con.execute("select 1 from sqlite_master where name='drive_audio'").fetchone() else '')
            files = con.execute("select a.videoId,a.path,a.retained from local_audio a "
                                "where a.state='ready'" + unregistered).fetchall()
    complete += [(vid, keep) for vid, p, keep in files if _stored_file(p)]
    return {'cloud': cloud, 'cloud_primary': cloud_primary, 'complete': complete}


def ready_tracks(con, tracks):
    tracks = list(tracks)
    # Read only the recordings asked about, not the whole tables. A caller that asks about most of the library
    # (the diagnostics count) keeps the single pass over both tables: it is cheaper than that many lookups.
    ids = [track['videoId'] for track in tracks] if len(tracks) <= KEYED_LOOKUPS else None
    with music._lock:
        table(con)
        asked = ('', ()) if ids is None else (" and videoId in (select value from json_each(?))", (json.dumps(ids),))
        rows = {v: (p, u) for v, p, u in con.execute(
            "select videoId,path,source_url from local_audio where state='ready'" + asked[0], asked[1])}
        cloud = drive_audio.recordings(con, ids)
        cloud_primary = drive_audio.primary(con)
    ready = []
    prefetched = 0
    for track in tracks:
        vid = track['videoId']
        if vid in cloud:
            if vid not in rows:
                continue
            facts = cloud[vid]
            if drive_audio.available(facts):
                ready.append(dict(track, audio_url='/api/audio?v=' + quote(vid, safe=''),
                                  audio_storage='google_drive', duration_s=facts['duration']))
            elif prefetched < 2:
                drive_audio.prefetch(facts)
                prefetched += 1
            continue
        if cloud_primary:
            continue
        if vid not in rows:
            continue
        path, url = rows[vid]
        path = complete_path(path)
        if not path:
            continue
        ready.append(with_audio(track, path, url))
    return ready


def prefetch(con, ids):
    """Ask Drive for these recordings in the background, in this order; ids Drive does not hold are skipped."""
    with music._lock:
        cloud = drive_audio.recordings(con, ids)
    for vid in ids:
        if vid in cloud:
            drive_audio.prefetch(cloud[vid])


def with_audio(track, path, url):
    audio = dict(track, audio_url='/api/audio?v=' + quote(track['videoId'], safe=''),
                 audio_platform=_audio_platform(url), source_url=url)
    metadata = path.with_name('source.json')
    try:
        duration = _duration_from_source(metadata, metadata.stat().st_mtime_ns)
    except OSError:
        duration = None
    if duration is not None:
        audio['duration_s'] = duration
    return audio


def audio_path(con, vid):
    row = con.execute("select path from local_audio where videoId=? and state='ready'", (vid,)).fetchone()
    p = _stored_path(row[0]) if row and row[0] else None
    if p is not None and p.is_file():
        return p


def _normal(s):
    # Preserve mix/version/slowed qualifiers: a different recording is not a cache hit.
    return ' '.join(re.findall(r'\w+', (s or '').casefold()))


def source(con, t):
    vid = t['videoId']
    with music._lock:
        cols = {r[1] for r in con.execute('pragma table_info(tracks)')}
        row = con.execute('select url,yt_twin from tracks where videoId=?', (vid,)).fetchone() if {'url', 'yt_twin'} <= cols else None
    if vid.startswith('sc:'):
        url = row[0] if row else None
        if not url:
            import sc
            url = sc.call('tracks/' + vid[3:], auth=False).get('permalink_url')
        return url
    if vid.startswith('sp:') and row and row[1]:
        with music._lock:
            twin = con.execute('select title,artists from tracks where videoId=?', (row[1],)).fetchone()
        artist = _normal((t.get('artists') or '').split(',')[0])
        if twin and artist and _normal(twin[0]) == _normal(t['title']) and artist in [_normal(a) for a in (twin[1] or '').split(',')]:
            return 'https://music.youtube.com/watch?v=' + row[1]
    if re.fullmatch(r'[A-Za-z0-9_-]{11}', vid):
        return 'https://music.youtube.com/watch?v=' + vid
    return None


def _audio_platform(url):
    host = (urlparse(url or '').hostname or '').lower()
    if host in ('youtube.com', 'www.youtube.com', 'music.youtube.com', 'youtu.be'):
        return 'youtube'
    if host == 'soundcloud.com' or host.endswith('.soundcloud.com'):
        return 'soundcloud'
    if host == 'tiktok.com' or host.endswith('.tiktok.com'):
        return 'tiktok'
    return 'unknown'


def _exact_youtube(t, candidate):
    """A catalog match preserves every title/version token and credited artist."""
    if not candidate or not re.fullmatch(r'[A-Za-z0-9_-]{11}', str(candidate.get('videoId') or '')):
        return False
    video_type = candidate.get('videoType') or candidate.get('vtype')
    return video_type in OFFICIAL and recording_identity.compatible(t, candidate)


def _remember_youtube(con, origin, candidate):
    """Persist only the actual metadata that passed the exact identity check."""
    title, artists = candidate.get('title'), music.names(candidate)
    video_type = candidate.get('videoType') or candidate.get('vtype')
    with music._lock:
        con.execute('insert or ignore into tracks(videoId,title,artists) values(?,?,?)',
                    (candidate['videoId'], title, artists))
        if title:
            con.execute('update tracks set title=? where videoId=?', (title, candidate['videoId']))
        if artists:
            con.execute('update tracks set artists=? where videoId=?', (artists, candidate['videoId']))
        if video_type:
            con.execute('update tracks set vtype=? where videoId=?', (video_type, candidate['videoId']))
        con.execute('insert or ignore into tracks(videoId,title,artists) values(?,?,?)',
                    (origin['videoId'], origin.get('title'), origin.get('artists')))
        catalog.ensure(con)
        catalog.capture_track(con, 'youtube', candidate, 'audio:identity')
        con.execute('update tracks set yt_twin=? where videoId=?', (candidate['videoId'], origin['videoId']))
        con.commit()


def _soundcloud_sources(t):
    """One bounded exact-recording fallback lookup, never a loose title match."""
    artist = (t.get('artists') or '').split(',')[0].strip()
    if not artist or not t.get('title'):
        return []
    urls = []
    try:
        import sc
        for match in sc.search(artist + ' ' + t['title'], n=5)[:5]:
            authors = (match.get('publisher_metadata') or {}).get('artist') or (match.get('user') or {}).get('username') or ''
            original = match.get('permalink_url')
            if (recording_identity.compatible(t, match) and
                    original and _audio_platform(original) == 'soundcloud'):
                urls.append(original)
    except Exception:
        pass
    return list(dict.fromkeys(urls))


def audio_sources(con, t):
    """Preferred YouTube Music recording first, then exact accessible fallback.

    Only prospective downloads use this function; ready/FIFO/library files are
    never replaced. Catalog IDs and recommendation provenance remain unchanged.
    """
    vid = t['videoId']
    if vid.startswith('tt:'):
        return ['https://www.tiktok.com/music/-' + vid[3:]]
    if re.fullmatch(r'[A-Za-z0-9_-]{11}', vid):
        return ['https://music.youtube.com/watch?v=' + vid]
    urls = []
    with music._lock:
        t = recording_identity.enrich(con, t)
        row = con.execute('select yt_twin from tracks where videoId=?', (vid,)).fetchone()
        twin = row[0] if row else None
        known = con.execute('select title,artists,vtype from tracks where videoId=?', (twin,)).fetchone() if twin else None
    if twin and re.fullmatch(r'[A-Za-z0-9_-]{11}', twin):
        candidate = dict(videoId=twin, title=known[0], artists=[{'name': a.strip()} for a in (known[1] or '').split(',') if a.strip()],
                         videoType=known[2]) if known else None
        if candidate:
            with music._lock:
                candidate = recording_identity.enrich(con, candidate)
        if not candidate or not _exact_youtube(t, candidate):
            try:
                watched = music.anon().get_watch_playlist(videoId=twin, limit=1).get('tracks') or []
                candidate = next((x for x in watched if x.get('videoId') == twin), None)
            except Exception:
                candidate = None
        if _exact_youtube(t, candidate):
            _remember_youtube(con, t, candidate)
            urls.append('https://music.youtube.com/watch?v=' + twin)
    artist = (t.get('artists') or '').split(',')[0].strip()
    if not urls and artist and t.get('title'):
        try:
            import ytsearch
            candidate = ytsearch.resolve(artist, t['title'])
            if _exact_youtube(t, candidate):
                _remember_youtube(con, t, candidate)
                urls.append('https://music.youtube.com/watch?v=' + candidate['videoId'])
        except Exception:
            pass
    if vid.startswith('sc:') and platform_scope.active('soundcloud'):
        try:
            original = source(con, t)
            if original and _audio_platform(original) == 'soundcloud':
                urls.append(original)
        except Exception:
            pass
    elif vid.startswith('sp:') and not urls and artist and t.get('title') and platform_scope.active('soundcloud'):
        urls.extend(_soundcloud_sources(t))
    # M50: never download from a shelved platform.
    return [url for url in dict.fromkeys(urls)
            if _audio_platform(url) not in platform_scope.KNOWN or platform_scope.active(_audio_platform(url))]


def _download_first(t, urls, progress):
    """Try preferred URLs, then lazily find exact SC fallback for YT/SP origins."""
    if t['videoId'].startswith('tt:'):
        from sources import tiktok
        con = music.db()
        try:
            folder = Path(music.HERE, 'cache', 'audio', _key(t['videoId']), 'tiktok')
            path, facts = tiktok.download_audio(con, t, folder, progress)
            return path, facts, facts['source_url']
        finally:
            con.close()
    last_error = None
    for group in (urls, None):
        if group is None:
            if (t['videoId'].startswith('sc:') or any(_audio_platform(url) == 'soundcloud' for url in urls)
                    or not platform_scope.active('soundcloud')):
                break
            group = _soundcloud_sources(t)
        for url in group:
            # Independent attempt folders keep incomplete primary audio from
            # contaminating fallback format detection and duration validation.
            folder = Path(music.HERE, 'cache', 'audio', _key(t['videoId']), _key(url)[:16])
            try:
                path, facts = download(url, folder, progress)
                return path, facts, url
            except Exception as e:
                last_error = e
    if last_error is not None:
        raise last_error
    raise ValueError('no exact downloadable source')


class _Quiet:
    def debug(self, *a): pass
    def warning(self, *a): pass
    def error(self, *a): pass


def download(url, folder, progress=None, *, proxy=None, max_bytes=None):
    """Keep the source codec. No transcoding, media decoding or model in memory."""
    import yt_dlp
    folder.mkdir(parents=True, exist_ok=True)
    options = {'quiet': True, 'no_warnings': True, 'logger': _Quiet(), 'noplaylist': True,
               'format': 'bestaudio[format_id!*=preview]', 'outtmpl': str(folder / 'audio.%(ext)s'),
               'socket_timeout': 15, 'retries': 1, 'fragment_retries': 1,
               'extractor_retries': 0, 'concurrent_fragment_downloads': 4,
               'skip_unavailable_fragments': False, 'overwrites': False}
    if ffmpeg_tool.location():   # None: ffmpeg and ffprobe sit in different folders, yt-dlp finds them on PATH
        options['ffmpeg_location'] = ffmpeg_tool.location()
    if proxy is not None:
        if not isinstance(proxy, str) or not proxy.startswith(('http://', 'https://', 'socks5://', 'socks5h://')):
            raise ValueError('A valid routed proxy is required')
        options['proxy'] = proxy
    hooks = []
    if max_bytes is not None:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError('Invalid audio byte budget')
        options['max_filesize'] = max_bytes
        def check_budget(data):
            if (data.get('downloaded_bytes') or 0) > max_bytes:
                raise ValueError('Audio transfer exceeds byte budget')
        hooks.append(check_budget)
    if progress:
        hooks.append(progress)
    if hooks:
        options['progress_hooks'] = hooks
    with yt_dlp.YoutubeDL(options) as y:
        info = y.extract_info(url, download=True)
    files = [p for p in folder.glob('audio.*') if p.suffix in ALLOWED_AUDIO_EXTS]
    if len(files) != 1 or files[0].stat().st_size < MIN_AUDIO_BYTES:
        raise ValueError('complete audio file missing')
    if max_bytes is not None and files[0].stat().st_size > max_bytes:
        raise ValueError('Complete audio exceeds byte budget')
    probe = subprocess.run([str(ffmpeg_tool.ffprobe()), '-v', 'error', '-show_entries',
                            'format=duration', '-of', 'json', str(files[0])], capture_output=True,
                           timeout=15, check=True, creationflags=music.NO_WINDOW)
    measured = float(json.loads(probe.stdout)['format']['duration'])
    expected = float(info.get('duration') or 0)
    if not expected or not math.isfinite(measured) or abs(measured - expected) > max(1, expected * .01):
        raise ValueError('download duration differs from complete source')
    requested = parse_qs(urlparse(url).query).get('v', [None])[0] if _audio_platform(url) == 'youtube' else None
    if requested and str(info.get('id') or '') != requested:
        raise ValueError('download recording ID differs from requested source')
    return files[0], {'id': info.get('id'), 'source_title': info.get('title'), 'source_author': info.get('artist') or info.get('uploader'),
                      'duration': measured, 'license': info.get('license') or 'not established',
                      'source_url': url, 'sha256': hashlib.sha256(files[0].read_bytes()).hexdigest(),
                      'extractor_metadata': catalog.public_metadata(info)}


STREAM_CHUNK_BYTES = 4 * 1024 * 1024


def _fetch_stream_bytes(stream_url, headers=None, *, proxy=None, max_bytes=None, expected_size=None, timeout=20):
    """Fetch a direct audio stream directly into RAM in Range chunks, enforcing max_bytes."""
    if max_bytes is not None and isinstance(expected_size, int) and expected_size > max_bytes:
        raise ValueError('Audio transfer exceeds byte budget')
    opener = build_opener(ProxyHandler({'http': proxy, 'https': proxy})) if proxy else build_opener()
    base_headers = {str(k): str(v) for k, v in (headers or {}).items()
                    if isinstance(k, str) and isinstance(v, str) and k.lower() != 'range'}
    total = expected_size if isinstance(expected_size, int) and expected_size > 0 else None
    offset = 0
    buf = bytearray()
    while True:
        end = offset + STREAM_CHUNK_BYTES - 1
        if total is not None:
            end = min(end, total - 1)
        if max_bytes is not None:
            end = min(end, max_bytes)
        req_headers = dict(base_headers)
        req_headers['Range'] = f'bytes={offset}-{end}'
        request = Request(stream_url, headers=req_headers)
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, 'status', 200)
            if status == 206:
                content_range = response.headers.get('Content-Range', '')
                match = re.match(r'^bytes\s+(\d+)-(\d+)/(\d+|\*)$', content_range.strip())
                if match and match.group(3) != '*':
                    reported_total = int(match.group(3))
                    if max_bytes is not None and reported_total > max_bytes:
                        raise ValueError('Audio transfer exceeds byte budget')
                    total = reported_total
                chunk = bytearray()
                while True:
                    piece = response.read(65536)
                    if not piece:
                        break
                    if max_bytes is not None and len(buf) + len(chunk) + len(piece) > max_bytes:
                        raise ValueError('Audio transfer exceeds byte budget')
                    chunk.extend(piece)
                if not chunk:
                    raise ValueError('incomplete audio stream')
                buf.extend(chunk)
                offset += len(chunk)
                if total is not None and offset >= total:
                    break
                if total is None and len(chunk) < (end - (offset - len(chunk)) + 1):
                    break
            elif status == 200 and offset == 0:
                content_length = response.headers.get('Content-Length')
                if content_length and content_length.isdigit():
                    declared = int(content_length)
                    if max_bytes is not None and declared > max_bytes:
                        raise ValueError('Audio transfer exceeds byte budget')
                    total = declared
                while True:
                    piece = response.read(65536)
                    if not piece:
                        break
                    if max_bytes is not None and len(buf) + len(piece) > max_bytes:
                        raise ValueError('Audio transfer exceeds byte budget')
                    buf.extend(piece)
                break
            else:
                raise ValueError(f'unexpected audio stream status {status}')
    if total is not None and len(buf) != total:
        raise ValueError('incomplete audio stream')
    if len(buf) < MIN_AUDIO_BYTES:
        raise ValueError('complete audio file missing')
    if max_bytes is not None and len(buf) > max_bytes:
        raise ValueError('Complete audio exceeds byte budget')
    return bytes(buf)


def _probe_duration_bytes(data):
    try:
        probe = subprocess.run([str(ffmpeg_tool.ffprobe()), '-v', 'error', '-show_entries',
                                'format=duration', '-of', 'json', 'pipe:0'], input=data, capture_output=True,
                               timeout=15, check=True, creationflags=music.NO_WINDOW)
        measured = float(json.loads(probe.stdout)['format']['duration'])
        return measured if math.isfinite(measured) and measured > 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def download_bytes(url, *, proxy=None, max_bytes=None, probe=True, on_size=None):
    """Download complete audio directly into RAM without local disk staging when streamable."""
    import yt_dlp
    options = {'quiet': True, 'no_warnings': True, 'logger': _Quiet(), 'noplaylist': True,
               'format': 'bestaudio[format_id!*=preview]',
               'socket_timeout': 15, 'retries': 1, 'extractor_retries': 0}
    if proxy is not None:
        if not isinstance(proxy, str) or not proxy.startswith(('http://', 'https://', 'socks5://', 'socks5h://')):
            raise ValueError('A valid routed proxy is required')
        options['proxy'] = proxy
    if max_bytes is not None:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError('Invalid audio byte budget')
        options['max_filesize'] = max_bytes
    with yt_dlp.YoutubeDL(options) as y:
        info = y.extract_info(url, download=False)
    if not isinstance(info, dict):
        raise ValueError('complete audio metadata missing')
    requested = parse_qs(urlparse(url).query).get('v', [None])[0] if _audio_platform(url) == 'youtube' else None
    if requested and str(info.get('id') or '') != requested:
        raise ValueError('download recording ID differs from requested source')
    expected = float(info.get('duration') or 0)
    if not expected:
        raise ValueError('download duration missing')
    filesize = info.get('filesize')
    if max_bytes is not None and isinstance(filesize, int) and filesize > max_bytes:
        raise ValueError('Audio transfer exceeds byte budget')
    if on_size and isinstance(filesize, int) and filesize > 0:
        on_size(filesize)
    ext = '.' + str(info.get('ext') or '').lower().lstrip('.')
    protocol = str(info.get('protocol') or '').lower()
    stream_url = info.get('url')
    if protocol in ('http', 'https') and isinstance(stream_url, str) and stream_url and ext in ALLOWED_AUDIO_EXTS:
        data = _fetch_stream_bytes(stream_url, info.get('http_headers'), proxy=proxy,
                                   max_bytes=max_bytes, expected_size=filesize)
        if probe:
            measured = _probe_duration_bytes(data)
            if measured is None:
                # Containers with trailing metadata (e.g. non-faststart MP4) need a seekable probe.
                with audio_staging.directory(music.HERE) as folder:
                    temp_path = folder / ('probe' + ext)
                    temp_path.write_bytes(data)
                    probe_res = subprocess.run([str(ffmpeg_tool.ffprobe()), '-v', 'error', '-show_entries',
                                                'format=duration', '-of', 'json', str(temp_path)], capture_output=True,
                                               timeout=15, check=True, creationflags=music.NO_WINDOW)
                    measured = float(json.loads(probe_res.stdout)['format']['duration'])
            if not math.isfinite(measured) or abs(measured - expected) > max(1, expected * .01):
                raise ValueError('download duration differs from complete source')
        else:
            measured = expected
        facts = {'id': info.get('id'), 'source_title': info.get('title'),
                 'source_author': info.get('artist') or info.get('uploader'),
                 'duration': measured, 'expected_duration': expected,
                 'duration_verified': bool(probe),
                 'license': info.get('license') or 'not established',
                 'source_url': url, 'sha256': hashlib.sha256(data).hexdigest(),
                 'extractor_metadata': catalog.public_metadata(info)}
        return data, ext, facts
    # Fragmented HLS/DASH fallback: use temporary owned staging, read into RAM, then discard immediately.
    with audio_staging.directory(music.HERE) as folder:
        path, facts = download(url, folder, proxy=proxy, max_bytes=max_bytes)
        facts['duration_verified'] = True
        return path.read_bytes(), path.suffix.lower(), facts


def _work():
    while True:
        t = _jobs.get()
        vid = t['videoId']
        con = music.db()
        cloud_store = drive_audio.primary(con)
        path = None
        try:
            with _guard:
                _progress[vid] = {'videoId': vid, 'title': t['title'], 'percent': 0, 'phase': 'downloading'}
            urls = audio_sources(con, t)
            if not urls:
                with music._lock:
                    con.execute("update local_audio set state='unavailable',error='no exact downloadable source',updated=? where videoId=?", (time.time(), vid)); con.commit()
                continue
            def progress(data):
                total = data.get('total_bytes') or data.get('total_bytes_estimate')
                done = data.get('downloaded_bytes') or 0
                with _guard:
                    _progress[vid] = {'videoId': vid, 'title': t['title'],
                                      'percent': min(100, round(100 * done / total)) if total else None,
                                      'phase': 'checking' if data.get('status') == 'finished' else 'downloading'}
            path, facts, url = _download_first(t, urls, progress)
            facts.update(videoId=vid, title=t['title'], artists=t['artists'],
                         source_url=url, audio_platform=_audio_platform(url))
            (path.parent / 'source.json').write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding='utf-8')
            opening, highlights, onset = intro.analyze_full(path, ffmpeg_tool.ffmpeg()) if not vid.startswith('tt:') else (None, [], None)
            # Sound features are measured for every prepared track (skipped ones too) before the staging copy
            # goes away; the analysis runs on its own thread and never delays readiness.
            try:
                audio_features.submit(vid, path.read_bytes())
            except OSError:
                pass
            if cloud_store:
                with _guard:
                    _progress[vid]['phase'] = 'archiving'
                drive_audio.archive(con, vid, path, facts['duration'])
            with music._lock:
                intro.cache(con, vid, facts.get('sha256'), opening, highlights, onset)
                con.execute("update local_audio set state='ready',path=?,source_url=?,error=null,updated=? where videoId=?",
                            (None if cloud_store else str(path), url, time.time(), vid)); con.commit()
            if cloud_store:
                # Downloading/analysis uses a temporary staging file. Playback is RAM-only.
                _safe_path(path).unlink()
            music.log('audio: ready', vid, t['title'])
        except Exception as e:
            if cloud_store and path:
                try:
                    _safe_path(path).unlink(missing_ok=True)
                except OSError:
                    pass  # keep the failure visible; never announce this file as ready
            # Extractor errors can contain signed URLs or account data. Store only the type.
            with music._lock:
                con.execute("update local_audio set state='error',error=?,updated=? where videoId=?", (type(e).__name__, time.time(), vid)); con.commit()
            music.log('audio: download failed', vid, type(e).__name__)
        finally:
            con.close()
            with _guard:
                _pending.discard(vid)
                _progress.pop(vid, None)
            _jobs.task_done()


def prepare(con, tracks, count=8, reserve_target=None, preserve_ids=(), prune=False):
    """Prepare a bounded draft reserve; reclaim only explicitly uncommitted drafts."""
    with music._lock:
        cloud = drive_audio.recordings(con)
        cloud_primary = drive_audio.primary(con)
    for track in tracks[:count]:
        if track['videoId'] in cloud:
            drive_audio.prefetch(cloud[track['videoId']])
    if cloud_primary:
        return  # routed recommendation_archive owns acquisition; selection only prebuffers
    # Registered cloud recordings must never be downloaded back to local storage.
    tracks = [track for track in tracks if track['videoId'] not in cloud]
    target = READY_RESERVE if reserve_target is None else reserve_target
    cohort = {t['videoId'] for t in tracks}
    # Primary catalogues get the first download slots; SoundCloud adds variety.
    # Within a platform preserve the caller's current feedback-based ranking.
    # Interleave platforms so a large SoundCloud pool cannot starve other feeds.
    groups = [[], [], []]
    soundcloud = []
    # M50: TikTok excerpts come only from TikTok; while it is shelved they are not prepared.
    tracks = [t for t in tracks if not t['videoId'].startswith('tt:') or platform_scope.active('tiktok')]
    for t in tracks:
        v = t['videoId']
        group = soundcloud if v.startswith('sc:') else groups[1 if v.startswith('sp:') else 2 if v.startswith('tt:') else 0]
        group.append(t)
    primary = (group[i] for i in range(max(map(len, groups))) for group in groups if i < len(group))
    supplements = iter(soundcloud)
    ordered = []
    for i, track in enumerate(primary, 1):
        ordered.append(track)
        if i % PRIMARY_TRACKS_BETWEEN_SOUNDCLOUD == 0:
            supplemental = next(supplements, None)
            if supplemental is not None:
                ordered.append(supplemental)
    ordered.extend(supplements)
    with _guard:
        # Read under both locks: a finishing download cannot disappear from
        # pending between the file count and this admission decision.
        with music._lock:
            table(con)
            known = {v: (s, p, k) for v, s, p, k in con.execute('select videoId,state,path,retained from local_audio')}
            blocked = set()
            if con.execute("select 1 from sqlite_master where name='served'").fetchone():
                blocked.update(r[0] for r in con.execute("select videoId from served where at>datetime('now','-3 day')"))
            if con.execute("select 1 from sqlite_master where name='unplayable'").fetchone():
                blocked.update(r[0] for r in con.execute('select videoId from unplayable'))
            protected = set(preserve_ids) | blocked | _pending
            protected.update(r[0] for r in con.execute('select videoId from audio_retention'))
            if con.execute("select 1 from sqlite_master where name='play_queue'").fetchone():
                protected.update(r[0] for r in con.execute('select videoId from play_queue'))
            ready = {v for v, (s, p, _) in known.items()
                     if v not in cloud and s == 'ready' and _stored_file(p)}
            cached = sum(not known[v][2] for v in ready if v not in blocked)
            # Acquisition counts durable cloud drafts, independently of RAM eviction.
            # Otherwise a small RAM cache could trigger endless new downloads.
            cached += sum(v not in blocked and not keep and state == 'ready'
                          for v, (state, _, keep) in known.items() if v in cloud)
            if prune and cached + len(_pending) >= target and not cohort.intersection(ready):
                new = {t['videoId'] for t in ordered if t['videoId'] not in _pending
                       and known.get(t['videoId'], (None,))[0] not in ('error', 'unavailable', 'discarded')}
                slots = min(len(new), max(0, count - len(_pending)), max(0, target))
                remove = max(0, cached + len(_pending) + slots - target) if slots else 0
                protected_paths = {_stored_path(p) for v, (_, p, keep) in known.items()
                                   if p and (v in protected or keep)} - {None}
                draft_root = Path(music.HERE, 'cache', 'audio').resolve()
                for vid in sorted(ready):
                    if not remove:
                        break
                    state, value, keep = known[vid]
                    if vid in cohort or vid in protected or keep:
                        continue
                    path = _safe_path(value)
                    if (not path.is_relative_to(draft_root) or path in protected_paths or
                            path.suffix.lower() not in ALLOWED_AUDIO_EXTS):
                        continue
                    con.execute("update local_audio set state='evicted',updated=? where videoId=?", (time.time(), vid))
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        con.execute("update local_audio set state='ready' where videoId=?", (vid,))
                        continue
                    known[vid] = ('evicted', value, keep)
                    cached -= 1
                    remove -= 1
                con.commit()
        for t in ordered:
            vid = t['videoId']
            if len(_pending) >= count or cached + len(_pending) >= target:
                break
            old = known.get(vid)
            if vid in _pending or (old and (old[0] in ('error', 'unavailable', 'discarded') or
                                   old[0] == 'ready' and _stored_file(old[1]))):
                continue
            with music._lock:
                con.execute("insert or replace into local_audio(videoId,state,title,artists,updated) values(?,'downloading',?,?,?)",
                            (vid, t['title'], t['artists'], time.time())); con.commit()
            _pending.add(vid)
            _progress[vid] = {'videoId': vid, 'title': t['title'], 'percent': None, 'phase': 'queued'}
            _jobs.put(dict(t))
        _runners[:] = [t for t in _runners if t.is_alive()]
        while _pending and len(_runners) < DOWNLOAD_WORKERS:
            worker = threading.Thread(target=_work, name='music-audio-cache', daemon=True)
            _runners.append(worker)
            worker.start()


def download_progress():
    with _guard:
        progress = [dict(v) for v in _progress.values()]
        primary_pending = any(not vid.startswith('sc:') for vid in _pending)
    return {'primary_pending': primary_pending,
            'downloading': sum(p['phase'] != 'queued' for p in progress),
            'download_queued': sum(p['phase'] == 'queued' for p in progress),
            'download_progress': sorted(progress, key=lambda p: p['phase'] == 'queued')}


def status(con, exclude=(), reading=None):
    """The reserve in numbers. A request that already took availability() passes it instead of reading again."""
    complete = (reading or availability(con))['complete']
    available = [vid for vid, _ in complete if vid not in exclude]
    return {'prepared': sum(not keep for _, keep in complete), 'library': sum(bool(keep) for _, keep in complete),
            'available': len(available),
            'primary_available': sum(not vid.startswith('sc:') for vid in available),
            'draft_available': sum(not keep and vid not in exclude for vid, keep in complete),
            'primary_draft_available': sum(not keep and vid not in exclude and not vid.startswith('sc:')
                                           for vid, keep in complete),
            **download_progress(),
            'reserve_target': READY_RESERVE}


def library_tracks(con, n=5, exclude=()):
    """Already retained real files keep music running while new files download."""
    with music._lock:
        table(con)
        rows = con.execute("select a.videoId,a.title,a.artists,a.path from local_audio a "
                           "left join disliked d on d.videoId=a.videoId left join served s on s.videoId=a.videoId "
                           "where a.state='ready' and a.retained=1 and d.videoId is null "
                           "order by coalesce(s.at,''),a.updated").fetchall()
        cloud = drive_audio.recordings(con)
        cloud_primary = drive_audio.primary(con)
    for vid, *_ in rows[:n]:
        if vid in cloud:
            drive_audio.prefetch(cloud[vid])
    token = str(time.time_ns())
    return [dict(videoId=v, title=title, artists=arts, platform='spotify' if v.startswith('sp:') else
                 'soundcloud' if v.startswith('sc:') else 'tiktok' if v.startswith('tt:') else 'youtube', audio_url='/api/audio?v='+quote(v, safe=''),
                 from_library=True, replay_token=token+v, why_pick='Сохранённый трек, пока загружаются новые')
            for v, title, arts, p in rows if v not in exclude and
            (drive_audio.available(cloud[v]) if v in cloud else not cloud_primary and complete_path(p))][:n]


def finish(con, e):
    """80% retention rewards do not mean an entire listen. Never retain a seeked track."""
    kind = e.get('kind')
    if kind not in ('end', 'early', 'alt_x') and not str(kind).startswith('unplayable'):
        return
    dur = float(e.get('dur') or 0)
    cursor = 0.0
    ranges = sorted(e.get('played') or [])
    for start, end in ranges:
        if not all(math.isfinite(x) for x in (start, end)) or start < 0 or end < start or start > cursor + .25:
            break
        cursor = max(cursor, end)
    complete = kind == 'end' and not e.get('halfskip') and dur > 0 and cursor >= dur - .25
    with music._lock:
        table(con)
        # An early/pagehide event can overtake the asynchronous start event.
        # The committed occurrence still owns this file until consumed.
        if con.execute("select 1 from sqlite_master where name='play_queue'").fetchone():
            pending_sql = 'select 1 from play_queue where videoId=?'
            pending_args = [e.get('videoId')]
            if e.get('queue_id') is not None:
                pending_sql += ' and seq=?'
                pending_args.append(e['queue_id'])
            if con.execute(pending_sql, pending_args).fetchone():
                return
        r = con.execute('select path,title,artists,retained from local_audio where videoId=? and state=?', (e.get('videoId'), 'ready')).fetchone()
        if not r or r[3]:
            return
        if drive_audio.lookup(con, e.get('videoId')):
            # Cloud retention is metadata. Do not move/delete rollback originals.
            if complete:
                con.execute('update local_audio set retained=1 where videoId=?', (e['videoId'],))
                con.commit()
            return
        p = _stored_path(r[0])
        if p is None:
            return  # stored outside this folder: not ready here, and its file is not ours to move or delete
        if complete:
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', f'{r[2]} — {r[1]}').strip(' .')[:80]
            folder = Path(music.HERE, 'library', name + ' [' + _key(e['videoId'])[:12] + ']')
            target = folder / p.name
            con.execute('insert or ignore into audio_retention(videoId,source_path,target_path) values(?,?,?)',
                        (e['videoId'], str(p), str(target)))
            con.commit()  # Persist intent before the first filesystem change.
            _recover_retention(con)
        else:
            if con.execute('select 1 from audio_retention where videoId=?', (e['videoId'],)).fetchone():
                return  # A completed listen still owns its recoverable source file.
            try:
                p.unlink(missing_ok=True)
            except PermissionError:
                pass  # an in-flight Range response may still hold it; never retain it
            con.execute("update local_audio set state='discarded',updated=? where videoId=?", (time.time(), e['videoId']))
        con.commit()


RANGE_CHUNK = 1024 * 1024


def byte_range(value, size):
    """(start, end, partial) for a Range header: no header is the whole file, a Range answer at most RANGE_CHUNK.

    An audio element asks for `bytes=0-`. Sent the whole rest of a long file, Chromium stops reading a paused preload
    once it holds about 3 MB and keeps the request open for about 15 s, holding one of the page's six connections to
    the worker (#290). A 1 MiB answer is read to its end; the browser asks for the next range itself."""
    if not value:
        return 0, size - 1, False
    m = re.fullmatch(r'bytes=(\d*)-(\d*)', value)
    if not m or not any(m.groups()):
        raise ValueError('invalid range')
    a, b = m.groups()
    start = int(a) if a else max(0, size - int(b))
    end = min(int(b), size - 1) if a and b else size - 1
    if start >= size or start > end:
        raise ValueError('range outside file')
    return start, min(end, start + RANGE_CHUNK - 1), True
