import base64
import configparser
import http.client
import json
import hashlib
import io
import queue
import sqlite3
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse

import drive_audio
import catalog


class Answer:
    """What urlopen gives back for one request."""

    def __init__(self, body):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *arguments):
        return False

    def read(self, limit=-1):
        return self.body


def login_file(folder, token, client=True):
    """A login as rclone wrote it and as the player keeps it."""
    config = Path(folder) / 'rclone.conf'
    lines = ['[music-drive]', 'type = drive', 'scope = drive', 'root_folder_id = synthetic-folder']
    if client:
        lines += ['client_id = synthetic-client', 'client_secret = synthetic-client-secret']
    config.write_text('\n'.join(lines + ['token = ' + json.dumps(token)]) + '\n', encoding='utf-8')
    return config


def saved_login(config):
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config, encoding='utf-8')
    return dict(parser['music-drive'])


class ConnectionTests(unittest.TestCase):
    def test_readable_names_use_credited_artists_not_uploaders_and_preserve_identity(self):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        catalog.ensure(con)
        catalog.capture_track(con, 'spotify', dict(id='fixture', name='Actual title',
                              artists=[dict(id='artist', name='Credited artist')],
                              album=dict(id='album', name='Actual album', release_date='2024-05-02')),
                              'api:fixture')
        catalog.capture_track(con, 'soundcloud', dict(id='unknown', title='Uploaded title',
                              user=dict(id=1, username='Uploader'), created_at='2026-01-01'), 'api:fixture')
        metadata = catalog.recording_metadata(con, 'sp:fixture')
        self.assertEqual((metadata['album'], metadata['release_year']), ('Actual album', 2024))
        self.assertIsNone(catalog.recording_metadata(con, 'sc:unknown'))
        data = b'fixture'
        facts = dict(name=hashlib.sha256(data).hexdigest()+'.m4a', file_id='synthetic', size=len(data),
                     sha256=hashlib.sha256(data).hexdigest(), duration=30)
        with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM(loader=lambda *args: data)):
            drive_audio.register(con, 'sp:fixture', facts)
            drive_audio.register(con, 'sc:unknown', dict(facts, file_id='unidentified'))
        named = 'Credited artist — Actual title.m4a'
        with patch.object(drive_audio, 'api', return_value=json.dumps(dict(id='synthetic', name=named)).encode()) as api:
            result = drive_audio.rename(con, 'sp:fixture')
            unknown = drive_audio.rename(con, 'sc:unknown')
            self.assertEqual(result['name'], named)
            self.assertEqual((result['file_id'], result['sha256']), (facts['file_id'], facts['sha256']))
            self.assertEqual(unknown['name'], facts['name'])
            self.assertEqual(api.call_count, 1)

    def test_archive_checks_uploaded_bytes_before_registration_and_preserves_source(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.m4a'
            path.write_bytes(b'fixture audio')
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            con = sqlite3.connect(':memory:')
            self.addCleanup(con.close)
            ram = drive_audio.AudioRAM(loader=lambda *args: self.fail('the uploaded bytes are not downloaded again'))
            answer = dict(id='synthetic', name=sha + '.m4a', size=str(path.stat().st_size), parents=['folder'],
                          sha256Checksum=sha, capabilities=dict(canDownload=True))
            with patch.object(drive_audio, '_retry_after', 0), patch.object(drive_audio, 'access_token', return_value='synthetic'), \
                 patch.object(drive_audio, 'folder_id', return_value='folder'), patch.object(drive_audio, 'RAM', ram), \
                 patch.object(drive_audio, 'DISK', Path(directory) / 'disk'), \
                 patch.object(drive_audio, 'urlopen', return_value=Answer(answer)) as remote:
                facts = drive_audio.archive(con, 'fixture', path, 30)
                self.assertEqual(facts['name'], sha + '.m4a')
                self.assertEqual(drive_audio.lookup(con, 'fixture')['sha256'], sha)
                self.assertTrue(path.exists())
                # The listener waits for this track: it plays from RAM, and from the disk cache after a restart.
                self.assertEqual(ram.get(facts['name'], facts['file_id'], facts['size'], sha), b'fixture audio')
                self.assertTrue(drive_audio.on_disk(facts))
                self.assertEqual(drive_audio.archive(con, 'fixture', path, 30), facts)
                self.assertEqual(remote.call_count, 1)

    def test_bad_upload_keeps_original_and_does_not_register(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.m4a'
            path.write_bytes(b'fixture')
            con = sqlite3.connect(':memory:')
            self.addCleanup(con.close)
            answer = dict(id='synthetic', name='fixture.m4a', size=str(path.stat().st_size), parents=['folder'],
                          sha256Checksum='0' * 64, capabilities=dict(canDownload=True))   # Drive holds other bytes
            ram = drive_audio.AudioRAM(loader=lambda *args: self.fail('nothing to download'))
            with patch.object(drive_audio, '_retry_after', 0), patch.object(drive_audio, 'access_token', return_value='synthetic'), \
                 patch.object(drive_audio, 'folder_id', return_value='folder'), patch.object(drive_audio, 'RAM', ram), \
                 patch.object(drive_audio, 'DISK', Path(directory) / 'disk'), \
                 patch.object(drive_audio, 'urlopen', return_value=Answer(answer)), self.assertRaises(ValueError):
                drive_audio.archive(con, 'fixture', path, 30)
            self.assertFalse(ram.entries)
            self.assertFalse((Path(directory) / 'disk').exists())
            self.assertIsNone(drive_audio.lookup(con, 'fixture'))
            self.assertEqual(path.read_bytes(), b'fixture')

    def test_custom_client_replaces_old_login_only_after_complete_new_consent(self):
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory)
            config = private / 'rclone.conf'
            config.write_text('old login')
            client = dict(client_id='synthetic-client', client_secret='synthetic-client-secret')
            with patch.object(drive_audio, 'PRIVATE', private), patch.object(drive_audio, 'CONFIG', config), \
                 patch.object(drive_audio, 'folder_id', return_value='synthetic-folder'):
                self.assertFalse(drive_audio.save_token('incomplete response', client, replace=True))
                self.assertEqual(config.read_text(), 'old login')
                token = json.dumps(dict(access_token='synthetic', refresh_token='synthetic-refresh'))
                self.assertTrue(drive_audio.save_token(token, client, replace=True))
                self.assertIn('client_id = synthetic-client', config.read_text())
                self.assertEqual({p.name for p in private.iterdir()}, {'rclone.conf'})

    def test_direct_api_rate_limit_is_safe_and_does_not_repeat_or_read_credentials(self):
        error = HTTPError('https://www.googleapis.com', 403, 'Forbidden', {},
                          io.BytesIO(b'{"error":{"errors":[{"reason":"rateLimitExceeded"}]}}'))
        with patch.object(drive_audio, '_retry_after', 0), \
             patch.object(drive_audio, 'access_token', return_value='synthetic') as credentials, \
             patch.object(drive_audio, 'urlopen', side_effect=error) as request:
            for _ in range(2):
                with self.assertRaisesRegex(drive_audio.DriveError, '^rate_limited$'):
                    drive_audio.api('synthetic', 'alt=media', 10)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(credentials.call_count, 1)

    def test_expired_own_token_is_renewed_at_google_without_reauthorizing(self):
        old = dict(access_token='old', token_type='Bearer', refresh_token='synthetic-refresh', expiry='2000-01-01T00:00:00Z')
        seen = []
        def google(request, timeout=None):
            seen.append((request.full_url, request.get_method(), parse_qs(request.data.decode())))
            return Answer(dict(access_token='renewed', expires_in=3599, token_type='Bearer'))
        with tempfile.TemporaryDirectory() as directory:
            config = login_file(directory, old)
            with patch.object(drive_audio, 'PRIVATE', Path(directory)), patch.object(drive_audio, 'CONFIG', config), \
                 patch.object(drive_audio, 'urlopen', side_effect=google):
                self.assertEqual(drive_audio.access_token(), 'renewed')
                self.assertEqual(drive_audio.access_token(), 'renewed')
            self.assertEqual(seen, [(drive_audio.OAUTH_TOKEN, 'POST', dict(
                client_id=['synthetic-client'], client_secret=['synthetic-client-secret'],
                refresh_token=['synthetic-refresh'], grant_type=['refresh_token']))])
            kept = saved_login(config)
            token = json.loads(kept.pop('token'))
            # Everything else of the login stays, and so does the refresh token Google did not send again.
            self.assertEqual(kept, dict(type='drive', scope='drive', root_folder_id='synthetic-folder',
                                        client_id='synthetic-client', client_secret='synthetic-client-secret'))
            self.assertEqual((token['access_token'], token['refresh_token']), ('renewed', 'synthetic-refresh'))
            self.assertGreater(drive_audio._expires_at(token), time.time() + 3000)
            self.assertEqual([item.name for item in Path(directory).iterdir()], ['rclone.conf'])

    def test_a_token_that_still_lasts_is_used_as_rclone_wrote_it(self):
        current = dict(access_token='current', refresh_token='synthetic-refresh', expiry='2099-01-01T12:00:00.123456789+02:00')
        with tempfile.TemporaryDirectory() as directory:
            config = login_file(directory, current)
            before = config.read_bytes()
            with patch.object(drive_audio, 'CONFIG', config), \
                 patch.object(drive_audio, 'urlopen', side_effect=AssertionError('no request is needed')):
                self.assertEqual(drive_audio.access_token(), 'current')
            self.assertEqual(config.read_bytes(), before)

    def test_a_login_without_its_own_client_asks_for_a_new_sign_in_instead_of_borrowing_one(self):
        # rclone renewed such a login with its own shared client; the player has no right to that client.
        old = dict(access_token='old', refresh_token='synthetic-refresh', expiry='2000-01-01T00:00:00Z')
        with tempfile.TemporaryDirectory() as directory:
            config = login_file(directory, old, client=False)
            with patch.object(drive_audio, 'CONFIG', config), \
                 patch.object(drive_audio, 'urlopen', side_effect=AssertionError('nothing to send')):
                with self.assertRaisesRegex(drive_audio.DriveError, '^authorization_required$'):
                    drive_audio.access_token()
        with tempfile.TemporaryDirectory() as directory, patch.object(drive_audio, 'CONFIG', Path(directory) / 'rclone.conf'):
            with self.assertRaisesRegex(drive_audio.DriveError, '^authorization_required$'):
                drive_audio.access_token()
        drive_audio._mark_request_ok()

    def test_a_network_failure_while_renewing_is_not_an_expired_login_and_keeps_the_login(self):
        old = dict(access_token='old', refresh_token='synthetic-refresh', expiry='2000-01-01T00:00:00Z')
        drive_audio.AUTH['expired_at'] = 0.0
        with tempfile.TemporaryDirectory() as directory:
            config = login_file(directory, old)
            before = config.read_bytes()
            with patch.object(drive_audio, 'PRIVATE', Path(directory)), patch.object(drive_audio, 'CONFIG', config), \
                 patch.object(drive_audio, 'urlopen', side_effect=URLError('offline')):
                with self.assertRaisesRegex(drive_audio.DriveError, '^connection_failed$'):
                    drive_audio.access_token()
            self.assertEqual(config.read_bytes(), before)
        self.assertEqual(drive_audio.auth_state(), 'ok')

    def test_remote_read_uses_file_id_and_requires_folder_size_and_full_hash(self):
        data = b'fixture'
        metadata = dict(id='synthetic', size=str(len(data)), parents=['folder'],
                        capabilities=dict(canDownload=True))
        sha = hashlib.sha256(data).hexdigest()
        with patch.object(drive_audio, 'CONFIG', Mock(exists=lambda: True)), \
             patch.object(drive_audio, 'folder_id', return_value='folder'), patch.object(
            drive_audio, 'api', side_effect=[json.dumps(metadata).encode(), data]
        ) as api:
            self.assertEqual(drive_audio.remote_bytes('fixture.m4a', 'synthetic', len(data), sha), data)
            self.assertEqual(api.call_args_list[1].args[:2], ('synthetic', 'alt=media'))
        metadata['parents'] = ['different-folder']
        with patch.object(drive_audio, 'CONFIG', Mock(exists=lambda: True)), \
             patch.object(drive_audio, 'folder_id', return_value='folder'), \
             patch.object(drive_audio, 'api', return_value=json.dumps(metadata).encode()) as api:
            with self.assertRaises(ValueError):
                drive_audio.remote_bytes('fixture.m4a', 'synthetic', len(data), sha)
            self.assertEqual(api.call_count, 1)

    def test_registration_rejects_bad_content_before_creating_registry(self):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        facts = dict(name='fixture.m4a', file_id='synthetic', size=3, sha256='invalid', duration=30)
        ram = drive_audio.AudioRAM(loader=lambda *args: b'bad')
        with patch.object(drive_audio, 'RAM', ram), self.assertRaises(ValueError):
            drive_audio.register(con, 'fixture', facts)
        self.assertIsNone(drive_audio.lookup(con, 'fixture'))

    def test_upload_bytes_verifies_server_sha256_size_and_folder(self):
        data = b'direct ram audio bytes'
        sha = hashlib.sha256(data).hexdigest()
        response_payload = json.dumps(dict(
            id='driveFile123', name='Artist — Track.webm', size=str(len(data)),
            parents=['folder123'], sha256Checksum=sha, capabilities=dict(canDownload=True)
        )).encode('utf-8')
        seen = {}
        class FakeResponse:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return response_payload
        def fake_open(req, timeout=None):
            seen['url'] = req.full_url
            seen['method'] = req.get_method()
            seen['body'] = req.data
            return FakeResponse()
        with patch.object(drive_audio, '_retry_after', 0), \
             patch.object(drive_audio, 'access_token', return_value='synthetic-token'), \
             patch.object(drive_audio, 'folder_id', return_value='folder123'), \
             patch.object(drive_audio, 'urlopen', side_effect=fake_open):
            result = drive_audio.upload_bytes(data, 'Artist — Track.webm', sha256=sha)
        self.assertEqual(result, dict(name='Artist — Track.webm', file_id='driveFile123', size=len(data), sha256=sha))
        self.assertIn('uploadType=multipart', seen['url'])
        self.assertIn('sha256Checksum', seen['url'])
        self.assertEqual(seen['method'], 'POST')
        self.assertIn(data, seen['body'])

        bad_payload = json.dumps(dict(
            id='driveFile123', name='Artist — Track.webm', size=str(len(data)),
            parents=['folder123'], sha256Checksum='0' * 64, capabilities=dict(canDownload=True)
        )).encode('utf-8')
        class BadResponse(FakeResponse):
            def read(self, n=-1): return bad_payload
        with patch.object(drive_audio, '_retry_after', 0), \
             patch.object(drive_audio, 'access_token', return_value='synthetic-token'), \
             patch.object(drive_audio, 'folder_id', return_value='folder123'), \
             patch.object(drive_audio, 'urlopen', return_value=BadResponse()), \
             self.assertRaises(ValueError):
            drive_audio.upload_bytes(data, 'Artist — Track.webm', sha256=sha)

    def test_archive_bytes_registers_without_readback_and_deduplicates_equal_bytes(self):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        catalog.ensure(con)
        catalog.capture_track(con, 'youtube', dict(videoId='AbCdEf123_-', title='Track',
                              artists=[dict(id='a1', name='Artist')]), 'api:fixture')
        data = b'ram audio payload'
        sha = hashlib.sha256(data).hexdigest()
        ram = drive_audio.AudioRAM(loader=lambda *a: (_ for _ in ()).throw(AssertionError('no readback')))
        uploaded = dict(name='Artist — Track.webm', file_id='fileA', size=len(data), sha256=sha)
        with patch.object(drive_audio, 'RAM', ram), \
             patch.object(drive_audio, 'upload_bytes', return_value=uploaded) as upload:
            first = drive_audio.archive_bytes(con, 'AbCdEf123_-', data, '.webm', 180.0, sha256=sha)
            second = drive_audio.archive_bytes(con, 'ZyXwVu987_-', data, '.webm', 180.0, sha256=sha)
        self.assertEqual(upload.call_count, 1)
        self.assertEqual(upload.call_args.args[1], 'Artist — Track.webm')
        self.assertEqual(first['file_id'], 'fileA')
        self.assertEqual(second['file_id'], 'fileA')
        self.assertEqual(drive_audio.lookup(con, 'AbCdEf123_-')['sha256'], sha)
        self.assertEqual(drive_audio.lookup(con, 'ZyXwVu987_-')['file_id'], 'fileA')

    def test_concurrent_api_read_is_not_blocked_by_in_flight_upload(self):
        entered, release = threading.Event(), threading.Event()
        data = b'concurrent upload'
        sha = hashlib.sha256(data).hexdigest()
        upload_resp = json.dumps(dict(
            id='fileUp', name='up.webm', size=str(len(data)), parents=['folder'],
            sha256Checksum=sha, capabilities=dict(canDownload=True)
        )).encode()
        class FakeResp:
            def __init__(self, body): self.body = body
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return self.body
        def fake_open(req, timeout=None):
            if 'uploadType=multipart' in req.full_url:
                entered.set()
                release.wait(2)
                return FakeResp(upload_resp)
            return FakeResp(b'playback-bytes')
        with patch.object(drive_audio, '_retry_after', 0), \
             patch.object(drive_audio, 'access_token', return_value='tok'), \
             patch.object(drive_audio, 'folder_id', return_value='folder'), \
             patch.object(drive_audio, 'urlopen', side_effect=fake_open):
            worker = threading.Thread(target=drive_audio.upload_bytes, args=(data, 'up.webm'))
            worker.start()
            try:
                self.assertTrue(entered.wait(1))
                self.assertEqual(drive_audio.api('filePlay', 'alt=media', 64), b'playback-bytes')
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())

    def test_count_and_archive_rate_handle_missing_table_and_rolling_window(self):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        self.assertEqual(drive_audio.count(con), 0)
        self.assertEqual(drive_audio.archive_rate(con), dict(tracks=0, tracks_per_second=0.0, mbps=0.0, window_seconds=60))
        data = b'drive count fixture'
        sha = hashlib.sha256(data).hexdigest()
        drive_audio.register_verified(con, 'vid1', dict(name='a.webm', file_id='f1', size=3_000_000, sha256=sha, duration=120.0))
        drive_audio.register_verified(con, 'vid2', dict(name='b.webm', file_id='f2', size=4_500_000, sha256=sha, duration=120.0))
        drive_audio.register_verified(con, 'vid_old', dict(name='c.webm', file_id='f3', size=5_000_000, sha256=sha, duration=120.0))
        con.execute("update drive_audio set verified_at=verified_at-600 where videoId='vid_old'")
        con.commit()
        self.assertEqual(drive_audio.count(con), 3)
        rate = drive_audio.archive_rate(con, window_seconds=60.0)
        self.assertEqual(rate['tracks'], 3)
        self.assertEqual(rate['tracks_per_second'], round(2 / 60.0, 2))
        self.assertEqual(rate['mbps'], round(7_500_000 * 8.0 / 1_000_000.0 / 60.0, 2))
        self.assertEqual(rate['window_seconds'], 60)

    def test_only_complete_oauth_response_creates_private_config(self):
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory)
            config = private / 'rclone.conf'
            with patch.object(drive_audio, 'PRIVATE', private), patch.object(drive_audio, 'CONFIG', config), \
                 patch.object(drive_audio, 'folder_id', return_value='synthetic-folder'):
                self.assertFalse(drive_audio.save_token('diagnostic {invalid} {"access_token":"test"}'))
                self.assertFalse(config.exists())
                token = json.dumps(dict(access_token='synthetic', refresh_token='synthetic-refresh'))
                self.assertTrue(drive_audio.save_token('Paste this:\n' + token + '\nEnd'))
                self.assertIn('synthetic-folder', config.read_text())
                with self.assertRaises(FileExistsError):
                    drive_audio.save_token(token)


