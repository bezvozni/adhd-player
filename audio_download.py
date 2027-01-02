"""Brings a recording's audio into memory: the one place the archive gets audio from (#624).

Paths, tried in the order that `download_paths` in state/recommendations/settings.json names:

  direct  yt-dlp over this PC's own connection, with no account cookies. The default since 2027-01-02: the owner
          asked to download without the route service, whose leases had stopped coming on 2026-12-08 and left the
          archive without a single new recording for 25 days (#427).
  route   a lease from the separate local route service (route_gateway.py, its address in `route_api_url`). Used
          only when the settings name it; when it gives no lease the next path is tried, so its silence can never
          stop the archive again.

The direct path is paced so that YouTube does not block this PC's address (yt-dlp's advice for guest sessions is
a few hundred videos an hour at most): at most DIRECT_AT_ONCE downloads at a time, DIRECT_GAP_S between two starts,
and once YouTube answers "confirm you're not a bot" or says this address is rate-limited, no direct download starts
for BOT_PAUSE_S, doubling up to BOT_PAUSE_MAX_S while the answers go on, back to BOT_PAUSE_S after a success.
"""
import threading
import time

import local_audio
import music
import route_gateway

PATHS = ('direct', 'route')
DEFAULT_PATHS = ('direct',)
DIRECT_AT_ONCE = 2
DIRECT_GAP_S = 10.0
BOT_PAUSE_S = 30 * 60.0
BOT_PAUSE_MAX_S = 6 * 3600.0
BOT_COOLDOWN_SECONDS = 600.0      # the route path: one route that met a bot check rests this long
PROXY_COOLDOWN_SECONDS = 180.0
STATUS_REFRESH_SECONDS = 15.0


def paths(cfg):
    """The paths the settings name, in their order; unknown names are left out, and none left means direct."""
    named = cfg.get('download_paths') if isinstance(cfg, dict) else None
    if isinstance(named, str):
        named = [named]
    if not isinstance(named, (list, tuple)):
        return DEFAULT_PATHS
    chosen = tuple(dict.fromkeys(str(p).strip().lower() for p in named if str(p).strip().lower() in PATHS))
    return chosen or DEFAULT_PATHS


def classify(error):
    """'bot' (YouTube doubts the address), 'proxy' (the connection failed), 'video_unavailable' or 'other'."""
    text = str(error or '').casefold()
    if ('not a bot' in text or 'sign in to confirm' in text and 'age' not in text
            or 'rate-limited' in text or 'rate limited' in text or 'http error 429' in text
            or 'too many requests' in text):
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


class DirectGate:
    """Paces the direct path: how many at once, the gap between starts, and the pause after a bot check."""

    def __init__(self, at_once=DIRECT_AT_ONCE, gap=DIRECT_GAP_S, pause=BOT_PAUSE_S, pause_max=BOT_PAUSE_MAX_S,
                 clock=time.monotonic):
        self.at_once, self.gap, self.pause, self.pause_max, self.clock = at_once, gap, pause, pause_max, clock
        self._cond = threading.Condition()
        self._active = 0
        self._next_start = 0.0
        self._paused_until = 0.0
        self._next_pause = pause

    def paused(self):
        """Seconds until direct downloads may start again after a bot check; 0 when they may."""
        with self._cond:
            return max(0.0, self._paused_until - self.clock())

    def acquire(self, stop=None, wait_paused=30.0):
        """True once a direct download may start; False when stopped or paused (after waiting at most
        wait_paused seconds of the pause, so the archive threads do not spin while it lasts). Waits wake at
        least once a second to see `stop`; with every slot busy only a release() wakes them sooner."""
        paused_since = None
        with self._cond:
            while True:
                if stop is not None and stop.is_set():
                    return False
                now = self.clock()
                if self._paused_until > now:
                    paused_since = now if paused_since is None else paused_since
                    left = min(wait_paused - (now - paused_since), self._paused_until - now)
                    if left <= 0:
                        return False
                    self._cond.wait(min(1.0, left))
                    continue
                if paused_since is not None:
                    return False     # the pause ended while waiting: the caller starts a fresh attempt
                if self._active < self.at_once and now >= self._next_start:
                    self._active += 1
                    self._next_start = now + self.gap
                    return True
                if self._active >= self.at_once:
                    self._cond.wait(1.0)
                else:
                    self._cond.wait(min(1.0, max(0.05, self._next_start - now)))

    def release(self):
        with self._cond:
            self._active = max(0, self._active - 1)
            self._cond.notify_all()

    def note_bot(self):
        with self._cond:
            now = self.clock()
            if self._paused_until > now:
                return 0.0           # the downloads that were under way when the pause began change nothing
            pause = self._next_pause
            self._paused_until = now + pause
            self._next_pause = min(self.pause_max, pause * 2)
        music.log(f'downloads: YouTube doubts this address; direct downloads pause {int(pause // 60)} min')
        return pause

    def note_ok(self):
        with self._cond:
            if self._paused_until > self.clock():
                return       # a download that began before the pause proves nothing about the address now
            self._next_pause = self.pause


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


