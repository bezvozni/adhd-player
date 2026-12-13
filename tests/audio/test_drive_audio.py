import json
import hashlib
import io
import sqlite3
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import drive_audio
import catalog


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
            ram = drive_audio.AudioRAM(loader=lambda *args: path.read_bytes())
            responses = [b'', json.dumps(dict(ID='synthetic', Size=path.stat().st_size)).encode()]
            with patch.object(drive_audio, 'RAM', ram), patch.object(drive_audio, 'run', side_effect=responses) as remote:
                facts = drive_audio.archive(con, 'fixture', path, 30)
                self.assertEqual(facts['name'], sha + '.m4a')
                self.assertEqual(drive_audio.lookup(con, 'fixture')['sha256'], sha)
                self.assertTrue(path.exists())
                self.assertEqual(drive_audio.archive(con, 'fixture', path, 30), facts)
                self.assertEqual(remote.call_count, 2)

    def test_bad_upload_keeps_original_and_does_not_register(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.m4a'
            path.write_bytes(b'fixture')
            con = sqlite3.connect(':memory:')
            self.addCleanup(con.close)
            responses = [b'', json.dumps(dict(ID='synthetic', Size=path.stat().st_size)).encode()]
            with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM(loader=lambda *args: b'wrong')), \
                 patch.object(drive_audio, 'run', side_effect=responses), self.assertRaises(ValueError):
                drive_audio.archive(con, 'fixture', path, 30)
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

    def test_expired_own_token_is_renewed_by_rclone_without_reauthorizing(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'rclone.conf'
            def write(expiry, token):
                config.write_text('[music-drive]\ntoken = ' + json.dumps(
                    dict(expiry=expiry, access_token=token, refresh_token='synthetic-refresh')))
            write('2000-01-01T00:00:00Z', 'old')
            def renew(*args):
                write('2099-01-01T00:00:00Z', 'renewed')
                return b'{}'
            with patch.object(drive_audio, 'CONFIG', config), patch.object(drive_audio, 'run', side_effect=renew) as run:
                self.assertEqual(drive_audio.access_token(), 'renewed')
                self.assertEqual(drive_audio.access_token(), 'renewed')
                self.assertEqual(run.call_count, 1)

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

    def test_rate_limit_is_distinct_and_prevents_immediate_retry(self):
        result = type('Result', (), dict(returncode=1, stderr=b'403 rateLimitExceeded'))()
        with patch.object(drive_audio, '_retry_after', 0), patch.object(
            drive_audio.subprocess, 'run', return_value=result
        ) as command:
            with self.assertRaisesRegex(drive_audio.DriveError, 'rate_limited'):
                drive_audio.run('lsjson', 'music-drive:')
            with self.assertRaisesRegex(drive_audio.DriveError, 'rate_limited'):
                drive_audio.run('lsjson', 'music-drive:')
            self.assertEqual(command.call_count, 1)

    def test_registration_rejects_bad_content_before_creating_registry(self):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        facts = dict(name='fixture.m4a', file_id='synthetic', size=3, sha256='invalid', duration=30)
        ram = drive_audio.AudioRAM(loader=lambda *args: b'bad')
        with patch.object(drive_audio, 'RAM', ram), self.assertRaises(ValueError):
            drive_audio.register(con, 'fixture', facts)
        self.assertIsNone(drive_audio.lookup(con, 'fixture'))

    def test_upload_bytes_verifies_server_sha256_size_and_folder_without_rclone(self):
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
             patch.object(drive_audio, 'run', side_effect=AssertionError('rclone should not run')), \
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
             patch.object(drive_audio, 'run', side_effect=AssertionError('no rclone')), \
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


if __name__ == '__main__':
    unittest.main()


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

    def test_rclone_expired_token_message_counts_as_login_expired(self):
        drive_audio.AUTH['expired_at'] = 0.0
        stderr = (b'2026/12/08 12:00:00 NOTICE: couldn\'t fetch token: invalid_grant: maybe token expired? '
                  b'- try refreshing with "rclone config reconnect music-drive:"\n')
        done = Mock(returncode=1, stderr=stderr, stdout=b'')
        with patch.object(drive_audio.subprocess, 'run', return_value=done), patch.object(drive_audio, '_check_rate_limit'):
            with self.assertRaises(drive_audio.DriveError) as caught:
                drive_audio.run('about', 'music-drive:', '--json')
        self.assertEqual(caught.exception.args[0], 'authorization_required')
        self.assertEqual(drive_audio.auth_state(), 'expired')
        self.assertIn('NOTICE', drive_audio.command('about'))
        drive_audio._mark_request_ok()