class RAMTests(unittest.TestCase):
    def test_slow_prefetch_does_not_block_buffered_audio(self):
        waiting, release = threading.Event(), threading.Event()
        def load(name, *args):
            if name == 'new':
                waiting.set()
                if not release.wait(2):
                    raise TimeoutError('test prefetch timed out')
            return name.encode()
        ram = drive_audio.AudioRAM(budget=9, loader=load)
        def get(name):
            return ram.get(name, name, len(name), hashlib.sha256(name.encode()).hexdigest())
        get('old')
        worker = threading.Thread(target=get, args=('new',))
        worker.start()
        try:
            self.assertTrue(waiting.wait(1))
            self.assertTrue(ram.lock.acquire(timeout=.2))
            ram.lock.release()
            self.assertEqual(get('old'), b'old')
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())

    def test_prebuffer_is_reused_and_old_tracks_are_evicted(self):
        calls = []
        def load(name, file_id, size, sha):
            calls.append(file_id)
            return name.encode()
        ram = drive_audio.AudioRAM(budget=6, loader=load)
        def get(name):
            return ram.get(name, name, len(name), hashlib.sha256(name.encode()).hexdigest())
        self.assertEqual(get('abc'), b'abc')
        self.assertIs(get('abc'), get('abc'))
        get('def')
        get('ghi')
        self.assertEqual(calls, ['abc', 'def', 'ghi'])
        self.assertEqual(sum(map(len, ram.entries.values())), 6)
        get('abc')
        self.assertEqual(calls[-1], 'abc')

    def test_oversized_and_mismatched_recordings_never_enter_cache(self):
        ram = drive_audio.AudioRAM(budget=3, loader=lambda *args: b'bad')
        sha = hashlib.sha256(b'good').hexdigest()
        with self.assertRaises(ValueError):
            ram.get('file', 'id', 4, sha)
        with self.assertRaises(ValueError):
            ram.get('file', 'id', 3, sha)
        self.assertFalse(ram.entries)

    def test_bytes_in_hand_enter_the_cache_only_when_they_are_the_recording(self):
        ram = drive_audio.AudioRAM(budget=8, loader=lambda *args: self.fail('no download'))
        facts = dict(name='a.m4a', file_id='id', size=4, sha256=hashlib.sha256(b'good').hexdigest())
        for wrong in (b'evil', b'good!', b''):
            with self.assertRaises(ValueError):
                ram.put(facts, wrong)
        self.assertFalse(ram.entries)
        ram.put(facts, b'good')
        self.assertEqual(ram.get('a.m4a', 'id', 4, facts['sha256']), b'good')
        big = b'0123456789'
        with self.assertRaises(ValueError):
            ram.put(dict(name='b.m4a', file_id='big', size=len(big), sha256=hashlib.sha256(big).hexdigest()), big)


