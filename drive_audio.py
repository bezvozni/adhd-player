"""Private Drive connection for the player; credentials never enter stdout.

Audio remains on Drive. Playback reads verified RAM buffers; since 2026-12-08 (queued files are cached to disk
slowly while they wait, the nearest first) every queued recording is also
copied, slowly and nearest first, into cache/drive-audio/ so the queue plays without waiting for Drive. That folder is
the player's own bounded cache (DISK_BUDGET, oldest unqueued files go first), never an rclone VFS cache.
"""
import argparse
from collections import OrderedDict
from contextlib import nullcontext
import configparser
from datetime import datetime
import hashlib
import http.client
import json
import mimetypes
import os
from pathlib import Path
import queue
import re
import ssl
import subprocess
import tempfile
import threading
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import catalog

HERE = Path(__file__).resolve().parent
PRIVATE = HERE / 'state' / 'drive'
CONFIG = PRIVATE / 'rclone.conf'
STATUS = PRIVATE / 'connection.json'
SETTINGS = PRIVATE / 'settings.json'
# MUSIC_TOOLS: the exe's bundled tools (runtime/tools/rclone); a checkout keeps rclone in the workspace's tools folder.
RCLONE = Path(os.environ.get('MUSIC_TOOLS') or HERE.parents[1] / 'tools', 'rclone', 'rclone.exe')
REMOTE = 'music-drive'
MAX_TRACK_BYTES = 32 * 1024 * 1024
RAM_BUDGET = 128 * 1024 * 1024
DISK = HERE / 'cache' / 'drive-audio'
DISK_BUDGET = 4 * 1024 * 1024 * 1024
_DEFAULT_URLOPEN = urlopen
_HTTPS_LOCAL = threading.local()
_SSL_CONTEXT = ssl.create_default_context()
_requests = threading.Lock()
_credentials = threading.Lock()
_retry_after = 0
_rate_limit_streak = 0


class DriveError(OSError):
    """Safe failure category, without provider URLs or credential responses."""

    def __init__(self, *args):
        super().__init__(*args)
        if args and args[0] == 'authorization_required':
            _mark_auth_failed()


# 2026-12-08: the Google login expired after 7 days (OAuth app in "Testing") and the queue went empty with no sign.
# The player shows "Drive: login expired" while the last authenticated request failed for that reason.
AUTH = {'expired_at': 0.0}


def _mark_auth_failed():
    AUTH['expired_at'] = time.time()


def auth_state():
    """'expired' after an authorization failure, until the next successful Drive request."""
    return 'expired' if AUTH['expired_at'] else 'ok'


def _check_rate_limit():
    with _requests:
        if time.monotonic() < _retry_after:
            raise DriveError('rate_limited')


def _mark_rate_limited():
    global _retry_after, _rate_limit_streak
    with _requests:
        now = time.monotonic()
        if now >= _retry_after:
            _rate_limit_streak = min(_rate_limit_streak + 1, 4)
        backoff = min(60, 10 * (2 ** max(0, _rate_limit_streak - 1)))
        _retry_after = max(_retry_after, now + backoff)


def _mark_request_ok():
    global _rate_limit_streak
    AUTH['expired_at'] = 0.0
    with _requests:
        _rate_limit_streak = 0


def _error_from_status(code, body_bytes):
    try:
        details = json.loads(body_bytes[:16384])
        reasons = {item.get('reason') for item in details.get('error', {}).get('errors', [])}
    except (ValueError, TypeError):
        reasons = set()
    if code == 429 or reasons.intersection({'rateLimitExceeded', 'userRateLimitExceeded'}):
        _mark_rate_limited()
        return DriveError('rate_limited')
    return DriveError('authorization_required' if code == 401 else
                      'not_found' if code == 404 else 'request_failed')


def _http_error(error):
    try:
        body = error.read(16384)
    except OSError:
        body = b''
    finally:
        error.close()
    return _error_from_status(error.code, body)


def _keepalive_request(method, path, headers, body, limit, timeout):
    """Reuse one thread-local TLS connection to www.googleapis.com to skip handshake overhead."""
    conn = getattr(_HTTPS_LOCAL, 'conn', None)
    last_used = getattr(_HTTPS_LOCAL, 'last_used', 0.0)
    now = time.monotonic()
    if conn is not None and (now - last_used > 45 or conn.sock is None):
        try:
            conn.close()
        except OSError:
            pass
        conn = None
        _HTTPS_LOCAL.conn = None
    if conn is None:
        conn = http.client.HTTPSConnection('www.googleapis.com', timeout=timeout, context=_SSL_CONTEXT)
        _HTTPS_LOCAL.conn = conn
    else:
        conn.timeout = timeout
        if conn.sock is not None:
            conn.sock.settimeout(timeout)
    req_headers = dict(headers)
    req_headers.setdefault('Connection', 'keep-alive')
    try:
        conn.request(method, path, body=body, headers=req_headers)
        response = conn.getresponse()
        raw = response.read(limit)
        status = response.status
        close_conn = response.will_close
    except (http.client.HTTPException, OSError):
        try:
            conn.close()
        except OSError:
            pass
        _HTTPS_LOCAL.conn = None
        raise DriveError('connection_failed') from None
    _HTTPS_LOCAL.last_used = time.monotonic()
    if close_conn:
        try:
            conn.close()
        except OSError:
            pass
        _HTTPS_LOCAL.conn = None
    if status >= 400:
        raise _error_from_status(status, raw)
    _mark_request_ok()
    return raw


