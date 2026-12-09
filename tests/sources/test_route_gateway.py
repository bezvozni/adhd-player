import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import route_gateway as gateway


REQUEST = '1796200000000-' + 'a'*32
PROXY = 'http://synthetic:synthetic@127.0.0.1:18888'


def issued(request_id=REQUEST):
    return dict(request_id=request_id, lease_id='synthetic-lease', local_proxy_url=PROXY)


def http_error(status, code):
    return HTTPError('http://127.0.0.1', status, 'fixture', {},
                     io.BytesIO(json.dumps({'error': code}).encode()))


class RouteGatewayTests(unittest.TestCase):
    def test_http_lifecycle_uses_one_lease_and_releases_after_download_failure(self):
        calls = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                calls.append((self.command, self.path, body))
                raw = json.dumps(issued()).encode()
                self.send_response(201)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_DELETE(self):
                calls.append((self.command, self.path, None))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"released":true}')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = gateway.RouteClient(f'http://127.0.0.1:{server.server_port}')
            with self.assertRaisesRegex(RuntimeError, 'download failed'):
                with client.session(request_id=REQUEST, allowed_domains=('youtube.com',)) as route:
                    self.assertEqual(route['local_proxy_url'], PROXY)
                    raise RuntimeError('download failed')
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)
        self.assertEqual([(c[0], c[1]) for c in calls],
                         [('POST', '/v1/lease-requests'), ('DELETE', '/v1/leases/synthetic-lease')])
        self.assertEqual(calls[0][2], dict(request_id=REQUEST, provider='auto', ttl_seconds=300,
                                         external=False, allowed_domains=['youtube.com']))

    def test_lost_reply_and_processing_reuse_identical_request(self):
        client = gateway.RouteClient()
        with patch.object(client, 'call', side_effect=[URLError('lost reply'),
                          {'state': 'processing'}, issued()]) as call, patch.object(gateway.time, 'sleep'):
            self.assertEqual(client.acquire(request_id=REQUEST)['lease_id'], 'synthetic-lease')
        self.assertEqual(len(call.call_args_list), 3)
        self.assertTrue(all(c.args == call.call_args_list[0].args for c in call.call_args_list))

    def test_unknown_outcome_never_creates_a_replacement_id(self):
        client = gateway.RouteClient()
        with patch.object(client, 'call', side_effect=URLError('lost reply')) as call:
            with self.assertRaises(gateway.RouteAcquisitionUnknown) as error:
                client.acquire(request_id=REQUEST, recovery_wait_seconds=0)
        self.assertEqual(error.exception.request_id, REQUEST)
        self.assertEqual(call.call_count, 1)

    def test_expired_or_mismatched_receipts_remain_unresolved(self):
        for result in (http_error(410, 'lease_request_expired'), issued('wrong'), {'state': 'processing'}):
            with self.subTest(result=type(result).__name__):
                client = gateway.RouteClient()
                kwargs = {'side_effect': result} if isinstance(result, Exception) else {'return_value': result}
                with patch.object(client, 'call', **kwargs):
                    with self.assertRaises(gateway.RouteAcquisitionUnknown):
                        client.acquire(request_id=REQUEST, recovery_wait_seconds=0)

    def test_maintenance_and_exhausted_capacity_do_not_issue_direct_traffic(self):
        for code in ('hub_maintenance', 'no_healthy_provider', 'external_bridge_unavailable'):
            with self.subTest(code=code):
                client = gateway.RouteClient()
                with patch.object(client, 'call', side_effect=http_error(503, code)) as call:
                    with self.assertRaises(gateway.RouteUnavailable):
                        client.acquire(request_id=REQUEST, wait_seconds=0)
                self.assertEqual(call.call_count, 1)

    def test_unrecognized_server_failure_preserves_uncertainty(self):
        client = gateway.RouteClient()
        with patch.object(client, 'call', side_effect=http_error(503, 'unexpected_failure')):
            with self.assertRaises(gateway.RouteAcquisitionUnknown):
                client.acquire(request_id=REQUEST, recovery_wait_seconds=0)

    def test_lost_release_reply_preserves_ownership(self):
        client = gateway.RouteClient()
        with patch.object(client, 'acquire', return_value=issued()), \
             patch.object(client, 'release', side_effect=URLError('lost release')):
            with self.assertRaises(gateway.RouteAcquisitionUnknown) as error:
                with client.session(request_id=REQUEST):
                    pass
        self.assertEqual(error.exception.request_id, REQUEST)

    def test_invalid_proxy_reply_is_never_used(self):
        client = gateway.RouteClient()
        with patch.object(client, 'call', return_value=dict(issued(), local_proxy_url='file:///direct')):
            with self.assertRaises(gateway.RouteAcquisitionUnknown):
                client.acquire(request_id=REQUEST, recovery_wait_seconds=0)

    def test_request_format_matches_public_protocol(self):
        self.assertRegex(gateway.RouteClient.new_request_id(), r'^[0-9]{13}-[0-9a-f]{32}$')


if __name__ == '__main__':
    unittest.main()