class LoginExpired(unittest.TestCase):
    """2026-12-08: an expired Google login emptied the queue with no sign in the page."""

    def test_authorization_failure_shows_until_a_request_succeeds(self):
        drive_audio.AUTH['expired_at'] = 0.0
        self.assertEqual(drive_audio.auth_state(), 'ok')
        drive_audio.DriveError('authorization_required')
        self.assertEqual(drive_audio.auth_state(), 'expired')
        drive_audio.DriveError('rate_limited')
        self.assertEqual(drive_audio.auth_state(), 'expired')
        drive_audio._mark_request_ok()
        self.assertEqual(drive_audio.auth_state(), 'ok')

    def test_a_refresh_google_refuses_counts_as_login_expired_and_keeps_googles_words_out(self):
        drive_audio.AUTH['expired_at'] = 0.0
        old = dict(access_token='old', refresh_token='synthetic-refresh', expiry='2000-01-01T00:00:00Z')
        refused = HTTPError(drive_audio.OAUTH_TOKEN, 400, 'Bad Request', {}, io.BytesIO(
            b'{"error":"invalid_grant","error_description":"Token has been expired or revoked."}'))
        with tempfile.TemporaryDirectory() as directory:
            config = login_file(directory, old)
            before = config.read_bytes()
            with patch.object(drive_audio, 'PRIVATE', Path(directory)), patch.object(drive_audio, 'CONFIG', config), \
                 patch.object(drive_audio, 'urlopen', side_effect=refused):
                with self.assertRaises(drive_audio.DriveError) as caught:
                    drive_audio.access_token()
            self.assertEqual(config.read_bytes(), before)   # the old login stays until a new sign-in replaces it
        self.assertEqual(caught.exception.args, ('authorization_required',))
        self.assertIsNone(caught.exception.__cause__)
        self.assertEqual(drive_audio.auth_state(), 'expired')
        drive_audio._mark_request_ok()