GATE = DirectGate()


class Turn:
    """One archive attempt's right to download: wait for it with turn(), fetch once, close it (idempotent)."""

    def __init__(self, chosen, gate, direct_held, stop=None):
        self.paths = chosen
        self.gate = gate
        self.stop = stop
        self._held = direct_held
        self.path = None          # the path that brought the audio
        self.route_unknown = False  # a route lease request whose answer was lost: keep its request ID
        self.route_tried = False

    def close(self):
        if self._held:
            self._held = False
            self.gate.release()

    def fetch(self, url, allowed_domains, *, max_bytes, on_size=None, hub=None, request_id=None,
              unresolved=False, selector=None):
        """(data, ext, facts) from the first path that brings the audio; the last path's error otherwise."""
        error = None
        for path in self.paths:
            try:
                if path == 'route':
                    if hub is None or not request_id:
                        continue
                    leased = []
                    self.route_tried = True
                    try:
                        result = _via_route(hub, selector, url, allowed_domains, request_id, unresolved,
                                            max_bytes, on_size, leased)
                    except route_gateway.RouteAcquisitionUnknown:
                        # When a later path brings the audio, the row is archived and this ID forgotten: a lease
                        # the service grants after all lapses by itself after its ttl_seconds (300 s).
                        raise
                    except Exception:
                        # A request whose earlier answer was lost stays uncertain until a lease is seen.
                        self.route_unknown = self.route_unknown or (unresolved and not leased)
                        raise
                else:
                    if not self._held and self.paths[0] != 'direct':
                        # After the route the direct turn is waited for only now, so the route never queues behind
                        # the direct path's pacing.
                        self._held = self.gate.acquire(self.stop, wait_paused=0)
                    if not self._held:
                        continue         # no direct turn: the gate was paused or stopped
                    result = _direct(self.gate, url, max_bytes, on_size)
                    self.close()
                self.path = path
                result[2]['download_path'] = path
                return result
            except route_gateway.RouteAcquisitionUnknown as failure:
                self.route_unknown = True
                error = failure
            except Exception as failure:
                if path == 'direct':
                    self.close()
                error = failure
        raise error or RuntimeError('no download path is available now')


def turn(cfg, stop=None, gate=None):
    """A Turn for one attempt, or None when no path can take one now (direct paused or stopped, and no route)."""
    gate = GATE if gate is None else gate
    chosen = paths(cfg)
    if chosen[0] != 'direct':
        return Turn(chosen, gate, False, stop)      # the route goes first; a direct turn is waited for if needed
    held = gate.acquire(stop, wait_paused=0 if 'route' in chosen else 30.0)   # a pause hands over to the route
    if not held and 'route' not in chosen:
        return None
    return Turn(chosen, gate, held, stop)


def _direct(gate, url, max_bytes, on_size):
    kwargs = dict(max_bytes=max_bytes, probe=False)
    if on_size is not None:
        kwargs['on_size'] = on_size
    try:
        result = local_audio.download_bytes(url, **kwargs)
    except Exception as error:
        if classify(error) == 'bot':
            gate.note_bot()
        raise
    gate.note_ok()
    return result


def _via_route(hub, selector, url, allowed_domains, request_id, unresolved, max_bytes, on_size, leased):
    picked_provider, picked_service = ('auto', '')
    if selector is not None and not unresolved:
        picked_provider, picked_service = selector.pick(hub)
    try:
        with hub.session(provider=picked_provider, ttl_seconds=300, allowed_domains=allowed_domains,
                         wait_seconds=15, recovery_wait_seconds=20, request_id=request_id) as route:
            leased.append(True)
            actual_provider = route.get('provider_id') or route.get('provider') or picked_provider
            kwargs = dict(proxy=route['local_proxy_url'], max_bytes=max_bytes, probe=False)
            if on_size is not None:
                kwargs['on_size'] = on_size
            result = local_audio.download_bytes(url, **kwargs)
            if selector is not None:
                selector.record_success(actual_provider, picked_service)
            return result
    except Exception as error:
        if selector is not None and picked_provider != 'auto':
            kind = classify(error)
            if kind in ('bot', 'proxy') or isinstance(error, (route_gateway.RouteUnavailable,
                                                              route_gateway.RouteAcquisitionUnknown)):
                selector.record_failure(picked_provider, picked_service, kind='bot' if kind == 'bot' else 'proxy')
        raise
    finally:
        if selector is not None and picked_provider != 'auto':
            selector.release(picked_provider)
