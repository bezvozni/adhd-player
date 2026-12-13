"""SoundCloud provider challenge handling; all HTTP operations are mocked."""
import io
import unittest
from email.message import Message
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import sc


class SoundCloudHTTPTests(unittest.TestCase):
    def test_read_uses_existing_oauth_session_and_normal_json_response(self):
        response = Mock()
        response.read.return_value = b'{"collection":[1,2]}'
        with patch.object(sc, 'token', return_value='private-token'), \
                patch.object(sc.urllib.request, 'urlopen', return_value=response) as get:
            self.assertEqual(sc._http(sc.API + '/me/track_likes/ids'), {'collection': [1, 2]})
        req = get.call_args.args[0]
        self.assertEqual(req.get_header('Authorization'), 'OAuth private-token')
        self.assertEqual(req.get_header('Origin'), 'https://soundcloud.com')
        self.assertEqual(req.get_method(), 'GET')

    def test_provider_challenge_stops_client_id_retry_and_redacts_sensitive_details(self):
        headers = Message()
        headers['X-DataDome'] = 'protected'
        headers['X-DataDome-Cid'] = 'private-challenge-id'
        body = io.BytesIO(b'{"url":"https://challenge.example/private-query"}')
        error = HTTPError(sc.API + '/private?client_id=private-id', 403, 'Forbidden', headers, body)
        with patch.object(sc, 'token', return_value='private-token'), \
                patch.object(sc, 'client_id', return_value='private-id') as cid, \
                patch.object(sc.urllib.request, 'urlopen', side_effect=error) as request:
            with self.assertRaises(sc.SoundCloudChallenge) as caught:
                sc.call('users/7/track_likes/2186508863', method='PUT')
        self.assertEqual(request.call_count, 1)
        cid.assert_called_once_with(fresh=False)
        self.assertTrue(caught.exception.requires_browser)
        self.assertEqual(caught.exception.code, 403)
        self.assertTrue(body.closed)
        text = str(caught.exception)
        for sensitive in ('private-token', 'private-id', 'private-challenge-id', 'https://'):
            self.assertNotIn(sensitive, text)
        self.assertIn('confirmation', text)

    def test_ordinary_forbidden_keeps_original_status_and_existing_auth_refresh(self):
        headers = Message()
        headers['Content-Type'] = 'application/json'
        error = HTTPError(sc.API + '/me', 403, 'Forbidden', headers, io.BytesIO(b'{}'))
        with patch.object(sc, 'token', return_value='private-token'), \
                patch.object(sc, 'client_id', return_value='private-id') as cid, \
                patch.object(sc.urllib.request, 'urlopen', side_effect=error) as request:
            with self.assertRaises(HTTPError) as caught:
                sc.call('me')
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(request.call_count, 2)
        self.assertEqual([x.kwargs['fresh'] for x in cid.call_args_list], [False, True])

    def test_recorded_like_uses_verified_numeric_route_and_empty_body(self):
        response = Mock()
        response.read.return_value = b''
        with patch.object(sc, 'me', return_value={'id': 7}), \
                patch.object(sc, 'client_id', return_value='private-id'), \
                patch.object(sc, 'token', return_value='private-token'), \
                patch.object(sc.urllib.request, 'urlopen', return_value=response) as request:
            sc.like('2186508863')
        req = request.call_args.args[0]
        self.assertEqual(req.get_method(), 'PUT')
        self.assertEqual(req.full_url, sc.API + '/users/7/track_likes/2186508863?client_id=private-id')
        self.assertIsNone(req.data)
        self.assertEqual(req.get_header('Authorization'), 'OAuth private-token')


if __name__ == '__main__':
    unittest.main()