class SignIn(unittest.TestCase):
    """The Google sign-in is the player's own code (docs/adr/0003): no rclone, a one-time local address, PKCE."""

    CLIENT = dict(client_id='synthetic-client', client_secret='synthetic-client-secret')

    def consent(self, reply):
        """A browser for authorize(): takes the consent URL and answers on the local address like Google's redirect."""
        seen = {}
        def show(url):
            seen['url'] = url
            asked = {key: value[0] for key, value in parse_qs(urlparse(url).query).items()}
            seen['asked'] = asked
            def browser():
                target = urlparse(asked['redirect_uri'])
                seen['status'] = []
                for path in reply(asked):
                    connection = http.client.HTTPConnection(target.hostname, target.port, timeout=5)
                    connection.request('GET', path)
                    response = connection.getresponse()
                    seen['status'].append(response.status)
                    seen['page'] = response.read().decode('utf-8')
                    connection.close()
            seen['browser'] = threading.Thread(target=browser, daemon=True)
            seen['browser'].start()
        return seen, show

    def test_consent_runs_on_a_local_address_with_pkce_and_ignores_requests_that_are_not_googles(self):
        seen, show = self.consent(lambda asked: ['/favicon.ico', '/?state=someone-else&code=stolen',
                                                 '/?state=' + asked['state'] + '&code=synthetic-code'])
        sent = []
        def google(fields):
            sent.append(fields)
            return dict(access_token='new', refresh_token='new-refresh', expires_in=3599, token_type='Bearer')
        with patch.object(drive_audio, '_oauth_request', side_effect=google):
            token = drive_audio.authorize(self.CLIENT, 10, show)
        seen['browser'].join(5)
        asked = seen['asked']
        self.assertTrue(seen['url'].startswith('https://accounts.google.com/o/oauth2/v2/auth?'))
        self.assertRegex(asked['redirect_uri'], r'^http://127\.0\.0\.1:[0-9]+/$')
        self.assertEqual({key: asked[key] for key in ('client_id', 'response_type', 'scope', 'access_type', 'prompt',
                                                      'code_challenge_method')},
                         dict(client_id='synthetic-client', response_type='code',
                              scope='https://www.googleapis.com/auth/drive', access_type='offline', prompt='consent',
                              code_challenge_method='S256'))
        self.assertNotIn('synthetic-client-secret', seen['url'])
        self.assertEqual(seen['status'], [404, 404, 200])
        self.assertIn('Готово', seen['page'])
        self.assertEqual(len(sent), 1)
        fields = sent[0]
        self.assertEqual({key: fields[key] for key in ('client_id', 'client_secret', 'code', 'redirect_uri', 'grant_type')},
                         dict(self.CLIENT, code='synthetic-code', redirect_uri=asked['redirect_uri'],
                              grant_type='authorization_code'))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(fields['code_verifier'].encode()).digest()).rstrip(b'=').decode()
        self.assertEqual(challenge, asked['code_challenge'])
        self.assertEqual((token['access_token'], token['refresh_token']), ('new', 'new-refresh'))
        # The one-time address is closed once the answer came.
        target = urlparse(asked['redirect_uri'])
        with self.assertRaises(OSError):
            http.client.HTTPConnection(target.hostname, target.port, timeout=2).request('GET', '/')

    def test_a_refused_or_unanswered_consent_gives_no_token_and_asks_google_nothing(self):
        seen, show = self.consent(lambda asked: ['/?state=' + asked['state'] + '&error=access_denied'])
        with patch.object(drive_audio, '_oauth_request', side_effect=AssertionError('no code to exchange')):
            self.assertIsNone(drive_audio.authorize(self.CLIENT, 10, show))
            seen['browser'].join(5)
            self.assertIn('не выполнен', seen['page'])
            started = time.monotonic()
            self.assertIsNone(drive_audio.authorize(self.CLIENT, 0.3, lambda url: None))
            self.assertLess(time.monotonic() - started, 5)

    def folder(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        private = Path(directory.name)
        for name, value in dict(PRIVATE=private, CONFIG=private / 'rclone.conf', STATUS=private / 'connection.json',
                                SETTINGS=private / 'settings.json', CLIENT_FILE=private / 'oauth-client.json').items():
            patcher = patch.object(drive_audio, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        (private / 'settings.json').write_text(json.dumps(dict(folder_id='synthetic-folder')), encoding='utf-8')
        return private

    def status(self):
        return json.loads(drive_audio.STATUS.read_text(encoding='utf-8'))

    def test_first_sign_in_needs_the_oauth_client_file_and_says_so(self):
        private = self.folder()
        with patch.object(drive_audio, 'authorize', side_effect=AssertionError('no client, no consent')):
            drive_audio.connect()
        self.assertEqual(self.status(), dict(state='client_required'))
        self.assertFalse((private / 'rclone.conf').exists())

    def test_first_sign_in_hands_the_consent_url_to_the_caller_and_saves_the_login_with_its_client(self):
        private = self.folder()
        (private / 'oauth-client.json').write_text(json.dumps(dict(installed=self.CLIENT)), encoding='utf-8')
        shown = []
        def consent(client, timeout, show):
            self.assertEqual(client, self.CLIENT)
            show('https://accounts.google.com/synthetic-consent')
            shown.append(self.status())
            return dict(access_token='new', token_type='Bearer', refresh_token='new-refresh', expiry='2099-01-01T00:00:00+00:00')
        with patch.object(drive_audio, 'authorize', side_effect=consent), \
             patch.object(drive_audio.webbrowser, 'open', side_effect=AssertionError('the caller opens the page')):
            drive_audio.connect()
        self.assertEqual(shown, [dict(state='awaiting_authorization', url='https://accounts.google.com/synthetic-consent')])
        self.assertEqual(self.status(), dict(state='configured'))
        kept = saved_login(private / 'rclone.conf')
        self.assertEqual(json.loads(kept.pop('token'))['refresh_token'], 'new-refresh')
        self.assertEqual(kept, dict(self.CLIENT, type='drive', scope='drive', root_folder_id='synthetic-folder'))
        with patch.object(drive_audio, 'authorize', return_value=None):
            drive_audio.connect()      # a login exists: nothing to do
        self.assertEqual(self.status(), dict(state='configured'))

    def test_a_failed_first_sign_in_leaves_no_login(self):
        private = self.folder()
        (private / 'oauth-client.json').write_text(json.dumps(dict(installed=self.CLIENT)), encoding='utf-8')
        for failure in (dict(return_value=None), dict(side_effect=drive_audio.DriveError('connection_failed'))):
            with patch.object(drive_audio, 'authorize', **failure):
                drive_audio.connect()
            self.assertEqual(self.status(), dict(state='authorization_failed'))
            self.assertFalse((private / 'rclone.conf').exists())
        drive_audio._mark_request_ok()

    def test_signing_in_again_replaces_only_the_token_and_clears_the_expired_mark(self):
        private = self.folder()
        login_file(private, dict(access_token='old', refresh_token='old-refresh', expiry='2000-01-01T00:00:00Z'))
        opened = []
        def consent(client, timeout, show):
            self.assertEqual(client, self.CLIENT)
            self.assertEqual(self.status(), dict(state='reconnecting'))
            show('https://accounts.google.com/synthetic-consent')
            return dict(access_token='new', token_type='Bearer', refresh_token='new-refresh', expiry='2099-01-01T00:00:00+00:00')
        drive_audio.DriveError('authorization_required')
        self.assertEqual(drive_audio.auth_state(), 'expired')
        with patch.object(drive_audio, 'authorize', side_effect=consent), \
             patch.object(drive_audio.webbrowser, 'open', side_effect=opened.append):
            self.assertTrue(drive_audio.reconnect())
        self.assertEqual(opened, ['https://accounts.google.com/synthetic-consent'])
        self.assertEqual(self.status(), dict(state='configured'))
        self.assertEqual(drive_audio.auth_state(), 'ok')
        kept = saved_login(private / 'rclone.conf')
        self.assertEqual(json.loads(kept.pop('token'))['refresh_token'], 'new-refresh')
        self.assertEqual(kept, dict(self.CLIENT, type='drive', scope='drive', root_folder_id='synthetic-folder'))
        with patch.object(drive_audio, 'urlopen', side_effect=AssertionError('the new token still lasts')):
            self.assertEqual(drive_audio.access_token(), 'new')

    def test_a_refused_second_sign_in_keeps_the_old_login_and_the_expired_mark(self):
        private = self.folder()
        config = login_file(private, dict(access_token='old', refresh_token='old-refresh', expiry='2000-01-01T00:00:00Z'))
        before = config.read_bytes()
        drive_audio.DriveError('authorization_required')
        with patch.object(drive_audio, 'authorize', return_value=None), patch.object(drive_audio.webbrowser, 'open'):
            self.assertFalse(drive_audio.reconnect())
        self.assertEqual(self.status(), dict(state='authorization_failed'))
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(drive_audio.auth_state(), 'expired')
        self.assertFalse(drive_audio.AUTH['reconnecting'])
        drive_audio._mark_request_ok()

    def test_a_login_rclone_made_with_its_shared_client_signs_in_again_with_the_client_file(self):
        private = self.folder()
        config = login_file(private, dict(access_token='old', refresh_token='old-refresh', expiry='2000-01-01T00:00:00Z'),
                            client=False)
        with patch.object(drive_audio, 'authorize', side_effect=AssertionError('no client, no consent')):
            self.assertFalse(drive_audio.reconnect())
        self.assertEqual(self.status(), dict(state='client_required'))
        (private / 'oauth-client.json').write_text(json.dumps(dict(installed=self.CLIENT)), encoding='utf-8')
        token = dict(access_token='new', token_type='Bearer', refresh_token='new-refresh', expiry='2099-01-01T00:00:00+00:00')
        with patch.object(drive_audio, 'authorize', return_value=token) as consent:
            self.assertTrue(drive_audio.reconnect())
        self.assertEqual(consent.call_args.args[0], self.CLIENT)
        kept = saved_login(config)
        self.assertEqual(json.loads(kept.pop('token'))['access_token'], 'new')
        self.assertEqual(kept, dict(self.CLIENT, type='drive', scope='drive', root_folder_id='synthetic-folder'))

    def test_the_tray_sign_in_opens_the_consent_page_or_stops_when_no_client_is_there(self):
        import server
        private = self.folder()
        pause, sign_in, ended = time.sleep, drive_audio.connect, threading.Event()
        def connect():      # the sign-in runs in its own thread: the test waits for its end before it leaves the folder
            try:
                sign_in()
            finally:
                ended.set()
        (private / 'connection.json').write_text(json.dumps(dict(
            state='awaiting_authorization', url='https://accounts.google.com/left-by-an-earlier-attempt')), encoding='utf-8')
        with patch.object(server.time, 'sleep', side_effect=lambda seconds: pause(0.01)), \
             patch.object(drive_audio, 'connect', side_effect=connect), patch.object(server.webbrowser, 'open') as opened:
            self.assertFalse(server.drive_login())      # no login and no client file: nothing to open
            self.assertTrue(ended.wait(5))
            opened.assert_not_called()
            self.assertEqual(self.status(), dict(state='client_required'))
            self.assertEqual(server.account_states()['drive'], 'needs-client')
            (private / 'oauth-client.json').write_text(json.dumps(dict(installed=self.CLIENT)), encoding='utf-8')
            ended.clear()
            answered = threading.Event()
            def consent(client, timeout, show):
                show('https://accounts.google.com/synthetic-consent')
                answered.wait(5)
                return None
            with patch.object(drive_audio, 'authorize', side_effect=consent):
                try:
                    self.assertTrue(server.drive_login())
                    opened.assert_called_once_with('https://accounts.google.com/synthetic-consent')
                    self.assertEqual(server.account_states()['drive'], 'none')
                finally:
                    answered.set()
                    self.assertTrue(ended.wait(5))
            self.assertEqual(self.status(), dict(state='authorization_failed'))

    def test_the_player_starts_no_other_program_for_drive(self):
        source = Path(drive_audio.__file__).read_text(encoding='utf-8')
        self.assertNotIn('subprocess', source)
        self.assertFalse(hasattr(drive_audio, 'RCLONE'))


class FakeDrive:
    """Google's token endpoint, which refuses every renewal (the login expired), and Drive's file API, behind
    drive_audio.urlopen, offline. Every request is noted."""

    def __init__(self, files, tokens):
        self.files = files            # file_id -> bytes
        self.tokens = tokens          # access tokens Drive accepts
        self.rate_limited = 0         # this many Drive reads are answered with 429
        self.requests = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        if url == drive_audio.OAUTH_TOKEN:
            self.requests.append('token')
            raise HTTPError(url, 400, 'Bad Request', {}, io.BytesIO(b'{"error":"invalid_grant"}'))
        address = urlparse(url)
        file_id = address.path.rsplit('/', 1)[-1]
        self.requests.append(('media' if address.query == 'alt=media' else 'facts', file_id))
        if self.rate_limited:
            self.rate_limited -= 1
            raise HTTPError(url, 429, 'Too Many Requests', {}, io.BytesIO(b'{}'))
        if request.get_header('Authorization') not in {'Bearer ' + token for token in self.tokens}:
            raise HTTPError(url, 401, 'Unauthorized', {}, io.BytesIO(b'{}'))
        data = self.files[file_id]
        if address.query == 'alt=media':
            return Answer(data)
        return Answer(dict(id=file_id, size=str(len(data)), parents=['synthetic-folder'],
                           capabilities=dict(canDownload=True)))


class PrefetchBar(unittest.TestCase):
    """Issue 291: a failed download bars its recording for a minute only when the error is about that recording.
    A refused sign-in or Drive's rate limit is not, so the recording is asked for again the moment Drive can answer."""

    EXPIRED = dict(access_token='old', refresh_token='old-refresh', expiry='2000-01-01T00:00:00Z')
    WORKING = dict(access_token='new', token_type='Bearer', refresh_token='new-refresh',
                   expiry='2099-01-01T00:00:00+00:00')

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.private = Path(directory.name) / 'drive'
        self.private.mkdir()
        (self.private / 'settings.json').write_text(json.dumps(dict(folder_id='synthetic-folder')), encoding='utf-8')
        self.clock = [1000.0]    # drive_audio's monotonic clock; only the test moves it
        clock = SimpleNamespace(monotonic=lambda: self.clock[0], time=time.time, sleep=time.sleep)
        state = dict(PRIVATE=self.private, CONFIG=self.private / 'rclone.conf', STATUS=self.private / 'connection.json',
                     SETTINGS=self.private / 'settings.json', CLIENT_FILE=self.private / 'oauth-client.json',
                     DISK=Path(directory.name) / 'audio', RAM=drive_audio.AudioRAM(), _jobs=queue.Queue(maxsize=8),
                     _pending=set(), _failed_until={}, _last_failure_log={}, _worker=None, _retry_after=0,
                     _rate_limit_streak=0, AUTH=dict(expired_at=0.0, client_required=False), time=clock)
        for name, value in state.items():
            patcher = patch.object(drive_audio, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.recordings, files = {}, {}
        for letter in 'abc':
            files['file-' + letter] = data = ('synthetic recording ' + letter).encode()
            self.recordings[letter] = dict(name=letter + '.m4a', file_id='file-' + letter, size=len(data),
                                           sha256=hashlib.sha256(data).hexdigest())
        self.drive = FakeDrive(files, tokens={'new'})
        patcher = patch.object(drive_audio, 'urlopen', self.drive)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.end_worker)    # runs first, while the worker still reads this test's queue

    def end_worker(self):
        """No prefetch worker outlives its test: one left waiting would take jobs from the next queue it reads."""
        class End(dict):
            def __getitem__(self, key):
                raise SystemExit    # ends the worker's thread quietly
        if drive_audio._worker is not None:
            drive_audio._jobs.put(End())
            drive_audio._worker.join(5)
            self.assertFalse(drive_audio._worker.is_alive())

    def ask(self, letters):
        """The selection asks Drive for these recordings; returns once the prefetch worker has finished them."""
        for letter in letters:
            drive_audio.prefetch(self.recordings[letter])
        deadline = time.monotonic() + 10
        while drive_audio._pending:
            if time.monotonic() > deadline:
                self.fail('the prefetch worker did not finish')
            time.sleep(0.01)

    def on_disk(self):
        return ''.join(letter for letter, facts in self.recordings.items() if drive_audio.on_disk(facts))

    def test_after_the_listener_signs_in_again_a_recording_that_failed_a_moment_before_is_asked_at_once(self):
        login_file(self.private, self.EXPIRED)
        self.ask('a')
        self.assertEqual(self.drive.requests, ['token'])
        self.assertEqual(drive_audio.auth_state(), 'expired')
        self.clock[0] += 5
        with patch.object(drive_audio, 'authorize', return_value=self.WORKING), \
             patch.object(drive_audio.webbrowser, 'open'):
            self.assertTrue(drive_audio.reconnect())
        self.ask('a')
        self.assertEqual(self.drive.requests, ['token', ('facts', 'file-a'), ('media', 'file-a')])
        self.assertEqual(self.on_disk(), 'a')
        self.assertEqual(drive_audio.auth_state(), 'ok')

    def test_a_refused_sign_in_bars_no_recording_and_google_is_asked_once_a_minute_not_once_per_recording(self):
        login_file(self.private, self.EXPIRED)
        self.ask('abc')
        self.assertEqual(self.drive.requests, ['token'])    # one refused renewal, not one per recording
        self.clock[0] += 5
        self.ask('abc')                                      # asked again within the minute: Google is not
        self.assertEqual(self.drive.requests, ['token'])
        self.clock[0] += 56
        self.ask('a')        # a minute later the sign-in is tried again, so a stale "expired" never stops downloads
        self.assertEqual(self.drive.requests, ['token', 'token'])
        self.clock[0] += 1
        login_file(self.private, self.WORKING)               # the login renewed, here by another process
        self.ask('abc')
        self.assertEqual(self.on_disk(), 'abc')
        self.assertEqual(self.drive.requests[2:], [(kind, 'file-' + letter) for letter in 'abc'
                                                   for kind in ('facts', 'media')])

    def test_when_drives_rate_limit_window_ends_every_recording_that_failed_in_it_is_asked_at_once(self):
        login_file(self.private, self.WORKING)
        self.drive.rate_limited = 1
        self.ask('a')                     # Drive answers 429: no Drive read for 10 s
        self.assertEqual(self.drive.requests, [('facts', 'file-a')])
        self.clock[0] += 5
        self.ask('ab')                    # inside the window: refused here, without a request
        self.assertEqual(self.drive.requests, [('facts', 'file-a')])
        self.assertEqual(self.on_disk(), '')
        self.clock[0] += 6                # the window has ended, well before a minute
        self.ask('ab')
        self.assertEqual(self.on_disk(), 'ab')
        self.assertEqual(self.drive.requests[1:], [(kind, 'file-' + letter) for letter in 'ab'
                                                   for kind in ('facts', 'media')])

    def test_after_a_new_sign_in_the_log_shows_a_failure_again_at_once(self):
        login_file(self.private, self.EXPIRED)
        refused = drive_audio.DriveError('authorization_required')
        with patch('music.log') as log:
            drive_audio._log_failure(refused)
            drive_audio._log_failure(refused)          # once a minute
            with patch.object(drive_audio, 'authorize', return_value=self.WORKING), \
                 patch.object(drive_audio.webbrowser, 'open'):
                self.assertTrue(drive_audio.reconnect())
            drive_audio._log_failure(refused)
        self.assertEqual(log.call_count, 2)


if __name__ == '__main__':
    unittest.main()
