"""Continuous recommendation discovery and routed audio archiving.

Account credentials fetch metadata only. Audio uses an owned Route Provider
lease without account cookies. SQLite and all evidence stay on this PC.
"""
from collections import deque
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
from urllib.request import urlopen

try:
    import psutil
except ImportError:
    psutil = None

import player_paths
import catalog
import audio_features
import audio_staging
import drive_audio
import ffmpeg_tool
import intro
import local_audio
import music
import platform_scope
import route_gateway
import source_graph

DOMAINS = ('youtube.com', 'googlevideo.com', 'youtubei.googleapis.com', 'ytimg.com',
           'ggpht.com', 'googleusercontent.com', 'google.com')
SOUNDCLOUD_DOMAINS = ('soundcloud.com', 'sndcdn.com', 'api-v2.soundcloud.com')
MIN_ARCHIVE_WORKERS = 4
DEFAULT_ARCHIVE_WORKERS = 24
MAX_ARCHIVE_WORKERS = 48
DEFAULT_INFLIGHT_BUDGET = 256 * 1024 * 1024
INITIAL_TRACK_ESTIMATE = 4 * 1024 * 1024
MIN_FREE_RAM_GROW = 800 * 1024 * 1024
MIN_FREE_RAM_SHRINK = 600 * 1024 * 1024
TARGET_MAX_UPLOAD_RATE = 3.2
UPLOAD_MIN_INTERVAL = 0.25
STEP_UP_INTERVAL = 12.0
STEP_DOWN_COOLDOWN = 10.0
BOT_COOLDOWN_SECONDS = 600.0
PROXY_COOLDOWN_SECONDS = 180.0
STATUS_REFRESH_SECONDS = 15.0
VIDEO_UNAVAILABLE_RETRY_SECONDS = 3600.0
_DECODE_SEM = threading.Semaphore(6)
_owner = threading.Lock()


