"""Music's HTTP consumer of Request Gateway's public route API (D-131).

No provider imports, account cookies, site sessions or paid solver calls.
An uncertain lease request keeps its identity, including across worker restarts.
Protocol: request-gateway README, standalone /v1/lease-requests interface.
"""
from contextlib import contextmanager
import http.client
import json
import re
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener


DEFAULT_URL = 'http://127.0.0.1:18889'


class RouteUnavailable(OSError):
    """The API explicitly confirmed that no lease was issued."""


class RouteAcquisitionUnknown(TimeoutError):
    """Retry only the same persisted request ID; never create a replacement."""

    def __init__(self, request_id):
        self.request_id = request_id
        super().__init__('route_acquisition_unknown')


class RouteClient:
    def __init__(self, api_url=DEFAULT_URL):
        parts = urlsplit(api_url)
        if (parts.scheme not in ('http', 'https') or not parts.hostname
                or parts.username or parts.password or parts.query or parts.fragment
                or parts.path not in ('', '/')):
            raise ValueError('Invalid route API URL')
        self.api_url = api_url.rstrip('/')
        self.opener = build_opener(ProxyHandler({}))

    @staticmethod
    def new_request_id():
        return f'{int(time.time()*1000):013d}-{uuid.uuid4().hex}'

    def call(self, method, path, payload=None, *, max_bytes=65536):
        data = None if payload is None else json.dumps(payload).encode('utf-8')
        request = Request(self.api_url + path, data=data, method=method,
                          headers={'Content-Type': 'application/json'})
        with self.opener.open(request, timeout=50) as response:
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise ValueError('Route API response too large')
            return json.loads(raw)

    def acquire(self, *, request_id, provider='auto', ttl_seconds=300,
                allowed_domains=(), wait_seconds=15, recovery_wait_seconds=20):
        if not isinstance(request_id, str) or not re.fullmatch(r'[0-9]{13}-[0-9a-f]{32}', request_id):
            raise ValueError('Invalid route request ID')
        payload = dict(request_id=request_id, provider=provider, ttl_seconds=ttl_seconds,
                       external=False, allowed_domains=list(allowed_domains))
        deadline = time.monotonic() + wait_seconds
        recovery_deadline = None
        delay = 1
        while True:
            try:
                result = self.call('POST', '/v1/lease-requests', payload)
                if (isinstance(result, dict) and result.get('request_id') == request_id
                        and isinstance(result.get('lease_id'), str) and result['lease_id']
                        and isinstance(result.get('local_proxy_url'), str)):
                    proxy = urlsplit(result['local_proxy_url'])
                    if proxy.scheme == 'http' and proxy.hostname and proxy.port:
                        return result
                # 202, malformed and mismatched replies may already own a lease.
            except HTTPError as error:
                try:
                    body = json.loads(error.read(16384))
                    code = body.get('error') if isinstance(body, dict) else None
                    retry_after = float(error.headers.get('Retry-After', 1))
                except (ValueError, OSError, http.client.HTTPException):
                    code, retry_after = None, 1
                finally:
                    error.close()
                if error.code == 503 and code == 'hub_maintenance':
                    raise RouteUnavailable('route_maintenance') from None
                if (error.code == 503 and code in ('no_healthy_provider', 'external_bridge_unavailable')) or error.code == 429:
                    # These responses confirm non-issuance in the public protocol.
                    if time.monotonic() >= deadline:
                        raise RouteUnavailable('route_capacity_unavailable') from None
                    time.sleep(min(max(.1, retry_after), 30, max(0, deadline-time.monotonic())))
                    continue
                # Even an expired receipt must not replace an uncertain request.
            except URLError as error:
                if isinstance(error.reason, ConnectionRefusedError) and recovery_deadline is None:
                    raise RouteUnavailable('route_api_unavailable') from None
            except (OSError, http.client.HTTPException, ValueError):
                pass
            now = time.monotonic()
            if recovery_deadline is None:
                recovery_deadline = now + recovery_wait_seconds
            if now >= recovery_deadline:
                raise RouteAcquisitionUnknown(request_id) from None
            time.sleep(min(delay, recovery_deadline-now))
            delay = min(30, delay*2)

    def status(self):
        return self.call('GET', '/v1/status', max_bytes=2 * 1024 * 1024)

    def release(self, lease_id):
        try:
            return self.call('DELETE', '/v1/leases/' + quote(lease_id, safe=''))
        except HTTPError as error:
            if error.code == 404:
                error.close()
                return {'released': False}
            raise

    @contextmanager
    def session(self, **kwargs):
        route = self.acquire(**kwargs)
        try:
            yield route
        finally:
            try:
                self.release(route['lease_id'])
            except (OSError, ValueError, http.client.HTTPException):
                # Do not forget ownership when the release reply was lost either.
                raise RouteAcquisitionUnknown(kwargs['request_id']) from None