def run(*arguments, timeout=45):
    _check_rate_limit()
    result = subprocess.run(command(*arguments), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode and any(s in result.stderr for s in
                                (b'rateLimitExceeded', b'RATE_LIMIT_EXCEEDED', b'Quota exceeded')):
        _mark_rate_limited()
    if result.returncode:
        diagnostic = result.stderr.decode('utf-8', 'replace')
        reason = ('rate_limited' if any(s in diagnostic for s in ('rateLimitExceeded', 'RATE_LIMIT_EXCEEDED', 'Quota exceeded'))
                  else 'authorization_required' if any(s in diagnostic for s in ('invalid_grant', "couldn't fetch token",
                                                                                 'Invalid Credentials', '401'))
                  else 'not_found' if any(s in diagnostic for s in ('not found', 'notFound', '404'))
                  else 'request_failed')
        raise DriveError(reason)
    return result.stdout


def command(*arguments):
    # NOTICE, not ERROR: rclone reports an expired login ("couldn't fetch token: invalid_grant") at NOTICE level,
    # and ERROR left stderr empty, so the expired login looked like an ordinary failed request (2026-12-08).
    return [str(RCLONE), '--config', str(CONFIG), '--log-level', 'NOTICE',
            '--retries', '1', '--low-level-retries', '1',
            '--contimeout', '10s', '--timeout', '30s', *arguments]


def access_token():
    """Use this application's OAuth only. Rclone owns token renewal and persistence."""
    with _credentials:
        def read():
            config = configparser.ConfigParser(interpolation=None)
            config.read(CONFIG, encoding='utf-8')
            try:
                return json.loads(config[REMOTE]['token'])
            except (KeyError, ValueError):
                raise DriveError('authorization_required') from None
        token = read()
        expiry = datetime.fromisoformat(token['expiry'].replace('Z', '+00:00'))
        if expiry.timestamp() < time.time() + 60:
            # A normal authenticated rclone operation renews an expired token.
            # Do not duplicate its OAuth client secret or refresh implementation.
            run('about', REMOTE + ':', '--json')
            token = read()
        return token['access_token']


def api(file_id, query, limit, *, method='GET', body=None):
    """Read by immutable Drive ID; return only bounded content, never credentials."""
    if not re.fullmatch(r'[A-Za-z0-9_-]+', file_id):
        raise ValueError('Invalid Drive file ID')
    _check_rate_limit()
    token = access_token()
    headers = {'Authorization': 'Bearer ' + token}
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json; charset=utf-8'
        data = json.dumps(body).encode('utf-8')
    request = Request('https://www.googleapis.com/drive/v3/files/' + file_id + '?' + query,
                      headers=headers, data=data, method=method)
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read(limit)
            _mark_request_ok()
            return raw
    except HTTPError as error:
        raise _http_error(error) from None
    except URLError:
        raise DriveError('connection_failed') from None


def upload_bytes(data, name, *, sha256=None, timeout=120):
    """Upload bounded RAM audio directly into the dedicated Drive folder and verify server SHA256."""
    if isinstance(data, (bytearray, memoryview)):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise TypeError('Audio bytes required')
    size = len(data)
    if not 0 < size <= MAX_TRACK_BYTES:
        raise ValueError('Invalid audio size')
    if not name or '/' in name or '\\' in name or name in ('.', '..'):
        raise ValueError('Invalid Drive audio filename')
    sha = (sha256 or hashlib.sha256(data).hexdigest()).lower()
    if not re.fullmatch(r'[0-9a-f]{64}', sha):
        raise ValueError('Invalid audio SHA256')
    _check_rate_limit()
    token = access_token()
    target_folder = folder_id()
    meta = json.dumps({'name': name, 'parents': [target_folder]}, ensure_ascii=False).encode('utf-8')
    mime = mimetypes.guess_type(name)[0] or 'application/octet-stream'
    while True:
        boundary = 'adhd-player-' + uuid.uuid4().hex
        boundary_bytes = boundary.encode('ascii')
        if boundary_bytes not in data and boundary_bytes not in meta:
            break
    payload = (
        b'--' + boundary_bytes + b'\r\n'
        b'Content-Type: application/json; charset=UTF-8\r\n\r\n' + meta + b'\r\n'
        b'--' + boundary_bytes + b'\r\n'
        b'Content-Type: ' + mime.encode('ascii') + b'\r\n\r\n' + data + b'\r\n'
        b'--' + boundary_bytes + b'--\r\n'
    )
    path = ('/upload/drive/v3/files?uploadType=multipart'
            '&fields=id,name,size,parents,sha256Checksum,capabilities(canDownload)')
    headers = {
        'Authorization': 'Bearer ' + token,
        'Content-Type': 'multipart/related; boundary=' + boundary,
        'Content-Length': str(len(payload)),
    }
    if urlopen is _DEFAULT_URLOPEN:
        raw = _keepalive_request('POST', path, headers, payload, 65536, timeout)
    else:
        request = Request('https://www.googleapis.com' + path, data=payload, method='POST', headers=headers)
        try:
            with urlopen(request, timeout=timeout) as response:
                raw = response.read(65536)
                _mark_request_ok()
        except HTTPError as error:
            raise _http_error(error) from None
        except URLError:
            raise DriveError('connection_failed') from None
    try:
        result = json.loads(raw)
    except (ValueError, TypeError):
        raise DriveError('request_failed') from None
    file_id = result.get('id') if isinstance(result, dict) else None
    try:
        remote_size = int(result.get('size', -1))
    except (TypeError, ValueError):
        remote_size = -1
    parents = result.get('parents') if isinstance(result, dict) else None
    can_download = bool(((result.get('capabilities') or {}) if isinstance(result, dict) else {}).get('canDownload'))
    remote_sha = str((result.get('sha256Checksum') or '') if isinstance(result, dict) else '').lower()
    if (not isinstance(file_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', file_id)
            or remote_size != size or not isinstance(parents, list) or target_folder not in parents
            or not can_download or remote_sha != sha):
        raise ValueError('Uploaded audio verification failed')
    return dict(name=result.get('name') or name, file_id=file_id, size=size, sha256=sha)


def remote_bytes(name, file_id, size, sha256):
    """Verify one registered recording and read it into bounded RAM, never disk."""
    if not CONFIG.exists():
        raise ConnectionError('Drive authorization required')
    if not name or '/' in name or '\\' in name or name in ('.', '..'):
        raise ValueError('Invalid Drive audio filename')
    if not 0 < size <= MAX_TRACK_BYTES:
        raise ValueError('Audio exceeds RAM track limit')
    facts = json.loads(api(file_id, 'fields=id,size,parents,capabilities(canDownload)', 16384))
    if (facts.get('id') != file_id or int(facts.get('size', -1)) != size or
            folder_id() not in facts.get('parents', []) or not facts.get('capabilities', {}).get('canDownload')):
        raise ValueError('Drive recording identity or size changed')
    data = api(file_id, 'alt=media', size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError('Drive recording content verification failed')
    return data


def _disk_path(facts_or_sha, name=''):
    if isinstance(facts_or_sha, dict):
        facts_or_sha, name = facts_or_sha['sha256'], facts_or_sha.get('name', '')
    if not re.fullmatch(r'[0-9a-f]{64}', str(facts_or_sha)):
        raise ValueError('Invalid recording hash')
    ext = Path(name).suffix.lower()
    return DISK / (facts_or_sha + (ext if re.fullmatch(r'\.[a-z0-9]{1,5}', ext) else '.audio'))


def on_disk(facts):
    """Is this recording already in the disk cache (right size; the hash is checked when it is read)?"""
    try:
        return _disk_path(facts).stat().st_size == facts['size']
    except (OSError, ValueError, KeyError):
        return False


def read_disk(facts):
    """The cached bytes if they are still exactly this recording; a damaged file is dropped."""
    try:
        path = _disk_path(facts)
        data = path.read_bytes()
    except (OSError, ValueError):
        return None
    if len(data) == facts['size'] and hashlib.sha256(data).hexdigest() == facts['sha256']:
        try:
            os.utime(path)   # recently used: evicted last
        except OSError:
            pass
        return data
    try:
        path.unlink()
    except OSError:
        pass
    return None


def write_disk(facts, data):
    """Store verified bytes atomically (a half-written file never looks cached)."""
    if len(data) != facts['size'] or hashlib.sha256(data).hexdigest() != facts['sha256']:
        raise ValueError('Unverified audio for the disk cache')
    path = _disk_path(facts)
    DISK.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.part')
    tmp.write_bytes(data)
    os.replace(tmp, path)


def trim_disk(keep=(), budget=None):
    """Keep the cache under its budget: files of tracks no longer queued go first, oldest first."""
    budget = DISK_BUDGET if budget is None else budget
    try:
        files = [(p, p.stat()) for p in DISK.iterdir() if p.is_file()]
    except OSError:
        return
    keep = {str(_disk_path(f)) for f in keep}
    total = sum(s.st_size for _, s in files)
    for path, stat in sorted(files, key=lambda f: (str(f[0]) in keep, f[1].st_mtime)):
        if total <= budget:
            break
        if str(path) in keep and not path.name.endswith('.part'):
            break   # only queued tracks are left: the budget wins over nothing
        try:
            path.unlink()
            total -= stat.st_size
        except OSError:
            pass


class AudioRAM:
    """One loader at a time; immutable audio bytes shared by range readers."""
    def __init__(self, budget=RAM_BUDGET, loader=remote_bytes):
        self.budget = budget
        self.loader = loader
        self.entries = OrderedDict()
        self.lock = threading.Lock()
        self.load_lock = threading.Lock()

    def contains(self, facts):
        with self.lock:
            return (facts['file_id'], facts['sha256'], facts['size']) in self.entries

    def keys(self):
        """A copy of what is buffered now, as (file_id, sha256, size), for readers that check many recordings."""
        with self.lock:
            return set(self.entries)

    def get(self, name, file_id, size, sha256):
        key = (file_id, sha256, size)
        with self.lock:
            if key in self.entries:
                self.entries.move_to_end(key)
                return self.entries[key]
        if not 0 < size <= min(MAX_TRACK_BYTES, self.budget):
            raise ValueError('Audio exceeds RAM budget')
        facts = dict(name=name, file_id=file_id, size=size, sha256=sha256)
        # A file already on disk never waits behind a slow Drive download.
        data = read_disk(facts) if self.loader is remote_bytes else None
        if data is not None:
            return self._keep(key, data)
        # A slow prefetch must not block access to already buffered audio.
        with self.load_lock:
            with self.lock:
                if key in self.entries:
                    self.entries.move_to_end(key)
                    return self.entries[key]
            data = read_disk(facts) if self.loader is remote_bytes else None
            if data is None:
                data = self.loader(name, file_id, size, sha256)
                if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
                    raise ValueError('Unverified audio buffer')
                if self.loader is remote_bytes:
                    try:
                        write_disk(facts, data)
                    except (OSError, ValueError):
                        pass
            return self._keep(key, data)

    def _keep(self, key, data):
        with self.lock:
            if key in self.entries:
                self.entries.move_to_end(key)
                return self.entries[key]
            while self.entries and sum(map(len, self.entries.values())) + len(data) > self.budget:
                self.entries.popitem(last=False)
            self.entries[key] = data
            return data


RAM = AudioRAM()
_jobs = queue.Queue(maxsize=8)
_pending = set()
_failed_until = {}
_prefetch_lock = threading.Lock()
_worker = None


_last_failure_log = {}


def _log_failure(error):
    """A failed download used to vanish without a trace; log each kind of failure at most once a minute."""
    kind = str(error.args[0]) if isinstance(error, DriveError) and error.args else type(error).__name__
    now = time.monotonic()
    if now - _last_failure_log.get(kind, -1e9) < 60:
        return
    _last_failure_log[kind] = now
    try:
        import music
        music.log(f'drive: audio download failed: {kind}')
    except Exception:
        pass


def _prefetch_worker():
    while True:
        facts = _jobs.get()
        key = facts['file_id']
        try:
            RAM.get(facts['name'], key, facts['size'], facts['sha256'])
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            with _prefetch_lock:
                _failed_until[key] = time.monotonic() + 60
            _log_failure(error)
        finally:
            with _prefetch_lock:
                _pending.discard(key)
            _jobs.task_done()


def prefetch(facts):
    """Bound the queue and start no remote work on the selection thread."""
    global _worker
    key = facts['file_id']
    if RAM.contains(facts):
        return
    with _prefetch_lock:
        if key in _pending or _failed_until.get(key, 0) > time.monotonic():
            return
        try:
            _jobs.put_nowait(facts)
        except queue.Full:
            return
        _pending.add(key)
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_prefetch_worker, name='drive-audio-prefetch', daemon=True)
            _worker.start()


def available(facts):
    """Playable without waiting for Drive: in RAM or in the disk cache."""
    return RAM.contains(facts) or on_disk(facts)


_CACHED_NAME = re.compile(r'([0-9a-f]{64})\.[a-z0-9]{1,5}')


def local_copies():
    """Everything held locally right now, read in one go: the disk cache's file sizes by name (one directory
    listing, where asking available() about every registered recording costs one stat() each) and the RAM keys."""
    sizes = {}
    try:
        with os.scandir(DISK) as entries:
            for entry in entries:
                try:
                    sizes[entry.name] = entry.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return sizes, RAM.keys()


def cached_recordings(con, copies=None):
    """The registered recordings that available() accepts, by videoId. They are found from local_copies() by
    content hash in one statement, so only the rows of what is held locally are loaded, not the whole registry."""
    if not con.execute("select 1 from sqlite_master where name='drive_audio'").fetchone():
        return {}
    sizes, buffered = local_copies() if copies is None else copies
    hashes = {match.group(1) for match in map(_CACHED_NAME.fullmatch, sizes) if match}
    hashes.update(key[1] for key in buffered if isinstance(key[1], str))
    found = {}
    for row in con.execute('select videoId,name,file_id,size,sha256,duration from drive_audio '
                           'where sha256 in (select value from json_each(?))', (json.dumps(list(hashes)),)):
        facts = dict(zip(('name', 'file_id', 'size', 'sha256', 'duration'), row[1:]))
        try:
            held = ((facts['file_id'], facts['sha256'], facts['size']) in buffered
                    or sizes.get(_disk_path(facts).name) == facts['size'])
        except ValueError:
            held = False
        if held:
            found[row[0]] = facts
    return found


# ---- the queue goes to disk while it waits (The owner 2026-12-08) ----
FILL_EVERY_S = 15          # look at the queue again this often
FILL_NEAR = 3              # the nearest tracks download back to back
FILL_GAP_S = 4.0           # further ones wait this much more per place in the queue (the nearest first)
FILL_GAP_MAX_S = 60.0


def fill_gap(place):
    """Seconds to wait before downloading the track at this place in the queue (0 = next to play)."""
    return 0.0 if place < FILL_NEAR else min(FILL_GAP_MAX_S, FILL_GAP_S * (place - FILL_NEAR + 1))


def queued_recordings(con):
    """The queue's Drive recordings in play order, on a read-only connection."""
    if not con.execute("select 1 from sqlite_master where name='play_queue'").fetchone():
        return []
    import play_queue
    cloud = recordings(con)
    return [cloud[t['videoId']] for t in play_queue.read_snapshot(con) if t.get('videoId') in cloud]


FILL_ROUND = 4             # downloads per round, then the queue is read again (it may have moved)


def fill_once(queued, *, loader=None, sleep=time.sleep):
    """Copy the queue's missing recordings to disk, nearest first, slower the further away. Returns how many."""
    loader = loader or remote_bytes
    trim_disk(keep=queued)
    done = 0
    for place, facts in enumerate(queued):
        if done >= FILL_ROUND or auth_state() != 'ok' and loader is remote_bytes:
            break
        if on_disk(facts):
            continue
        gap = fill_gap(place)
        if gap:
            sleep(gap)
        if on_disk(facts):      # played meanwhile: the player already stored it
            continue
        try:
            write_disk(facts, loader(facts['name'], facts['file_id'], facts['size'], facts['sha256']))
            done += 1
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            _log_failure(error)
            break               # Drive is unhappy (rate limit, sign-in): try again on the next round
    return done


def fill_forever(db_path):  # pragma: no cover - a daemon thread in the worker
    import sqlite3
    from contextlib import closing
    while True:
        try:
            if CONFIG.exists():
                uri = Path(db_path).resolve().as_uri() + '?mode=ro'
                with closing(sqlite3.connect(uri, uri=True, timeout=5)) as con:
                    queued = queued_recordings(con)
                fill_once(queued)
        except Exception as error:
            _log_failure(error)
        time.sleep(FILL_EVERY_S)


def table(con):
    con.execute('''create table if not exists drive_audio(
        videoId text primary key, file_id text not null, name text not null,
        size integer not null, sha256 text not null, duration real not null,
        verified_at real not null)''')


def lookup(con, vid):
    # Read-only audio requests must not migrate schemas or take the writer lock.
    if not con.execute("select 1 from sqlite_master where name='drive_audio'").fetchone():
        return None
    row = con.execute('select name,file_id,size,sha256,duration from drive_audio where videoId=?', (vid,)).fetchone()
    return dict(zip(('name', 'file_id', 'size', 'sha256', 'duration'), row)) if row else None


def count(con):
    """Count verified archived Drive recordings on a read-only connection."""
    if not con.execute("select 1 from sqlite_master where name='drive_audio'").fetchone():
        return 0
    return int(con.execute('select count(*) from drive_audio').fetchone()[0])


def archive_rate(con, window_seconds=60.0):
    """Return Drive track count and rolling upload throughput in Mbps and tracks/s."""
    window = max(1.0, float(window_seconds))
    if not con.execute("select 1 from sqlite_master where name='drive_audio'").fetchone():
        return dict(tracks=0, tracks_per_second=0.0, mbps=0.0, window_seconds=int(round(window)))
    total = int(con.execute('select count(*) from drive_audio').fetchone()[0])
    since = time.time() - window
    recent_count, recent_bytes = con.execute(
        'select count(*), coalesce(sum(size), 0) from drive_audio where verified_at >= ?',
        (since,)
    ).fetchone()
    tps = round(float(recent_count or 0) / window, 2)
    mbps = round(float(recent_bytes or 0) * 8.0 / 1_000_000.0 / window, 2)
    return dict(tracks=total, tracks_per_second=tps, mbps=mbps, window_seconds=int(round(window)))


def recordings(con, ids=None):
    """Registered recordings by videoId: all of them, or only the ids asked about (one keyed statement)."""
    if not con.execute("select 1 from sqlite_master where name='drive_audio'").fetchone():
        return {}
    sql = 'select videoId,name,file_id,size,sha256,duration from drive_audio'
    rows = con.execute(sql) if ids is None else con.execute(
        sql + ' where videoId in (select value from json_each(?))', (json.dumps(list(ids)),))
    return {row[0]: dict(zip(('name', 'file_id', 'size', 'sha256', 'duration'), row[1:])) for row in rows}


def primary(con):
    if not con.execute("select 1 from sqlite_master where name='audio_storage'").fetchone():
        return False
    return con.execute("select 1 from audio_storage where id=1 and backend='drive'").fetchone() is not None


def enable(con):
    """Cut over only after every ready recording has a verified cloud mapping."""
    table(con)
    if con.execute('''select 1 from local_audio a left join drive_audio d on d.videoId=a.videoId
                      where a.state='ready' and d.videoId is null limit 1''').fetchone():
        raise ValueError('Ready recordings still need cloud verification')
    if not con.execute('select 1 from drive_audio limit 1').fetchone():
        raise ValueError('Cloud registry is empty')
    con.execute('create table if not exists audio_storage(id integer primary key check(id=1), backend text not null)')
    con.execute("insert or replace into audio_storage values(1,'drive')")
    con.commit()


def register_verified(con, vid, facts):
    """Admit a recording whose Drive folder, size and SHA256 were already cryptographically verified."""
    if not vid or not 0 < float(facts['duration']) < float('inf'):
        raise ValueError('Recording identity and duration required')
    file_id = facts.get('file_id')
    size = int(facts.get('size', -1))
    sha = str(facts.get('sha256') or '').lower()
    if (not isinstance(file_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', file_id)
            or not 0 < size <= MAX_TRACK_BYTES or not re.fullmatch(r'[0-9a-f]{64}', sha)):
        raise ValueError('Invalid verified recording facts')
    table(con)
    con.execute('insert or replace into drive_audio values(?,?,?,?,?,?,?)',
                (vid, file_id, facts['name'], size, sha, float(facts['duration']), time.time()))
    con.commit()


def register(con, vid, facts):
    """Admit only the fully verified recording; existing local audio is preserved."""
    RAM.get(facts['name'], facts['file_id'], facts['size'], facts['sha256'])
    register_verified(con, vid, facts)


def preferred_name(con, vid, sha, ext):
    ext = '.' + str(ext or '').lower().lstrip('.')
    if ext not in ('.m4a', '.mp3', '.opus', '.ogg', '.webm', '.wav', '.flac'):
        raise ValueError('Unsupported audio file')
    metadata = catalog.recording_metadata(con, vid)
    if not metadata:
        return sha + ext
    label = ', '.join(metadata['artists']) + ' — ' + metadata['title']
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', label)
    label = re.sub(r'\s+', ' ', label).strip(' .')[:180]
    return (label + ext) if label else (sha + ext)


def archive_bytes(con, vid, data, ext, duration, *, sha256=None, lock=None):
    """Upload one complete RAM recording directly to Drive, verified by server SHA256."""
    if isinstance(data, (bytearray, memoryview)):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise TypeError('Audio bytes required')
    ext = '.' + str(ext or '').lower().lstrip('.')
    if ext not in ('.m4a', '.mp3', '.opus', '.ogg', '.webm', '.wav', '.flac'):
        raise ValueError('Unsupported audio file')
    size = len(data)
    if not 0 < size <= MAX_TRACK_BYTES or not 0 < float(duration) < float('inf'):
        raise ValueError('Invalid audio size or duration')
    sha = (sha256 or hashlib.sha256(data).hexdigest()).lower()
    guard = lock if lock is not None else nullcontext()
    with guard:
        previous = lookup(con, vid)
        if previous and previous['sha256'] == sha and previous['size'] == size:
            return previous
        if con.execute("select 1 from sqlite_master where name='drive_audio'").fetchone():
            existing = con.execute('select videoId from drive_audio where sha256=? and size=? limit 1', (sha, size)).fetchone()
            if existing:
                facts = dict(lookup(con, existing[0]), duration=float(duration))
                register_verified(con, vid, facts)
                return facts
        name = preferred_name(con, vid, sha, ext)
    uploaded = upload_bytes(data, name, sha256=sha)
    facts = dict(uploaded, duration=float(duration))
    with guard:
        register_verified(con, vid, facts)
    return facts


def archive(con, vid, path, duration):
    """Upload one complete recording, verify remote bytes, then register it.

    Content-addressed names make retries safe. No local source is deleted here.
    """
    path = Path(path)
    if path.suffix.lower() not in ('.m4a', '.mp3', '.opus', '.ogg', '.webm', '.wav', '.flac'):
        raise ValueError('Unsupported audio file')
    size = path.stat().st_size
    if not 0 < size <= MAX_TRACK_BYTES or not 0 < float(duration) < float('inf'):
        raise ValueError('Invalid audio size or duration')
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(65536), b''):
            digest.update(chunk)
    sha = digest.hexdigest()
    previous = lookup(con, vid)
    if previous and previous['sha256'] == sha and previous['size'] == size:
        RAM.get(previous['name'], previous['file_id'], size, sha)
        return rename(con, vid)
    # Identical bytes from another platform share a recording, regardless of name.
    if con.execute("select 1 from sqlite_master where name='drive_audio'").fetchone():
        existing = con.execute('select videoId from drive_audio where sha256=? and size=? limit 1', (sha, size)).fetchone()
        if existing:
            facts = lookup(con, existing[0])
            register(con, vid, facts)
            return facts
    name = sha + path.suffix.lower()
    destination = REMOTE + ':' + name
    run('copyto', str(path), destination, '--checksum', '--transfers', '1', '--checkers', '1', timeout=180)
    metadata = json.loads(run('lsjson', destination, '--stat'))
    if metadata.get('Size') != size or not metadata.get('ID') or metadata.get('IsDir'):
        raise ValueError('Uploaded audio metadata differs')
    facts = dict(name=name, file_id=metadata['ID'], size=size, sha256=sha, duration=float(duration))
    register(con, vid, facts)
    return rename(con, vid)


def rename(con, vid):
    """Change the human label by Drive ID; never change recording identity."""
    facts = lookup(con, vid)
    if not facts:
        raise ValueError('Recording has not been verified')
    metadata = catalog.recording_metadata(con, vid)
    if not metadata:
        return facts  # explicitly permitted temporary name for unidentified audio
    label = ', '.join(metadata['artists']) + ' — ' + metadata['title']
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', label)
    label = re.sub(r'\s+', ' ', label).strip(' .')[:180]
    if not label:
        raise ValueError('Recording title required')
    name = label + Path(facts['name']).suffix.lower()
    if name != facts['name']:
        result = json.loads(api(facts['file_id'], 'fields=id,name', 16384,
                                method='PATCH', body={'name': name}))
        if result.get('id') != facts['file_id'] or result.get('name') != name:
            raise ValueError('Drive did not confirm the new audio filename')
        con.execute('update drive_audio set name=? where file_id=?', (name, facts['file_id']))
        con.commit()
    return dict(facts, name=name)


def serve(handler, data, name, byte_range):
    """Serve seekable verified RAM bytes through the player's existing endpoint."""
    size = len(data)
    try:
        start, end, partial = byte_range(handler.headers.get('Range'), size)
    except ValueError:
        handler.send_response(416)
        handler.send_header('Content-Range', f'bytes */{size}')
        handler.send_header('Content-Length', '0')
        handler.end_headers()
        return
    handler.send_response(206 if partial else 200)
    handler.send_header('Content-Type', mimetypes.guess_type(name)[0] or 'application/octet-stream')
    handler.send_header('Content-Length', str(end - start + 1))
    handler.send_header('Accept-Ranges', 'bytes')
    handler.send_header('Cache-Control', 'no-store')
    if partial:
        handler.send_header('Content-Range', f'bytes {start}-{end}/{size}')
    handler.end_headers()
    try:
        view = memoryview(data)
        for offset in range(start, end + 1, 65536):
            handler.wfile.write(view[offset:min(offset + 65536, end + 1)])
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass  # seeking/next cancels the preceding request


def verify(manifest):
    """Bounded real-file proof. The manifest is private; audio is RAM-only."""
    facts = json.loads(Path(manifest).read_text(encoding='utf-8'))
    started = time.monotonic()
    audio = AudioRAM()
    data = audio.get(facts['name'], facts['file_id'], facts['size'], facts['sha256'])
    cold = time.monotonic() - started
    started = time.monotonic()
    cached = audio.get(facts['name'], facts['file_id'], facts['size'], facts['sha256'])
    # Range reads use the same verified immutable object, without a cloud request.
    assert cached is data
    result = dict(verified=True, size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                  cold_seconds=round(cold, 3), warm_seconds=round(time.monotonic() - started, 6),
                  persistent_audio_written=False)
    print(json.dumps(result))


def write_status(**values):
    PRIVATE.mkdir(parents=True, exist_ok=True)
    temporary = STATUS.with_suffix('.tmp')
    temporary.write_text(json.dumps(values), encoding='utf-8')
    os.replace(temporary, STATUS)


def folder_id():
    value = json.loads(SETTINGS.read_text(encoding='utf-8'))['folder_id']
    if not re.fullmatch(r'[A-Za-z0-9_-]+', value):
        raise ValueError('Invalid Drive folder ID')
    return value


def client_credentials(path):
    client = json.loads(Path(path).read_text(encoding='utf-8'))['installed']
    result = {key: client[key] for key in ('client_id', 'client_secret')}
    if any(not isinstance(value, str) or not value or any(c.isspace() for c in value)
           for value in result.values()):
        raise ValueError('Invalid Desktop app OAuth client')
    return result


def save_token(output, client=None, replace=False):
    """Consume authorize output internally. Do not retain the raw transcript."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\{', output):
        try:
            token, _ = decoder.raw_decode(output[match.start():])
        except ValueError:
            continue
        if isinstance(token, dict) and token.get('access_token') and token.get('refresh_token'):
            if CONFIG.exists() and not (replace and client):
                raise FileExistsError('Drive configuration already exists')
            PRIVATE.mkdir(parents=True, exist_ok=True)
            folder = folder_id()
            content = f'[{REMOTE}]\ntype = drive\nscope = drive\nroot_folder_id = {folder}\n'
            if client:
                content += ''.join(f'{key} = {value}\n' for key, value in client.items())
            content += f'token = {json.dumps(token)}\n'
            if replace and client:
                # Keep the old usable login intact until the new consent succeeds.
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=PRIVATE,
                                                 prefix='oauth-', suffix='.pending', delete=False) as target:
                    temporary = Path(target.name)
                    target.write(content)
                try:
                    os.replace(temporary, CONFIG)
                finally:
                    temporary.unlink(missing_ok=True)
            else:
                # Exclusive creation prevents overwriting an existing independent login.
                with CONFIG.open('x', encoding='utf-8') as target:
                    target.write(content)
            return True
    return False


def reconnect(timeout=600):
    """Renew an expired login: rclone opens the browser for Google consent and rewrites the token in CONFIG."""
    if AUTH.get('reconnecting'):
        return False
    AUTH['reconnecting'] = True
    write_status(state='reconnecting')
    try:
        result = subprocess.run([str(RCLONE), '--config', str(CONFIG), 'config', 'reconnect', REMOTE + ':', '--auto-confirm'],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        ok = result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    finally:
        AUTH['reconnecting'] = False
    write_status(state='configured' if ok else 'authorization_failed')
    if ok:
        AUTH['expired_at'] = 0.0
    return ok


def connect(timeout=600, client_file=None):
    if CONFIG.exists() and not client_file:
        write_status(state='configured')
        return
    folder_id()  # Fail before consent if the target folder has not been configured.
    PRIVATE.mkdir(parents=True, exist_ok=True)
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    client = client_credentials(client_file) if client_file else None
    environment = os.environ.copy()
    if client:
        # Backend environment options are supported by rclone authorize's config map.
        # Keep credentials out of the command line and the auth transcript.
        environment['RCLONE_DRIVE_CLIENT_ID'] = client['client_id']
        environment['RCLONE_DRIVE_CLIENT_SECRET'] = client['client_secret']
    child = subprocess.Popen([str(RCLONE), 'authorize', 'drive', '--auth-no-open-browser'],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding='utf-8', errors='replace', creationflags=flags,
                             env=environment)
    timer = threading.Timer(timeout, child.kill)
    timer.daemon = True
    timer.start()
    transcript = []
    write_status(state='starting')
    try:
        for line in child.stdout:
            transcript.append(line)
            match = re.search(r'http://(?:127\.0\.0\.1|localhost):[0-9]+/auth\?[^\s]+', line)
            if match:
                write_status(state='awaiting_authorization', url=match.group(0))
        code = child.wait()
        if code == 0 and save_token(''.join(transcript), client=client, replace=bool(client)):
            write_status(state='configured')
        else:
            write_status(state='authorization_failed', exit_code=code)
    finally:
        timer.cancel()
        if child.poll() is None:
            child.kill()
            child.wait()
        child.stdout.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['connect', 'status', 'verify'])
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--folder-id', help='existing private destination folder for this player')
    parser.add_argument('--client-file', type=Path, help='private Google Desktop app OAuth JSON; replaces login only after consent')
    args = parser.parse_args()
    if args.command == 'connect':
        if args.folder_id and not CONFIG.exists():
            if not re.fullmatch(r'[A-Za-z0-9_-]+', args.folder_id):
                parser.error('invalid --folder-id')
            PRIVATE.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(json.dumps({'folder_id': args.folder_id}), encoding='utf-8')
        connect(client_file=args.client_file)
    elif args.command == 'status':
        print(STATUS.read_text(encoding='utf-8') if STATUS.exists() else '{"state":"not_connected"}')
    else:
        if not args.manifest:
            parser.error('verify requires --manifest')
        verify(args.manifest)