class RouteSelector:
    """Rank healthy Request Gateway routes by speed/load and cool down bot-blocked or flaky routes."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._providers = []
        self._refreshed_at = 0.0
        self._active = {}
        self._provider_cooldown = {}
        self._service_cooldown = {}
        self._service_bot_streak = {}

    def _refresh(self, hub):
        now = self.clock()
        with self._lock:
            if self._providers and now - self._refreshed_at < STATUS_REFRESH_SECONDS:
                return
        status_fn = getattr(hub, 'status', None)
        if not callable(status_fn):
            return
        try:
            snapshot = status_fn()
        except Exception:
            return
        items = snapshot.get('providers') if isinstance(snapshot, dict) else None
        if not isinstance(items, list):
            return
        parsed = []
        for p in items:
            if not isinstance(p, dict) or not p.get('healthy') or not p.get('available'):
                continue
            if p.get('auto_select') is False:
                continue
            pid = p.get('id')
            if not isinstance(pid, str) or not pid:
                continue
            speed = (p.get('speed') or {}).get('download_mbps')
            try:
                mbps = float(speed) if speed is not None else 1.0
            except (TypeError, ValueError):
                mbps = 1.0
            latency = p.get('latency_ms')
            try:
                lat = float(latency) if latency is not None else 2000.0
            except (TypeError, ValueError):
                lat = 2000.0
            parsed.append(dict(id=pid, service=str(p.get('service') or ''), mbps=mbps, latency=lat))
        with self._lock:
            self._providers = parsed
            self._refreshed_at = self.clock()

    def pick(self, hub):
        self._refresh(hub)
        now = self.clock()
        with self._lock:
            candidates = [
                p for p in self._providers
                if self._provider_cooldown.get(p['id'], 0.0) <= now
                and self._service_cooldown.get(p['service'], 0.0) <= now
            ]
            if not candidates:
                return 'auto', ''
            # Prefer routes >= 1.0 Mbps when enough fast routes are available.
            fast = [p for p in candidates if p['mbps'] >= 1.0]
            pool = fast if len(fast) >= 8 else candidates
            best = min(pool, key=lambda p: (self._active.get(p['id'], 0), -p['mbps'], p['latency']))
            self._active[best['id']] = self._active.get(best['id'], 0) + 1
            return best['id'], best['service']

    def release(self, provider_id):
        if not provider_id or provider_id == 'auto':
            return
        with self._lock:
            cur = self._active.get(provider_id, 0)
            if cur <= 1:
                self._active.pop(provider_id, None)
            else:
                self._active[provider_id] = cur - 1

    def record_success(self, provider_id, service=''):
        if not provider_id or provider_id == 'auto':
            return
        with self._lock:
            self._provider_cooldown.pop(provider_id, None)
            if service:
                self._service_bot_streak[service] = 0

    def record_failure(self, provider_id, service='', kind='proxy'):
        if not provider_id or provider_id == 'auto':
            return
        now = self.clock()
        with self._lock:
            if kind == 'bot':
                self._provider_cooldown[provider_id] = now + BOT_COOLDOWN_SECONDS
                if service:
                    streak = self._service_bot_streak.get(service, 0) + 1
                    self._service_bot_streak[service] = streak
                    if streak >= 2 and self._service_cooldown.get(service, 0.0) <= now:
                        self._service_cooldown[service] = now + BOT_COOLDOWN_SECONDS
                        music.log(f'recommendations: cooling down bot-blocked route service {service} for {int(BOT_COOLDOWN_SECONDS)}s')
            else:
                self._provider_cooldown[provider_id] = now + PROXY_COOLDOWN_SECONDS


def _classify_download_error(error):
    text = str(error or '').casefold()
    if 'not a bot' in text or 'sign in to confirm' in text and 'age' not in text:
        return 'bot'
    if any(token in text for token in (
        'proxy', 'tunnel', 'timed out', 'timeout', 'connection reset',
        'unable to download api page', 'temporary failure', 'eof occurred',
        'remotedisconnected', 'connection aborted', '502', '503', '504',
    )) or isinstance(error, (TimeoutError, ConnectionError)):
        return 'proxy'
    if any(token in text for token in (
        'video unavailable', 'private video', 'members-only', 'confirm your age',
        'age-restricted', 'copyright', 'has been removed', 'account associated with this video',
        'no longer available', 'premieres in', 'live event will begin', 'not available in your country',
        'exceeds byte budget', 'download duration differs',
    )):
        return 'video_unavailable'
    return 'other'


def _system_available_ram():
    if psutil is None:
        return None
    try:
        return int(psutil.virtual_memory().available)
    except OSError:
        return None


class AdaptiveController:
    """AIMD concurrency + in-flight RAM byte-budget + Drive upload pacer."""

    def __init__(self, initial=DEFAULT_ARCHIVE_WORKERS, minimum=MIN_ARCHIVE_WORKERS,
                 maximum=MAX_ARCHIVE_WORKERS, inflight_budget=DEFAULT_INFLIGHT_BUDGET,
                 ram_probe=_system_available_ram, upload_interval=UPLOAD_MIN_INTERVAL,
                 clock=time.monotonic):
        self.minimum = max(1, int(minimum))
        self.maximum = max(self.minimum, int(maximum))
        self.target = max(self.minimum, min(self.maximum, int(initial)))
        self.inflight_budget = max(drive_audio.MAX_TRACK_BYTES, int(inflight_budget))
        self.ram_probe = ram_probe
        self.upload_interval = max(0.0, float(upload_interval))
        self.clock = clock
        self._cond = threading.Condition()
        self.active = 0
        self.inflight_bytes = 0
        now = clock()
        self._started = now
        self._last_step_up = now
        self._last_step_down = now - STEP_DOWN_COOLDOWN
        self._last_congestion = now - 60.0
        self._next_upload_at = now
        self._success_times = deque()
        self._route_unknown_times = deque()
        self._cached_ram = None
        self._cached_ram_at = 0.0

    def _free_ram(self):
        if not self.ram_probe:
            return None
        now = self.clock()
        if now - self._cached_ram_at >= 2.0 or self._cached_ram is None:
            self._cached_ram = self.ram_probe()
            self._cached_ram_at = now
        return self._cached_ram

    def _log_resize(self, old, new, reason, rate=None, free_ram=None):
        parts = [reason]
        if rate is not None:
            parts.append(f'rate={rate:.2f}/s')
        parts.append(f'inflight={round(self.inflight_bytes / 1048576)}MiB')
        if free_ram is not None:
            parts.append(f'free_ram={round(free_ram / 1048576)}MiB')
        music.log(f'recommendations: adaptive workers {old} -> {new} ({", ".join(parts)})')

    def _shrink_locked(self, reason, free_ram=None):
        now = self.clock()
        self._last_congestion = now
        if now - self._last_step_down < STEP_DOWN_COOLDOWN:
            return False
        if self.target <= self.minimum:
            return False
        old = self.target
        new = max(self.minimum, int(old * 0.7))
        if new >= old:
            new = max(self.minimum, old - 1)
        self.target = new
        self._last_step_down = now
        self._last_step_up = now
        self._log_resize(old, new, reason, free_ram=free_ram)
        return True

    def acquire_slot(self, stop, estimate=INITIAL_TRACK_ESTIMATE):
        est = max(0, int(estimate))
        with self._cond:
            while not stop.is_set():
                free_ram = self._free_ram()
                if free_ram is not None and free_ram < MIN_FREE_RAM_SHRINK:
                    self._shrink_locked('low_ram', free_ram)
                ram_ok = (free_ram is None) or (free_ram >= MIN_FREE_RAM_SHRINK - 100 * 1024 * 1024)
                budget_ok = (self.inflight_bytes + est <= self.inflight_budget)
                if self.active == 0 or (self.active < self.target and budget_ok and ram_ok):
                    self.active += 1
                    self.inflight_bytes += est
                    return [est]
                self._cond.wait(timeout=0.5)
        return None

    def update_bytes(self, handle, actual_bytes):
        if handle is None:
            return
        size = max(0, int(actual_bytes))
        with self._cond:
            delta = size - handle[0]
            self.inflight_bytes = max(0, self.inflight_bytes + delta)
            handle[0] = size
            if delta < 0:
                self._cond.notify_all()

    def release_slot(self, handle):
        if handle is None:
            return
        with self._cond:
            self.active = max(0, self.active - 1)
            self.inflight_bytes = max(0, self.inflight_bytes - handle[0])
            handle[0] = 0
            self._cond.notify_all()

    def pace_upload(self, stop=None):
        if self.upload_interval <= 0:
            return
        with self._cond:
            now = self.clock()
            scheduled = max(now, self._next_upload_at)
            wait = scheduled - now
            self._next_upload_at = scheduled + self.upload_interval
        if wait > 0:
            if stop is not None:
                stop.wait(wait)
            else:
                time.sleep(wait)

    def note_congestion(self, reason):
        with self._cond:
            if reason == 'RouteAcquisitionUnknown':
                now = self.clock()
                self._route_unknown_times.append(now)
                cutoff = now - 30.0
                while self._route_unknown_times and self._route_unknown_times[0] < cutoff:
                    self._route_unknown_times.popleft()
                if len(self._route_unknown_times) < 3:
                    return
                self._route_unknown_times.clear()
            self._shrink_locked(reason, self._free_ram())

    def note_success(self):
        with self._cond:
            now = self.clock()
            self._success_times.append(now)
            cutoff = now - 30.0
            while self._success_times and self._success_times[0] < cutoff:
                self._success_times.popleft()
            if now - self._last_step_up < STEP_UP_INTERVAL:
                return
            if self.target >= self.maximum:
                return
            if now - self._last_congestion < 30.0:
                return
            window = min(30.0, max(1.0, now - self._started))
            rate = len(self._success_times) / window
            free_ram = self._free_ram()
            if (rate < TARGET_MAX_UPLOAD_RATE
                    and self.active >= max(1, int(self.target * 0.75))
                    and self.inflight_bytes < int(self.inflight_budget * 0.75)
                    and (free_ram is None or free_ram >= MIN_FREE_RAM_GROW)):
                old = self.target
                self.target = min(self.maximum, old + 4)
                self._last_step_up = now
                self._log_resize(old, self.target, 'scale_up', rate=rate, free_ram=free_ram)
                self._cond.notify_all()


def settings():
    path = Path(music.HERE, 'state/recommendations/settings.json')
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def archive_worker_bounds():
    cfg = settings()
    try:
        initial = int(cfg.get('archive_workers', DEFAULT_ARCHIVE_WORKERS))
    except (TypeError, ValueError):
        initial = DEFAULT_ARCHIVE_WORKERS
    try:
        maximum = int(cfg.get('max_archive_workers', MAX_ARCHIVE_WORKERS))
    except (TypeError, ValueError):
        maximum = MAX_ARCHIVE_WORKERS
    maximum = max(1, min(MAX_ARCHIVE_WORKERS, maximum))
    initial = max(1, min(maximum, initial))
    minimum = min(MIN_ARCHIVE_WORKERS, initial)
    return minimum, initial, maximum


def archive_worker_count():
    return archive_worker_bounds()[1]


def preparing():
    if 'player' in sys.modules:
        return music.preparation_allowed()
    try:
        with urlopen(player_paths.PLAYER_URL + 'api/alive', timeout=3) as response:
            return json.load(response)['pages'] == 0
    except (OSError, ValueError, KeyError):
        return False


def client():
    return route_gateway.RouteClient(settings().get('route_api_url', route_gateway.DEFAULT_URL))


# Issue #430: from 2026-12-08 every archive attempt ended in RouteAcquisitionUnknown for three weeks, and nothing said
# so: the Drive row kept its large count while the picks grew stale. stall() tells the window (/api/jev-usage) and
# note_stall() tells worker.log, once an hour, when no new recording reached Drive for a day while recordings wait.
STALL_AFTER_S = 24 * 3600
STALL_LOG_EVERY_S = 3600
STALL_KEEP_S = 60.0          # stall() is read on every usage poll; its two reads are kept this long
_last_failure = None         # (time, error name) of the latest failed archive attempt in this worker
_stall_memo = None           # (monotonic time, answer)
_stall_logged = 0.0
_stall_lock = threading.Lock()   # the archive threads share the hourly line


def _note_failure(error, now=None):
    global _last_failure
    _last_failure = (time.time() if now is None else now, type(error).__name__)


def stall(con, now=None):
    """None while new recordings arrive (or nothing waits); else {'days', 'since', 'error'}: whole days since the
    newest recording on Drive, its time, and the latest failure's name (or None). Read-only, two cheap reads."""
    global _stall_memo
    clock = time.monotonic()
    memo = now is None          # an answer for a given moment (tests, the hourly line) is not kept for the polls
    if memo and _stall_memo and clock - _stall_memo[0] < STALL_KEEP_S:
        return _stall_memo[1]
    now = time.time() if now is None else now
    tables = {r[0] for r in con.execute("select name from sqlite_master where type='table' "
                                        "and name in ('recommendation_audio','drive_audio')")}
    answer = None
    if tables == {'recommendation_audio', 'drive_audio'} and _archivable(con):
        newest = con.execute('select max(verified_at) from drive_audio').fetchone()[0]
        if newest is not None and now - float(newest) >= STALL_AFTER_S:
            answer = dict(days=int((now - float(newest)) // 86400), since=float(newest),
                          error=_last_failure[1] if _last_failure else None)
    if memo:
        _stall_memo = (clock, answer)
    return answer


def _archivable(con):
    """Does a recording wait that archive_one would take (its priority and platform filters, any retry time)? Deep
    album and artist rows (priority 4) and rows of switched-off platforms wait for good by design: they are no stall."""
    max_priority = 4 if settings().get('archive_deep_sources') else MAX_AUDIO_PRIORITY
    platforms_sql, platforms = _active_platform_sql()
    return con.execute("select 1 from recommendation_audio where state<>'archived' "
                       f'and priority<=? and {platforms_sql} limit 1', (max_priority, *platforms)).fetchone() is not None


def note_stall(con, now=None):
    """One worker.log line an hour while stall() holds."""
    global _stall_logged
    now = time.time() if now is None else now
    with _stall_lock:
        if now - _stall_logged < STALL_LOG_EVERY_S:
            return None
        _stall_logged = now
    try:
        found = stall(con, now=now)
    except Exception as error:  # the alarm never stops the archive, and never fails unsaid
        music.log('recommendations: stall check failed', type(error).__name__)
        return None
    if found:
        music.log(f"recommendations: no new recording for {found['days']} d while recordings wait"
                  f" (last error {found['error'] or 'unknown'})")
    return found


def ensure(con):
    catalog.ensure(con)
    source_graph.ensure(con)
    local_audio.table(con)
    con.execute('''create table if not exists recommendation_frontier(
        source_id text primary key, kind text not null, source_key text not null,
        metadata_json text not null, next_fetch real not null default 0, error text)''')
    con.execute('''create table if not exists recommendation_source_edges(
        parent_id text not null, child_id text not null, first_seen real not null, last_seen real not null,
        primary key(parent_id,child_id))''')
    con.execute('''create table if not exists recommendation_seen(
        source_id text not null, videoId text not null, observed_at real not null, position integer not null,
        primary key(source_id,videoId,observed_at,position))''')
    con.execute('''create table if not exists recommendation_audio(
        videoId text primary key, state text not null default 'queued', next_attempt real not null default 0,
        request_id text, error text, updated real not null)''')
    columns = {row[1] for row in con.execute('pragma table_info(recommendation_audio)')}
    if 'priority' not in columns:
        con.execute('alter table recommendation_audio add column priority integer not null default 3')
        _backfill_priority(con)
    # No query reads recommendation_audio in (priority, updated) order outside the pending index below (#255), so
    # the old full index only slowed every write; databases made before 2027-01 lose it here.
    con.execute('drop index if exists recommendation_audio_order')
    # archive_one's candidate query reads only rows not yet archived, in this order. Without this partial
    # index every idle poll steps over the whole archive, which only grows, while holding music._lock.
    con.execute("create index if not exists recommendation_audio_pending on recommendation_audio"
                "(priority, updated, videoId) where state<>'archived'")
    root = frontier(con, 'home', 'home', {'title': 'YouTube Music Home'})
    for kind, title in SURFACES:
        frontier(con, kind, kind, {'title': title})
    _queue_active_foreign_pool(con)
    con.commit()
    return root


def queue_foreign(con, video_id, priority=1):
    """Queue an approved Spotify/SoundCloud track for Drive audio archiving (M66)."""
    if not video_id or not video_id.startswith(('sp:', 'sc:')):
        return False
    if not platform_scope.active(platform_scope.of_video(video_id)):
        return False
    if not con.execute("select 1 from sqlite_master where type='table' and name='recommendation_audio'").fetchone():
        return False
    con.execute('''insert into recommendation_audio(videoId,updated,priority) values(?,?,?)
        on conflict(videoId) do update set priority=min(priority, excluded.priority)
        where state<>'archived' ''', (video_id, time.time(), priority))
    return True


def _queue_active_foreign_pool(con):
    """Backfill already-approved Spotify/SoundCloud pool tracks into the Drive archive queue."""
    if not con.execute("select 1 from sqlite_master where type='table' and name='pool'").fetchone():
        return 0
    rows = con.execute("""
        select p.videoId from pool p
        left join local_audio a on a.videoId = p.videoId
        left join recommendation_audio r on r.videoId = p.videoId
        where (p.videoId like 'sp:%' or p.videoId like 'sc:%')
          and coalesce(a.state, '') <> 'ready'
          and r.videoId is null
    """).fetchall()
    queued = 0
    for (vid,) in rows:
        if queue_foreign(con, vid, priority=1):
            queued += 1
    return queued


def _resolve_download(con, vid):
    """Return (download_url, allowed_domains) for a YouTube, Spotify, or SoundCloud id."""
    if not vid.startswith(('sp:', 'sc:', 'tt:')):
        return 'https://music.youtube.com/watch?v=' + vid, DOMAINS
    with music._lock:
        row = con.execute('select title,artists from tracks where videoId=?', (vid,)).fetchone()
        if not row and con.execute("select 1 from sqlite_master where type='table' and name='pool'").fetchone():
            row = con.execute('select title,artists from pool where videoId=?', (vid,)).fetchone()
    title, artists = row if row else ('', '')
    urls = local_audio.audio_sources(con, {'videoId': vid, 'title': title or '', 'artists': artists or ''})
    if not urls:
        raise ValueError('no exact downloadable source')
    url = urls[0]
    domains = SOUNDCLOUD_DOMAINS if local_audio._audio_platform(url) == 'soundcloud' else DOMAINS
    return url, domains


# M47 / M70: fresh personal recommendations go first, both when fetching sources and when archiving audio.
# Lower number = sooner. Deep album/artist nodes are bounded to priority 4 so they do not bloat Drive audio.
SOURCE_PRIORITY = {'home': 0, 'recommendations': 0, 'mix': 1, 'explore': 1, 'charts': 1, 'moods': 2,
                   'playlist': 2, 'album': 4, 'artist': 4}
SURFACE_ROOT_KINDS = frozenset({'home', 'recommendations', 'explore', 'charts', 'moods'})
MAX_AUDIO_PRIORITY = 3
# Additional YouTube Music recommendation surfaces next to Home, and how often each is refreshed.
SURFACES = (('explore', 'YouTube Music Explore'), ('charts', 'YouTube Music Charts'),
            ('moods', 'YouTube Music Moods & genres'))
REFRESH_SECONDS = {'home': 900, 'mix': 6 * 3600, 'explore': 6 * 3600, 'charts': 12 * 3600, 'moods': 24 * 3600,
                   'playlist': 24 * 3600, 'artist': 14 * 86400, 'album': 30 * 86400}
MOOD_PLAYLIST_CATEGORIES = 12   # bounded fan-out per moods refresh


def _order_sql():
    cases = ' '.join(f"when '{kind}' then {rank}" for kind, rank in SOURCE_PRIORITY.items())
    return f'case kind {cases} else 4 end'


def _backfill_priority(con):
    """Once, when the column appears: recordings already seen on Home shelves or in mixes move forward."""
    home = source_graph.register(con, 'youtube', 'home', 'home', 'YouTube Music Home')
    con.execute("""update recommendation_audio set priority=1 where videoId in (
        select s.videoId from recommendation_seen s join recommendation_frontier f on f.source_id=s.source_id
        where f.kind='mix')""")
    con.execute("""update recommendation_audio set priority=0 where videoId in (
        select videoId from recommendation_seen where source_id in (
            select child_id from recommendation_source_edges where parent_id=?))""", (home,))


def frontier(con, kind, key, metadata, parent=None):
    sid = source_graph.register(con, 'youtube', kind, key, metadata.get('title') or key)
    con.execute('''insert into recommendation_frontier(source_id,kind,source_key,metadata_json) values(?,?,?,?)
        on conflict(source_id) do update set metadata_json=excluded.metadata_json''',
                (sid, kind, key, json.dumps(catalog.public_metadata(metadata), ensure_ascii=False)))
    if parent and parent != sid:
        now = time.time()
        con.execute('''insert into recommendation_source_edges values(?,?,?,?)
            on conflict(parent_id,child_id) do update set last_seen=excluded.last_seen''', (parent, sid, now, now))
    return sid


def ingest(con, sid, kind, key, title, rows, metadata):
    """Preserve all attributes, occurrences and source edges before deduping audio."""
    rows = [row for row in rows if isinstance(row, dict)]
    catalog.capture_collection(con, 'youtube', kind, key, title, sid, rows, metadata)
    now = time.time()
    track_columns = {row[1] for row in con.execute('pragma table_info(tracks)')}
    for position, row in enumerate(rows):
        vid = row.get('videoId')
        if isinstance(vid, str) and re.fullmatch(r'[A-Za-z0-9_-]{11}', vid):
            con.execute('insert or ignore into tracks(videoId,title,artists) values(?,?,?)',
                        (vid, row.get('title') or row.get('name'), music.names(row)))
            if 'vtype' in track_columns and row.get('videoType'):
                con.execute('update tracks set vtype=coalesce(vtype,?) where videoId=?', (row['videoType'], vid))
            source_graph.link(con, vid, sid)
            con.execute('insert or ignore into recommendation_seen values(?,?,?,?)', (sid, vid, now, position))
            rank = SOURCE_PRIORITY.get(kind, 3)
            con.execute('''insert into recommendation_audio(videoId,updated,priority) values(?,?,?)
                on conflict(videoId) do update set priority=min(priority, excluded.priority)''', (vid, now, rank))
        pid = row.get('playlistId')
        browse = row.get('browseId')
        if pid:
            frontier(con, 'mix' if pid.startswith('RD') else 'playlist', pid, row, sid)
        elif kind in SURFACE_ROOT_KINDS and isinstance(browse, str) and browse.startswith('MPRE'):
            frontier(con, 'album', browse, row, sid)
        elif kind in SURFACE_ROOT_KINDS and isinstance(browse, str) and browse.startswith('UC'):
            frontier(con, 'artist', browse, row, sid)


def _fetched(con, sid, kind, now):
    """Mark a collected job done, in the same transaction as the last rows it wrote."""
    con.execute('update recommendation_frontier set next_fetch=?,error=null where source_id=?',
                (now + REFRESH_SECONDS.get(kind, 21600), sid))


def collect(con):
    # Every write step runs as `with music._lock, con:`: committed before music._lock is released, rolled back
    # there if it fails. A step left open kept SQLite's write lock while music._lock was free, so the next writer
    # under music._lock (a skip, a queue request) waited out the busy timeout while this thread waited for
    # music._lock to commit (#85).
    now = time.time()
    with music._lock:
        job = con.execute('select source_id,kind,source_key,metadata_json from recommendation_frontier '
                          f'where next_fetch<=? order by {_order_sql()},next_fetch,source_id limit 1',
                          (now,)).fetchone()
        if not job:
            return False
        sid, kind, key, payload = job
        con.execute('update recommendation_frontier set next_fetch=? where source_id=?', (now + 600, sid))
        con.commit()
    try:
        y = music.api()
        if kind == 'home':
            data = y.get_home(limit=100)
            with music._lock, con:
                for index, shelf in enumerate(data):
                    title = shelf.get('title') or f'Shelf {index}'
                    shelf_id = source_graph.register(con, 'youtube', 'recommendations', 'home:' + title, title)
                    con.execute('insert into recommendation_source_edges values(?,?,?,?) '
                                'on conflict(parent_id,child_id) do update set last_seen=excluded.last_seen',
                                (sid, shelf_id, now, now))
                    ingest(con, shelf_id, 'recommendations', 'home:' + title, title,
                           shelf.get('contents') or [], shelf)
                _fetched(con, sid, kind, now)
        elif kind in ('explore', 'charts', 'moods'):
            _collect_surface(con, y, sid, kind, now)
        else:
            data = (y.get_watch_playlist(playlistId=key, limit=1000) if kind == 'mix' else
                    y.get_playlist(key, limit=None) if kind == 'playlist' else
                    y.get_album(key) if kind == 'album' else y.get_artist(key))
            rows = list(data.get('tracks') or [])
            if kind == 'artist':
                for section in ('songs', 'videos'):
                    rows.extend((data.get(section) or {}).get('results') or [])
            with music._lock, con:
                ingest(con, sid, kind, key, data.get('title') or json.loads(payload).get('title') or key, rows, data)
                if kind in ('album', 'artist'):
                    catalog.capture_youtube_detail(con, 'release' if kind == 'album' else 'artist', key, data)
                _fetched(con, sid, kind, now)
        return True
    except Exception as error:
        with music._lock:
            con.execute('update recommendation_frontier set next_fetch=?,error=? where source_id=?',
                        (time.time() + 60, type(error).__name__, sid))
            con.commit()
        return False


def _surface_shelves(kind, data):
    """(title, rows) shelves of an Explore or Charts response; tolerant of ytmusicapi shape changes."""
    if not isinstance(data, dict):
        return []
    shelves = []
    for name, value in data.items():
        if name == 'countries':
            continue
        rows = value.get('items') if isinstance(value, dict) else value if isinstance(value, list) else None
        if isinstance(rows, list) and rows:
            shelves.append((f'{kind}:{name}', rows))
    return shelves


def _collect_surface(con, y, sid, kind, now):
    if kind == 'moods':
        categories = y.get_mood_categories() or {}
        params = [item.get('params') for group in categories.values() if isinstance(group, list)
                  for item in group if isinstance(item, dict) and item.get('params')]
        for value in params[:MOOD_PLAYLIST_CATEGORIES]:
            playlists = y.get_mood_playlists(value) or []
            with music._lock, con:   # committed before the next category's network call
                ingest(con, sid, 'moods', 'moods', 'YouTube Music Moods & genres', playlists, {})
        with music._lock, con:
            _fetched(con, sid, kind, now)
        return
    data = y.get_explore() if kind == 'explore' else y.get_charts()
    with music._lock, con:
        for key, rows in _surface_shelves(kind, data):
            shelf_id = source_graph.register(con, 'youtube', 'recommendations', key, key)
            con.execute('insert into recommendation_source_edges values(?,?,?,?) '
                        'on conflict(parent_id,child_id) do update set last_seen=excluded.last_seen',
                        (sid, shelf_id, now, now))
            ingest(con, shelf_id, kind, key, key, rows, {})
        _fetched(con, sid, kind, now)


def _active_platform_sql():
    """SQL condition and parameters keeping only ids of active platforms, mapped as platform_scope.of_video does."""
    cases = ' '.join(f"when '{prefix}' then '{name}'" for prefix, name in platform_scope.VIDEO_PREFIXES.items())
    active = sorted(platform_scope.active_platforms())
    return f"(case substr(videoId,1,3) {cases} else 'youtube' end) in ({','.join('?' * len(active))})", active


def archive_one(con, *, controller=None, stop=None, _slot=None, selector=None):
    drive_audio._check_rate_limit()
    hub = client()  # Missing routing is a failure, never permission for direct download.
    max_priority = 4 if settings().get('archive_deep_sources') else MAX_AUDIO_PRIORITY
    platforms_sql, platforms = _active_platform_sql()
    with music._lock:
        # Switched-off platforms are excluded in the query itself, so their queued backlog cannot block the rest.
        row = con.execute("select videoId,request_id from recommendation_audio where state<>'archived' "
                          f'and priority<=? and next_attempt<=? and {platforms_sql} '
                          'order by priority,updated,videoId limit 1',
                          (max_priority, time.time(), *platforms)).fetchone()
        if not row:
            return None
        vid, request_id = row
        unresolved = bool(request_id)  # A prior worker may have lost the acquisition reply.
        request_id = request_id or hub.new_request_id()
        con.execute("update recommendation_audio set state='working',request_id=?,next_attempt=? where videoId=?",
                    (request_id, time.time() + 600, vid))
        con.commit()
    picked_provider, picked_service = ('auto', '')
    if selector is not None and not unresolved:
        picked_provider, picked_service = selector.pick(hub)
    try:
        url, allowed_domains = _resolve_download(con, vid)
        on_size = (lambda sz: controller.update_bytes(_slot, sz)) if (controller is not None and _slot is not None) else None
        try:
            with hub.session(provider=picked_provider, ttl_seconds=300, allowed_domains=allowed_domains,
                             wait_seconds=15, recovery_wait_seconds=20,
                             request_id=request_id) as route:
                unresolved = False
                actual_provider = route.get('provider_id') or route.get('provider') or picked_provider
                dl_kwargs = dict(proxy=route['local_proxy_url'], max_bytes=drive_audio.MAX_TRACK_BYTES, probe=False)
                if on_size is not None:
                    dl_kwargs['on_size'] = on_size
                data, ext, facts = local_audio.download_bytes(url, **dl_kwargs)
                if selector is not None:
                    selector.record_success(actual_provider, picked_service)
        finally:
            if selector is not None and picked_provider != 'auto':
                selector.release(picked_provider)
        if controller is not None and _slot is not None:
            controller.update_bytes(_slot, len(data))
        ffmpeg = ffmpeg_tool.ffmpeg()
        with _DECODE_SEM:
            vector, highlights, onset, decoded_duration = intro.analyze_bytes_with_duration(data, ffmpeg)
            if not facts.get('duration_verified', True):
                expected = float(facts.get('expected_duration') or facts.get('duration') or 0)
                measured = decoded_duration if (decoded_duration and expected < 590) else None
                if measured is None:
                    measured = local_audio._probe_duration_bytes(data)
                if measured is None:
                    with audio_staging.directory(music.HERE) as folder:
                        temp_path = folder / ('probe' + ext)
                        temp_path.write_bytes(data)
                        import subprocess
                        probe_res = subprocess.run([str(ffmpeg_tool.ffprobe()), '-v', 'error',
                                                    '-show_entries', 'format=duration', '-of', 'json',
                                                    str(temp_path)], capture_output=True, timeout=15, check=True,
                                                   creationflags=music.NO_WINDOW)
                        measured = float(json.loads(probe_res.stdout)['format']['duration'])
                if not expected or not measured or abs(measured - expected) > max(1, expected * .01):
                    raise ValueError('download duration differs from complete source')
                facts['duration'] = measured
                facts['duration_verified'] = True
            if vector is None and ext in ('.m4a', '.mp4'):
                with audio_staging.directory(music.HERE) as folder:
                    temp_path = folder / ('analyze' + ext)
                    temp_path.write_bytes(data)
                    vector, highlights, onset = intro.analyze_full(temp_path, ffmpeg)
        if controller is not None:
            controller.pace_upload(stop)
        cloud = drive_audio.archive_bytes(con, vid, data, ext, facts['duration'],
                                          sha256=facts['sha256'], lock=music._lock)
        with music._lock:
            platform = platform_scope.of_video(vid)
            subject = catalog.entity(con, platform, 'track', vid)
            catalog.observe(con, subject, 'yt-dlp:audio', facts)
            intro.cache(con, vid, facts['sha256'], vector, highlights, onset)
            trow = con.execute('select title,artists from tracks where videoId=?', (vid,)).fetchone()
            title, artists = trow if trow else ('', '')
            music.pool_table(con)
            con.execute("insert or ignore into pool(videoId,title,artists,added_at,source) "
                        "values(?,?,?,datetime('now'),?)",
                        (vid, title, artists, f'{platform}_recommendations'))
            con.execute("insert or replace into local_audio(videoId,state,path,title,artists,source_url,updated) "
                        "values(?,'ready',null,?,?,?,?)", (vid, title, artists, url, time.time()))
            con.execute("update recommendation_audio set state='archived',error=null,request_id=null,updated=? where videoId=?",
                        (time.time(), vid))
            con.commit()
        # #174: the selection compares the sound of the tracks; queued while the bytes are in memory, never blocks,
        # and does nothing where the models are missing. The archive fills at most half the analysis queue, so the
        # files being prepared for the live queue still get in (the rest is left to `audio_features.py backfill`).
        if audio_features._jobs.qsize() < audio_features.QUEUE_LIMIT // 2:
            audio_features.submit(vid, data)
        if controller is not None:
            controller.note_success()
        return dict(videoId=vid, bytes=cloud['size'], sha256=cloud['sha256'])
    except Exception as error:
        _note_failure(error)
        if controller is not None:
            if isinstance(error, drive_audio.DriveError) and str(error) == 'rate_limited':
                controller.note_congestion('drive_rate_limited')
            elif isinstance(error, (route_gateway.RouteUnavailable, route_gateway.RouteAcquisitionUnknown)):
                controller.note_congestion(type(error).__name__)
        err_kind = _classify_download_error(error)
        if selector is not None and picked_provider != 'auto':
            if err_kind in ('bot', 'proxy') or isinstance(error, (route_gateway.RouteUnavailable, route_gateway.RouteAcquisitionUnknown)):
                selector.record_failure(picked_provider, picked_service, kind='bot' if err_kind == 'bot' else 'proxy')
        unknown = unresolved or isinstance(error, route_gateway.RouteAcquisitionUnknown)
        retry_delay = (
            10.0 if err_kind == 'bot' else
            15.0 if err_kind == 'proxy' else
            VIDEO_UNAVAILABLE_RETRY_SECONDS if err_kind == 'video_unavailable' else
            60.0
        )
        with music._lock:
            con.execute("update recommendation_audio set state=?,error=?,request_id=?,next_attempt=?,updated=? where videoId=?",
                        ('route_unknown' if unknown else 'retry', type(error).__name__,
                         request_id if unknown else None, time.time() + retry_delay, time.time(), vid))
            con.commit()
        return None


def step():
    with closing(music.db()) as con:
        with music._lock:
            ensure(con)
        collected = collect(con) if preparing() else False
        archived = archive_one(con)
        return dict(collected=collected, archived=archived)


def activate(con):
    """Use recommendation audio after the listener superseded the old audio pool."""
    count = con.execute("select count(*) from recommendation_audio a join drive_audio d using(videoId) "
                        "join local_audio l using(videoId) where a.state='archived' and l.state='ready'").fetchone()[0]
    if count < 2:
        raise ValueError('At least current and next recommendation must be archived')
    con.execute("update local_audio set state='legacy' where state='ready' and videoId not in "
                "(select videoId from recommendation_audio where state='archived')")
    if con.execute("select 1 from sqlite_master where name='play_queue'").fetchone():
        con.execute("delete from play_queue where videoId not in "
                    "(select videoId from recommendation_audio where state='archived')")
    music.pool_table(con)
    con.execute("insert or ignore into pool(videoId,title,artists,added_at,source) "
                "select l.videoId,l.title,l.artists,datetime('now'),'youtube_recommendations' "
                "from local_audio l join recommendation_audio a using(videoId) where a.state='archived'")
    drive_audio.enable(con)
    return count


def maintain(stop=None, workers=None, controller=None):
    stop = stop or threading.Event()
    if not _owner.acquire(blocking=False):
        return
    if controller is None:
        if workers is not None:
            cap = max(1, min(MAX_ARCHIVE_WORKERS, int(workers)))
            controller = AdaptiveController(initial=cap, minimum=min(MIN_ARCHIVE_WORKERS, cap), maximum=cap)
        else:
            minimum, initial, maximum = archive_worker_bounds()
            controller = AdaptiveController(initial=initial, minimum=minimum, maximum=maximum)
    worker_count = controller.maximum
    selector = RouteSelector()
    initialized = False

    def ensure_once(con):
        nonlocal initialized
        if not initialized:
            with music._lock:
                if not initialized:
                    ensure(con)
                    initialized = True

    def collect_loop():
        while not stop.is_set():
            if preparing():
                try:
                    with closing(music.db()) as con:
                        ensure_once(con)
                        collect(con)
                except Exception as error:
                    music.log('recommendations: metadata deferred', type(error).__name__)
                    stop.wait(30)
            stop.wait(2)

    def archive_loop():
        while not stop.is_set():
            slot = controller.acquire_slot(stop)
            if slot is None:
                break
            try:
                with closing(music.db()) as con:
                    ensure_once(con)
                    if archive_one is _DEFAULT_ARCHIVE_ONE:
                        result = archive_one(con, controller=controller, stop=stop, _slot=slot, selector=selector)
                    else:
                        result = archive_one(con)
                    if result:
                        music.log('recommendations: archived', result['videoId'])
                        continue
                    note_stall(con)
            except Exception as error:
                if isinstance(error, drive_audio.DriveError) and str(error) == 'rate_limited':
                    controller.note_congestion('drive_rate_limited')
                music.log('recommendations: deferred', type(error).__name__)
                stop.wait(10 if isinstance(error, drive_audio.DriveError) else 30)
                continue
            finally:
                controller.release_slot(slot)
            stop.wait(2)

    collector = threading.Thread(target=collect_loop, name='music-recommendation-metadata', daemon=True)
    collector.start()
    pool = [threading.Thread(target=archive_loop, name=f'music-recommendation-audio-{i + 1}', daemon=True)
            for i in range(max(0, worker_count - 1))]
    for thread in pool:
        thread.start()
    try:
        archive_loop()
    finally:
        for thread in pool:
            thread.join(2)
        collector.join(2)
        _owner.release()


_DEFAULT_ARCHIVE_ONE = archive_one
