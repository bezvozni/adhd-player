import io
import hashlib
import json
from pathlib import Path
import tempfile
import time
import queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import local_audio
import music
import player
import server
import play_queue
import drive_audio
from tests.paths import ROOT


class LocalAudioTests(unittest.TestCase):
    def setUp(self):
        # TikTok is opt-in (M66); every platform is turned on so these tests see all four.
        scope = patch.dict('os.environ', {'MUSIC_PLATFORMS': 'youtube,spotify,soundcloud,tiktok'})
        scope.start(); self.addCleanup(scope.stop)
        self.tmp = tempfile.TemporaryDirectory(prefix='audio-test-', dir=ROOT / 'cache')
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        for key, value in {'HERE': str(self.home), 'DB': str(self.home / 'cache/music.sqlite')}.items():
            p = patch.object(music, key, value); p.start(); self.addCleanup(p.stop)
        self.con = music.db(); self.addCleanup(self.con.close)
        # _work() hands every prepared file to the audio-features thread, which opens its own database
        # connection; left running it keeps the temporary music.sqlite open (Windows cannot delete it).
        p = patch.object(local_audio.audio_features, 'submit', return_value=False); p.start(); self.addCleanup(p.stop)
        local_audio.table(self.con)
        self.path = self.home / 'cache/audio/fixture/audio.m4a'
        self.path.parent.mkdir(parents=True)
        self.data = bytes(range(256)) * 16
        self.path.write_bytes(self.data)
        self.con.execute("insert into local_audio(videoId,state,path,title,artists) values('sc:fixture','ready',?,'Momentum','Fixture Artist')", (str(self.path),))
        self.con.commit()

    def event(self, **kw):
        return dict({'videoId': 'sc:fixture', 'kind': 'end', 'dur': 100, 'dwell': 100,
                     'played': [[0, 100]], 'halfskip': False}, **kw)

    def queued_fixture(self):
        player._tables(self.con)
        play_queue.append(self.con, [dict(videoId='sc:fixture', title='Momentum', artists='Fixture Artist')], 1)
        self.con.commit()
        return play_queue.snapshot(self.con)[0]

    def test_draft_availability_excludes_retained_and_blocked_files(self):
        self.assertEqual(local_audio.status(self.con)['draft_available'], 1)
        self.assertEqual(local_audio.status(self.con, {'sc:fixture'})['draft_available'], 0)
        self.con.execute("update local_audio set retained=1")
        self.con.commit()
        status = local_audio.status(self.con)
        self.assertEqual(status['available'], 1)
        self.assertEqual(status['draft_available'], 0)
        self.assertEqual(status['primary_draft_available'], 0)

    def test_ready_audio_includes_measured_duration_from_existing_metadata(self):
        track = {'videoId': 'sc:fixture'}
        ready = local_audio.ready_tracks(self.con, [track])
        self.assertNotIn('duration_s', ready[0])
        metadata = self.path.with_name('source.json')
        metadata.write_text(json.dumps({'duration': 123.25}), encoding='utf-8')
        self.assertEqual(local_audio.ready_tracks(self.con, [track])[0]['duration_s'], 123.25)

    def response(self, range_header=None):
        h = server.Handler.__new__(server.Handler)
        h.path = '/api/audio?v=sc%3Afixture'
        h.headers = {'Range': range_header} if range_header else {}
        h.wfile = io.BytesIO(); result = {'headers': {}}
        h.send_response = lambda n: result.update(status=n)
        h.send_header = lambda k, v: result['headers'].update({k: v})
        h.end_headers = lambda: None
        h.do_GET(); result['body'] = h.wfile.getvalue()
        return result

    def test_audio_range_is_readable_while_selection_and_database_writes_are_busy(self):
        self.con.execute('begin immediate')
        try:
            with player._selection_lock, music._lock, patch.object(
                music, 'db', side_effect=AssertionError('audio request entered the writing database path')
            ):
                result = self.response('bytes=10-19')
        finally:
            self.con.rollback()
        self.assertEqual(result['status'], 206)
        self.assertEqual(result['body'], self.data[10:20])
        self.assertEqual(result['headers']['Content-Range'], f'bytes 10-19/{len(self.data)}')

    def test_cloud_audio_seeks_without_a_local_file_or_disk_fallback(self):
        facts = dict(name='fixture.m4a', file_id='synthetic', size=len(self.data),
                     sha256=hashlib.sha256(self.data).hexdigest(), duration=100)
        ram = drive_audio.AudioRAM(loader=lambda *args: self.data)
        with patch.object(drive_audio, 'RAM', ram):
            drive_audio.register(self.con, 'sc:fixture', facts)
            self.path.unlink()
            with patch.object(local_audio, 'audio_path', side_effect=AssertionError('disk fallback')):
                for header, expected in [('bytes=10-19', self.data[10:20]),
                                         ('bytes=-10', self.data[-10:]),
                                         ('bytes=20-', self.data[20:])]:
                    result = self.response(header)
                    self.assertEqual(result['status'], 206)
                    self.assertEqual(result['body'], expected)
                    self.assertEqual(result['headers']['Cache-Control'], 'no-store')
                self.assertEqual(self.response('bytes=999999-')['status'], 416)
                self.assertEqual(self.response()['body'], self.data)

    def test_cloud_failure_is_unavailable_and_never_plays_local_substitute(self):
        facts = dict(name='fixture.m4a', file_id='synthetic', size=len(self.data),
                     sha256=hashlib.sha256(self.data).hexdigest(), duration=100)
        with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM(loader=lambda *args: self.data)):
            drive_audio.register(self.con, 'sc:fixture', facts)
        with patch.object(drive_audio.RAM, 'get', side_effect=drive_audio.DriveError('rate_limited')), \
             patch.object(local_audio, 'audio_path', side_effect=AssertionError('disk fallback')):
            result = self.response()
        self.assertEqual(result['status'], 503)

    def test_cloud_queue_snapshot_stays_ready_while_writers_and_loader_are_busy(self):
        first = self.queued_fixture()
        self.con.execute("insert into local_audio(videoId,state,title,artists) "
                         "values('sc:second','ready','Second','Fixture Artist')")
        play_queue.append(self.con, [dict(videoId='sc:second', title='Second', artists='Fixture Artist')], 2)
        play_queue.policy(self.con)
        ram = drive_audio.AudioRAM(loader=lambda *args: self.data)
        with patch.object(drive_audio, 'RAM', ram):
            for vid in ('sc:fixture', 'sc:second'):
                drive_audio.register(self.con, vid, dict(name='fixture.m4a', file_id=vid.replace(':', '-'),
                    size=len(self.data), sha256=hashlib.sha256(self.data).hexdigest(), duration=100))
            self.con.execute('update local_audio set path=null')
            drive_audio.enable(self.con)
            expected = play_queue.snapshot(self.con)
            self.con.commit()
            # The reader must see the committed WAL snapshot, not this pending edit.
            self.con.execute('begin immediate')
            self.con.execute("update local_audio set state='error' where videoId='sc:second'")
            try:
                with player._selection_lock, music._lock, ram.load_lock, \
                     patch.object(music, '_lock', None), \
                     patch.object(music, 'db', side_effect=AssertionError('writing database path')), \
                     patch.object(local_audio, 'complete_path', side_effect=AssertionError('disk fallback')), \
                     patch.object(drive_audio, 'prefetch', side_effect=AssertionError('remote prefetch')), \
                     patch.object(ram, 'get', side_effect=AssertionError('remote load')), \
                     patch.object(play_queue, 'trust_profile', wraps=play_queue.trust_profile) as profile:
                    result = player.next_tracks(current='current', view=True, explore=True)
            finally:
                self.con.rollback()
        actual = result['tracks'] + result['exploration']
        self.assertEqual([(t['videoId'], t['queue_id']) for t in actual],
                         [(t['videoId'], t['queue_id']) for t in expected])
        self.assertEqual(actual[0]['queue_id'], first['queue_id'])
        self.assertTrue(all(t['audio_storage'] == 'google_drive' and t['duration_s'] == 100 for t in actual))
        self.assertEqual(actual[0]['audio_url'], '/api/audio?v=sc%3Afixture')
        self.assertEqual(profile.call_args.args[3], 2)
        self.assertEqual(play_queue.snapshot(self.con), expected)
        self.assertEqual(self.con.execute('select count(*) from queue_transitions').fetchone()[0], 0)

    def test_cloud_queue_snapshot_never_uses_disk_for_cold_or_unready_registration(self):
        self.queued_fixture()
        play_queue.policy(self.con)
        self.con.commit()
        ram = drive_audio.AudioRAM(loader=lambda *args: self.data)
        facts = dict(name='fixture.m4a', file_id='synthetic', size=len(self.data),
                     sha256=hashlib.sha256(self.data).hexdigest(), duration=100)
        with patch.object(drive_audio, 'RAM', ram):
            drive_audio.register(self.con, 'sc:fixture', facts)
            for ready, buffered in ((True, False), (False, True)):
                with self.subTest(ready=ready, buffered=buffered):
                    if buffered:
                        ram.get(facts['name'], facts['file_id'], facts['size'], facts['sha256'])
                    else:
                        ram.entries.clear()
                    self.con.execute('update local_audio set state=?', ('ready' if ready else 'error',))
                    self.con.commit()
                    with patch.object(local_audio, 'complete_path', side_effect=AssertionError('disk fallback')), \
                         patch.object(drive_audio, 'prefetch', side_effect=AssertionError('remote prefetch')):
                        self.assertIsNone(player._ready_queue_view('', False))

    def test_drive_primary_queue_snapshot_rejects_missing_cloud_mapping(self):
        self.queued_fixture()
        play_queue.policy(self.con)
        facts = dict(name='fixture.m4a', file_id='synthetic', size=len(self.data),
                     sha256=hashlib.sha256(self.data).hexdigest(), duration=100)
        with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM(loader=lambda *args: self.data)):
            drive_audio.register(self.con, 'sc:fixture', facts)
            drive_audio.enable(self.con)
            self.con.execute('delete from drive_audio')
            self.con.commit()
            with patch.object(local_audio, 'complete_path', side_effect=AssertionError('disk fallback')):
                self.assertIsNone(player._ready_queue_view('', False))

    def test_cloud_ready_and_retention_do_not_require_or_remove_local_audio(self):
        player._tables(self.con)
        facts = dict(name='fixture.m4a', file_id='synthetic', size=len(self.data),
                     sha256=hashlib.sha256(self.data).hexdigest(), duration=100)
        with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM(loader=lambda *args: self.data)):
            drive_audio.register(self.con, 'sc:fixture', facts)
            self.path.unlink()
            ready = local_audio.ready_tracks(self.con, [dict(videoId='sc:fixture')])
            self.assertEqual(ready[0]['audio_storage'], 'google_drive')
            self.assertEqual(local_audio.status(self.con)['prepared'], 1)
            local_audio.finish(self.con, self.event(kind='alt_x', dwell=2))
            self.assertEqual(self.con.execute('select state from local_audio').fetchone()[0], 'ready')
            local_audio.finish(self.con, self.event())
            self.assertEqual(local_audio.status(self.con)['library'], 1)
            self.assertEqual(local_audio.library_tracks(self.con)[0]['videoId'], 'sc:fixture')

    def test_cloud_cold_track_is_not_announced_ready_or_redownloaded_to_disk(self):
        facts = dict(name='fixture.m4a', file_id='synthetic', size=len(self.data),
                     sha256=hashlib.sha256(self.data).hexdigest(), duration=100)
        with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM(loader=lambda *args: self.data)):
            drive_audio.register(self.con, 'sc:fixture', facts)
        with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM()), \
             patch.object(drive_audio, 'prefetch') as prefetch, \
             patch.object(local_audio, 'download', side_effect=AssertionError('disk download')):
            self.assertEqual(local_audio.ready_tracks(self.con, [dict(videoId='sc:fixture')]), [])
            self.assertEqual(local_audio.status(self.con)['prepared'], 0)
            local_audio.prepare(self.con, [dict(videoId='sc:fixture')], prune=True)
            self.assertTrue(prefetch.called)
            self.assertTrue(self.path.exists())
            self.assertEqual(self.con.execute('select state from local_audio').fetchone()[0], 'ready')

    def test_primary_cutover_requires_every_ready_recording_and_disables_disk_fallback(self):
        with self.assertRaises(ValueError):
            drive_audio.enable(self.con)
        self.assertFalse(drive_audio.primary(self.con))
        facts = dict(name='fixture.m4a', file_id='synthetic', size=len(self.data),
                     sha256=hashlib.sha256(self.data).hexdigest(), duration=100)
        with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM(loader=lambda *args: self.data)):
            drive_audio.register(self.con, 'sc:fixture', facts)
            drive_audio.enable(self.con)
            self.assertTrue(drive_audio.primary(self.con))
            # A missing cloud mapping cannot silently turn back into local playback.
            self.con.execute('delete from drive_audio')
            self.con.commit()
            with patch.object(local_audio, 'audio_path', side_effect=AssertionError('disk fallback')):
                self.assertEqual(self.response()['status'], 404)
            self.assertEqual(local_audio.ready_tracks(self.con, [dict(videoId='sc:fixture')]), [])
            self.assertEqual(local_audio.status(self.con)['prepared'], 0)

    def test_durable_cloud_drafts_limit_acquisition_even_when_ram_is_cold(self):
        facts = dict(name='fixture.m4a', file_id='synthetic', size=len(self.data),
                     sha256=hashlib.sha256(self.data).hexdigest(), duration=100)
        with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM(loader=lambda *args: self.data)):
            drive_audio.register(self.con, 'sc:fixture', facts)
            drive_audio.enable(self.con)
        with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM()), \
             patch.object(drive_audio, 'prefetch'), patch.object(local_audio, '_pending', set()), \
             patch.object(local_audio, '_jobs') as jobs:
            local_audio.prepare(self.con, [dict(videoId='new', title='New', artists='Fixture')], reserve_target=1)
            jobs.put.assert_not_called()

    def test_new_cloud_download_is_archived_before_ready_and_staging_is_removed(self):
        self.cloud_download_worker(fail=False)

    def test_failed_cloud_archive_does_not_leave_playable_disk_cache(self):
        self.cloud_download_worker(fail=True)

    def cloud_download_worker(self, fail):
        facts = dict(name='fixture.m4a', file_id='synthetic', size=len(self.data),
                     sha256=hashlib.sha256(self.data).hexdigest(), duration=100)
        ram = drive_audio.AudioRAM(loader=lambda *args: self.data)
        with patch.object(drive_audio, 'RAM', ram):
            drive_audio.register(self.con, 'sc:fixture', facts)
            drive_audio.enable(self.con)
        vid = 'new-cloud'
        track = dict(videoId=vid, title='New track', artists='Fixture')
        self.con.execute("insert into local_audio(videoId,state,title,artists) values(?,'downloading',?,?)",
                         (vid, track['title'], track['artists']))
        self.con.commit()
        staging = self.home / 'cache/audio/new/audio.m4a'
        staging.parent.mkdir(parents=True)
        staging.write_bytes(self.data)
        jobs = SimpleNamespace(get=Mock(side_effect=[track, StopIteration]), task_done=Mock())
        trace = []
        def analyze(*args):
            trace.append('analyze')
            return None, [], None
        def archive(con, current, path, duration):
            self.assertEqual(trace, ['analyze'])
            self.assertTrue(path.exists())
            self.assertEqual(con.execute('select state from local_audio where videoId=?', (current,)).fetchone()[0], 'downloading')
            if fail:
                raise drive_audio.DriveError('connection_failed')
            drive_audio.register(con, current, dict(facts, file_id='new-synthetic'))
        with patch.object(local_audio, '_jobs', jobs), patch.object(local_audio, '_pending', {vid}), \
             patch.object(local_audio, '_progress', {}), patch.object(local_audio, 'audio_sources', return_value=['url']), \
             patch.object(local_audio, '_download_first', return_value=(staging, dict(duration=100, sha256=facts['sha256']), 'url')), \
             patch.object(local_audio.intro, 'analyze_full', side_effect=analyze), \
             patch.object(local_audio.intro, 'cache'), patch.object(drive_audio, 'archive', side_effect=archive), \
             patch.object(drive_audio, 'RAM', ram), patch.object(music, 'log'):
            with self.assertRaises(StopIteration):
                local_audio._work()
        state, path = self.con.execute('select state,path from local_audio where videoId=?', (vid,)).fetchone()
        self.assertEqual(state, 'error' if fail else 'ready')
        self.assertIsNone(path)
        self.assertFalse(staging.exists())
        self.assertTrue(self.path.exists())  # old rollback original was not touched

    def test_native_tiktok_sound_uses_its_audio_provider_without_catalog_substitution(self):
        track=dict(videoId='tt:123456789',title='Native Sound',artists='Actual Artist')
        facts=dict(source_url='https://www.tiktok.com/music/Native-Sound-123456789',excerpt=True,audio_platform='tiktok')
        with patch('sources.tiktok.download_audio',return_value=(self.path,facts)) as native, \
             patch.object(local_audio,'download',side_effect=AssertionError('generic provider substituted')), \
             patch.object(local_audio,'_soundcloud_sources',side_effect=AssertionError('catalog substituted')):
            path,record,url=local_audio._download_first(track,local_audio.audio_sources(self.con,track),None)
        native.assert_called_once()
        self.assertEqual(path,self.path)
        self.assertEqual(url,facts['source_url'])
        self.assertTrue(record['excerpt'])
        self.assertEqual(local_audio._audio_platform(url),'tiktok')

    def test_no_partial_download_in_play_queue(self):
        track = {'videoId': 'sc:fixture'}
        self.con.execute("update local_audio set state='downloading'"); self.con.commit()
        self.assertEqual(local_audio.ready_tracks(self.con, [track]), [])
        self.con.execute("update local_audio set state='ready'"); self.con.commit()
        self.assertEqual(local_audio.ready_tracks(self.con, [track])[0]['audio_url'], '/api/audio?v=sc%3Afixture')

    def test_completed_listen_moves_file_and_same_media_url_still_works(self):
        local_audio.finish(self.con, self.event())
        self.assertFalse(self.path.exists())
        files = list((self.home / 'library').glob('*/audio.m4a'))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), self.data)
        result = self.response('bytes=10-19')
        self.assertEqual(result['status'], 206)
        self.assertEqual(result['body'], self.data[10:20])
        self.assertEqual(result['headers']['Content-Range'], f'bytes 10-19/{len(self.data)}')

    def test_retention_recovers_after_file_move_before_database_update(self):
        original = local_audio.os.replace
        def interrupted(source, target):
            original(source, target)
            raise OSError('Fixture interruption after rename')
        with patch.object(local_audio.os, 'replace', side_effect=interrupted):
            try:
                local_audio.finish(self.con, self.event())
            except OSError:
                pass
        reopened = music.db()
        try:
            local_audio.table(reopened)
            path, retained = reopened.execute("select path,retained from local_audio where videoId='sc:fixture'").fetchone()
            self.assertEqual(retained, 1, 'A new connection must recover the committed retention intent')
            self.assertEqual(Path(path).read_bytes(), self.data)
            self.assertEqual(reopened.execute('select count(*) from audio_retention').fetchone(), (0,))
            local_audio.finish(reopened, self.event())
            self.assertEqual(Path(path).read_bytes(), self.data, 'A duplicate completion must preserve the saved file')
        finally:
            reopened.close()

    def test_retention_retries_metadata_move_without_losing_audio(self):
        facts = self.path.with_name('source.json')
        facts.write_text(json.dumps({'duration':100,'excerpt':True,'platform':'tiktok'}), encoding='utf-8')
        original = local_audio.os.replace
        def interrupted(source, target):
            if Path(source).name == 'source.json':
                raise PermissionError('Fixture metadata move failure')
            return original(source, target)
        with patch.object(local_audio.os, 'replace', side_effect=interrupted):
            try:
                local_audio.finish(self.con, self.event())
            except OSError:
                pass
        reopened = music.db()
        try:
            local_audio.table(reopened)
            path, retained = reopened.execute("select path,retained from local_audio where videoId='sc:fixture'").fetchone()
            self.assertEqual(retained, 1)
            self.assertEqual(Path(path).read_bytes(), self.data)
            self.assertEqual(json.loads(Path(path).with_name('source.json').read_text(encoding='utf-8')),
                             {'duration':100,'excerpt':True,'platform':'tiktok'})
            self.assertEqual(reopened.execute('select count(*) from audio_retention').fetchone(), (0,))
        finally:
            reopened.close()

    def test_retention_never_overwrites_an_existing_library_file(self):
        folder = self.home / 'library' / ('Fixture Artist — Momentum [' + local_audio._key('sc:fixture')[:12] + ']')
        folder.mkdir(parents=True)
        target = folder / self.path.name
        other = b'other recording' * 300
        target.write_bytes(other)
        local_audio.finish(self.con, self.event())
        self.assertEqual(target.read_bytes(), other)
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertEqual(self.con.execute("select retained from local_audio where videoId='sc:fixture'").fetchone(), (0,))
        local_audio.finish(self.con, self.event(kind='early', played=[[0, 1]]))
        self.assertEqual(self.path.read_bytes(), self.data, 'A pending full retention is protected from a later partial event')
        with patch.object(local_audio, '_pending', set()), patch.object(local_audio, '_runners', []), \
             patch.object(local_audio, '_jobs') as jobs:
            local_audio.prepare(self.con, [dict(videoId='sc:new',title='New',artists='Fixture')],
                                reserve_target=1, prune=True)
            jobs.put.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.data, 'Draft cache cleanup must preserve the pending full listen')

    def test_stuck_retention_is_retried_from_reads_at_most_once_per_period(self):
        folder = self.home / 'library' / ('Fixture Artist — Momentum [' + local_audio._key('sc:fixture')[:12] + ']')
        folder.mkdir(parents=True)
        target = folder / self.path.name
        target.write_bytes(b'other recording' * 300)   # another recording holds the library name
        logged = []
        def attempts():
            return [line for line in logged if line[0].startswith(('audio: retention', 'audio: retained'))]
        def reads(rounds):
            for _ in range(rounds):   # what the reserve upkeep does every 2 s
                local_audio.ready_tracks(self.con, [{'videoId': 'sc:fixture'}])
                local_audio.status(self.con)
        def period_passes():
            for key in retried:
                retried[key] -= local_audio.RETENTION_RETRY_S
        pending = ('audio: retention pending', 'sc:fixture', 'FileExistsError')
        with patch.object(local_audio, '_retention_retried', {}) as retried, \
             patch.object(music, 'log', side_effect=lambda *line: logged.append(line)):
            local_audio.finish(self.con, self.event())
            self.assertEqual(attempts(), [pending], 'The listen that ends tries the move at once')
            local_audio.status(self.con)   # the first read of a fresh worker tries once
            self.assertEqual(attempts(), [pending] * 2)
            changes = self.con.total_changes
            reads(10)
            self.assertEqual(attempts(), [pending] * 2, 'Repeated reads must not retry or log a stuck retention')
            self.assertEqual(self.con.total_changes, changes, 'Repeated reads must not write a stuck retention')
            period_passes()
            reads(10)
            self.assertEqual(attempts(), [pending] * 3, 'After the period one read retries once')
            target.unlink()   # the conflict is cleared
            period_passes()
            reads(1)
        self.assertEqual(attempts()[-1], ('audio: retained full listen', 'sc:fixture'))
        saved = self.con.execute("select retained,error from local_audio where videoId='sc:fixture'").fetchone()
        self.assertEqual(saved, (1, None))
        self.assertEqual(self.con.execute('select count(*) from audio_retention').fetchone(), (0,))
        self.assertEqual(target.read_bytes(), self.data)
        self.assertEqual(retried, {}, 'A completed retention leaves no retry mark behind')

    def test_retention_preserves_conflicting_recording_metadata(self):
        folder = self.home / 'library' / ('Fixture Artist — Momentum [' + local_audio._key('sc:fixture')[:12] + ']')
        folder.mkdir(parents=True)
        facts = self.path.with_name('source.json')
        facts.write_text('{"recording":"current"}', encoding='utf-8')
        saved_facts = folder / 'source.json'
        saved_facts.write_text('{"recording":"different"}', encoding='utf-8')
        local_audio.finish(self.con, self.event())
        self.assertTrue(self.path.is_file(), 'Metadata conflict must leave the current recording in its cache')
        self.assertEqual(saved_facts.read_text(encoding='utf-8'), '{"recording":"different"}')
        self.assertEqual(facts.read_text(encoding='utf-8'), '{"recording":"current"}')
        self.assertEqual(self.con.execute("select retained from local_audio where videoId='sc:fixture'").fetchone(), (0,))

    def test_80_percent_or_seek_gap_does_not_count_as_whole_listen(self):
        for kw in ({'played': [[0, 80]]}, {'played': [[0, 20], [60, 100]]},
                   {'halfskip': True}, {'kind': 'early'}):
            with self.subTest(event=kw):
                self.path.write_bytes(self.data)
                self.con.execute("update local_audio set state='ready'"); self.con.commit()
                local_audio.finish(self.con, self.event(**kw))
                self.assertFalse(self.path.exists())
                self.assertFalse((self.home / 'library').exists())

    def test_early_pagehide_keeps_pending_occurrence_file_with_or_without_queue_id(self):
        track = self.queued_fixture()
        for occurrence in ({}, {'queue_id': track['queue_id']}):
            with self.subTest(occurrence=occurrence):
                local_audio.finish(self.con, self.event(kind='early', played=[[0, 2]], **occurrence))
                self.assertTrue(self.path.exists())
                self.assertEqual(self.path.read_bytes(), self.data)
                self.assertEqual(self.con.execute("select state,retained from local_audio where videoId='sc:fixture'").fetchone(), ('ready', 0))
                self.assertEqual(play_queue.snapshot(self.con), [track])

    def test_actual_start_consumption_allows_normal_early_discard(self):
        track = self.queued_fixture()
        self.assertTrue(play_queue.consume(self.con, dict(track, kind='start')))
        self.con.commit()
        local_audio.finish(self.con, self.event(kind='early', queue_id=track['queue_id'], played=[[0, 2]]))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.con.execute("select state from local_audio where videoId='sc:fixture'").fetchone()[0], 'discarded')

    def test_complete_end_cannot_move_pending_file_then_retains_after_start(self):
        track = self.queued_fixture()
        end = self.event(queue_id=track['queue_id'])
        local_audio.finish(self.con, end)
        self.assertTrue(self.path.exists())
        self.assertFalse((self.home / 'library').exists())
        self.assertTrue(play_queue.consume(self.con, dict(track, kind='start')))
        self.con.commit()
        local_audio.finish(self.con, end)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.con.execute("select state,retained from local_audio where videoId='sc:fixture'").fetchone(), ('ready', 1))

    def test_consumed_playback_failure_allows_normal_discard(self):
        track = self.queued_fixture()
        event = self.event(kind='unplayable:file', queue_id=track['queue_id'])
        self.assertTrue(play_queue.consume(self.con, event))
        self.con.commit()
        local_audio.finish(self.con, event)
        self.assertFalse(self.path.exists())
        self.assertEqual(play_queue.snapshot(self.con), [])

    def test_range_requests_support_seek_and_reject_outside_bytes(self):
        result = self.response('bytes=-12')
        self.assertEqual(result['body'], self.data[-12:])
        self.assertEqual(self.response('bytes=999999-')['status'], 416)
        self.assertEqual(self.response('bytes=0-1,4-5')['status'], 416)

    def test_storage_path_cannot_escape_owned_audio_folders(self):
        # Issue 249: a ready row outside music storage is skipped, not raised, so /api/audio answers 404.
        secret = self.home / 'auth/token.json'
        secret.parent.mkdir(parents=True); secret.write_bytes(b'{"token": "synthetic"}')
        self.con.execute('update local_audio set path=?', (str(secret),)); self.con.commit()
        self.assertIsNone(local_audio.audio_path(self.con, 'sc:fixture'))
        result = self.response()
        self.assertEqual(result['status'], 404)
        self.assertNotIn(b'synthetic', result['body'])

    def test_sound_index_skips_a_ready_row_outside_music_storage(self):
        # Issue 249: one row copied from another folder must not stop indexing of the rows that are here.
        import intro
        self.con.execute("insert into local_audio(videoId,state,path,title,artists) "
                         "values('sc:moved','ready',?,'Moved','Fixture Artist')", (str(self.home / 'auth/moved.m4a'),))
        self.con.commit()
        with patch.object(intro, 'seed', return_value=1) as seed, patch.object(intro.ffmpeg_tool, 'ffmpeg', return_value='ffmpeg'):
            result = intro.index_ready()
        self.assertEqual(result, {'indexed': 1, 'files': 1})
        self.assertEqual(seed.call_args.args[1], [('sc:fixture', self.path.resolve())])

    def test_ready_row_stored_outside_the_player_folder_is_not_ready_and_left_alone(self):
        # Issue 152: a database copied from another install keeps that install's absolute paths.
        other = tempfile.TemporaryDirectory(prefix='other-install-', dir=ROOT / 'cache')
        self.addCleanup(other.cleanup)
        outside = Path(other.name, 'cache/audio/moved/audio.m4a')
        outside.parent.mkdir(parents=True)
        outside.write_bytes(self.data)
        self.con.execute("insert into local_audio(videoId,state,path,title,artists) "
                         "values('sc:moved','ready',?,'Moved','Fixture Artist')", (str(outside),))
        self.con.commit()
        row = "select state,path,retained,error from local_audio where videoId='sc:moved'"
        stored = self.con.execute(row).fetchone()
        moved = dict(videoId='sc:moved', title='Moved', artists='Fixture Artist')

        self.assertEqual(local_audio.availability(self.con)['complete'], [('sc:fixture', 0)])
        self.assertEqual(local_audio.status(self.con)['available'], 1)
        self.assertEqual(local_audio.ready_tracks(self.con, [moved]), [])
        self.assertEqual(player.next_tracks(0), [])
        for event in (self.event(videoId='sc:moved'), self.event(videoId='sc:moved', kind='early', played=[[0, 2]])):
            with self.subTest(kind=event['kind']):
                local_audio.finish(self.con, event)
                self.assertEqual(self.con.execute(row).fetchone(), stored)
        self.assertFalse((self.home / 'library').exists())
        self.assertIsNone(self.con.execute('select 1 from audio_retention').fetchone())
        with patch.object(local_audio, '_pending', set()), patch.object(local_audio, '_jobs', queue.Queue()) as jobs, \
             patch.object(local_audio, '_progress', {}), patch.object(local_audio, '_runners', []), \
             patch.object(local_audio.threading, 'Thread'):
            local_audio.prepare(self.con, [dict(videoId='sc:new', title='New', artists='Fixture')],
                                reserve_target=1, preserve_ids=['sc:moved'], prune=True)
            self.assertEqual([jobs.get()['videoId'] for _ in range(jobs.qsize())], ['sc:new'])
            self.assertFalse(self.path.exists())  # the draft inside this folder is still reclaimed
            self.assertEqual(self.con.execute(row).fetchone(), stored)
            # Not ready here, so a wanted track is fetched again into this folder, like a missing file.
            local_audio.prepare(self.con, [moved], reserve_target=5)
            self.assertEqual([jobs.get()['videoId'] for _ in range(jobs.qsize())], ['sc:moved'])
        self.assertEqual(outside.read_bytes(), self.data)

    def test_different_mix_is_not_a_source_match(self):
        self.assertNotEqual(local_audio._normal('Momentum (Instrumental)'), local_audio._normal('Momentum (Vocal Mix)'))

    def test_twin_without_artist_is_not_an_exact_source(self):
        columns = {row[1] for row in self.con.execute('pragma table_info(tracks)')}
        for column in ('url', 'yt_twin'):
            if column not in columns:
                self.con.execute('alter table tracks add column '+column+' text')
        self.con.execute("insert into tracks(videoId,title,yt_twin) values('sp:missing','Momentum','ytfixture01')")
        self.con.execute("insert into tracks(videoId,title) values('ytfixture01','Momentum')")
        self.con.commit()
        self.assertIsNone(local_audio.source(self.con, dict(videoId='sp:missing', title='Momentum', artists='Fixture')))

    def catalog(self, vid='sc:fixture', twin=None):
        self.con.execute("insert into tracks(videoId,title,artists,url,yt_twin) values(?,'Momentum','Fixture Artist',?,?)",
                         (vid, 'https://soundcloud.com/fixture/momentum' if vid.startswith('sc:') else None, twin))
        self.con.commit()
        return dict(videoId=vid, title='Momentum', artists='Fixture Artist',
                    platform='soundcloud' if vid.startswith('sc:') else 'spotify', duration_s=100)

    def youtube_candidate(self, **kw):
        return dict(dict(videoId='AbCdEf123_-', title='Momentum',
                         artists=[{'name': 'Fixture Artist'}], videoType='MUSIC_VIDEO_TYPE_ATV', duration='1:40'), **kw)

    def test_audio_prefers_exact_youtube_before_original_soundcloud(self):
        track = self.catalog()
        with patch('ytsearch.resolve', return_value=self.youtube_candidate()) as resolve:
            urls = local_audio.audio_sources(self.con, track)
        resolve.assert_called_once_with('Fixture Artist', 'Momentum')
        self.assertEqual(urls, ['https://music.youtube.com/watch?v=AbCdEf123_-',
                                'https://soundcloud.com/fixture/momentum'])
        self.assertEqual(track['videoId'], 'sc:fixture')
        self.assertEqual(self.con.execute("select yt_twin from tracks where videoId='sc:fixture'").fetchone()[0], 'AbCdEf123_-')
        self.assertEqual(self.con.execute("select title,artists,vtype from tracks where videoId='AbCdEf123_-'").fetchone(),
                         ('Momentum', 'Fixture Artist', 'MUSIC_VIDEO_TYPE_ATV'))

    def test_audio_rejects_remix_wrong_artist_and_unofficial_youtube_match(self):
        track = self.catalog()
        for wrong in (self.youtube_candidate(title='Momentum (Remix)'),
                      self.youtube_candidate(artists=[{'name': 'Different Artist'}]),
                      self.youtube_candidate(videoType='MUSIC_VIDEO_TYPE_UGC')):
            with self.subTest(candidate=wrong), patch('ytsearch.resolve', return_value=wrong):
                self.assertEqual(local_audio.audio_sources(self.con, track), ['https://soundcloud.com/fixture/momentum'])
                self.assertIsNone(self.con.execute("select yt_twin from tracks where videoId='sc:fixture'").fetchone()[0])
                self.assertIsNone(self.con.execute("select videoId from tracks where videoId='AbCdEf123_-'").fetchone())

    def test_incomplete_legacy_twin_cannot_borrow_catalog_artist(self):
        track = self.catalog(vid='sp:fixture', twin='AbCdEf123_-')
        self.con.execute("insert into tracks(videoId,title) values('AbCdEf123_-','Momentum')")
        self.con.commit()
        watched = self.youtube_candidate(artists=[{'name': 'Different Artist'}])
        with patch.object(music, 'anon') as anon, patch('ytsearch.resolve', return_value=None), \
             patch('sc.search', return_value=[]):
            anon.return_value.get_watch_playlist.return_value = {'tracks': [watched]}
            self.assertEqual(local_audio.audio_sources(self.con, track), [])
        anon.return_value.get_watch_playlist.assert_called_once_with(videoId='AbCdEf123_-', limit=1)

    def test_checked_legacy_twin_stores_actual_credits_and_avoids_repeat_lookup(self):
        track = self.catalog(vid='sp:fixture', twin='AbCdEf123_-')
        self.con.execute("insert into tracks(videoId,title) values('AbCdEf123_-','Momentum')")
        self.con.commit()
        track['artists'] = 'Fixture Artist, Actual YT Collaborator'
        self.con.execute("update tracks set artists=? where videoId='sp:fixture'", (track['artists'],))
        self.con.commit()
        watched = self.youtube_candidate(artists=[{'name': 'Fixture Artist'}, {'name': 'Actual YT Collaborator'}])
        with patch.object(music, 'anon') as anon, patch('ytsearch.resolve') as resolve:
            anon.return_value.get_watch_playlist.return_value = {'tracks': [watched]}
            for _ in range(2):
                self.assertEqual(local_audio.audio_sources(self.con, track), ['https://music.youtube.com/watch?v=AbCdEf123_-'])
        anon.return_value.get_watch_playlist.assert_called_once_with(videoId='AbCdEf123_-', limit=1)
        resolve.assert_not_called()
        self.assertEqual(self.con.execute("select title,artists,vtype from tracks where videoId='AbCdEf123_-'").fetchone(),
                         ('Momentum', 'Fixture Artist, Actual YT Collaborator', 'MUSIC_VIDEO_TYPE_ATV'))
        self.assertEqual(self.con.execute("select artists,yt_twin from tracks where videoId='sp:fixture'").fetchone(),
                         ('Fixture Artist, Actual YT Collaborator', 'AbCdEf123_-'))

    def test_verified_known_twin_needs_no_search_and_raw_youtube_needs_no_lookup(self):
        track = self.catalog(vid='sp:fixture', twin='AbCdEf123_-')
        self.con.execute("insert into tracks(videoId,title,artists,vtype) values('AbCdEf123_-','Momentum','Fixture Artist','MUSIC_VIDEO_TYPE_ATV')")
        self.con.commit()
        import catalog
        catalog.ensure(self.con)
        catalog.capture_track(self.con, 'youtube', self.youtube_candidate(), 'fixture')
        self.con.commit()
        with patch('ytsearch.resolve') as resolve, patch.object(music, 'anon') as anon:
            expected = ['https://music.youtube.com/watch?v=AbCdEf123_-']
            self.assertEqual(local_audio.audio_sources(self.con, track), expected)
            self.assertEqual(local_audio.audio_sources(self.con, dict(track, videoId='AbCdEf123_-')), expected)
        resolve.assert_not_called()
        anon.assert_not_called()

    def test_spotify_can_use_exact_soundcloud_only_when_youtube_match_is_missing(self):
        track = self.catalog(vid='sp:fixture')
        matches = [{'id': 1, 'title': 'Momentum (Remix)', 'user': {'username': 'Fixture Artist'},
                    'permalink_url': 'https://soundcloud.com/fixture/remix'},
                   {'id': 2, 'title': 'Momentum', 'publisher_metadata': {'artist': 'Fixture Artist'},
                    'permalink_url': 'https://soundcloud.com/fixture/exact', 'full_duration': 100000}]
        with patch('ytsearch.resolve', return_value=None), patch('sc.search', return_value=matches) as search:
            self.assertEqual(local_audio.audio_sources(self.con, track), ['https://soundcloud.com/fixture/exact'])
        search.assert_called_once_with('Fixture Artist Momentum', n=5)

    def test_ready_audio_platform_is_independent_of_catalog_platform(self):
        url = 'https://music.youtube.com/watch?v=AbCdEf123_-'
        self.con.execute("update local_audio set source_url=? where videoId='sc:fixture'", (url,))
        self.con.commit()
        track = dict(videoId='sc:fixture', platform='soundcloud')
        ready = local_audio.ready_tracks(self.con, [track])[0]
        self.assertEqual((ready['videoId'], ready['platform'], ready['audio_platform'], ready['source_url']),
                         ('sc:fixture', 'soundcloud', 'youtube', url))
        self.assertNotIn('audio_platform', track)

    def test_worker_primary_failure_uses_separate_fallback_file_and_preserves_catalog_id(self):
        track = self.catalog()
        urls = ['https://music.youtube.com/watch?v=AbCdEf123_-', 'https://soundcloud.com/fixture/momentum']
        folders = []
        def download(url, folder, progress):
            folders.append(folder)
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / 'audio.m4a'
            path.write_bytes(self.data)
            if url == urls[0]:
                raise ValueError('primary source integrity failure')
            return path, {'id': 'actual-soundcloud-file', 'source_title': 'Momentum', 'duration': 100}
        jobs = SimpleNamespace(get=Mock(side_effect=[track, StopIteration]), task_done=Mock())
        with patch.object(local_audio, '_jobs', jobs), patch.object(local_audio, '_pending', {track['videoId']}), \
             patch.object(local_audio, '_progress', {}), patch.object(local_audio, 'audio_sources', return_value=urls), \
             patch.object(local_audio, 'download', side_effect=download), patch.object(music, 'log'):
            with self.assertRaises(StopIteration):
                local_audio._work()
        self.assertEqual(len(set(folders)), 2)
        state, path, url = self.con.execute("select state,path,source_url from local_audio where videoId='sc:fixture'").fetchone()
        self.assertEqual((state, url), ('ready', urls[1]))
        self.assertEqual(Path(path).parent, folders[1])
        facts = json.loads((Path(path).parent / 'source.json').read_text(encoding='utf-8'))
        self.assertEqual((facts['id'], facts['videoId'], facts['source_url'], facts['audio_platform']),
                         ('actual-soundcloud-file', 'sc:fixture', urls[1], 'soundcloud'))
        jobs.task_done.assert_called_once()

    def test_youtube_and_spotify_primary_failure_lazily_find_exact_soundcloud(self):
        yt = 'https://music.youtube.com/watch?v=AbCdEf123_-'
        sc_url = 'https://soundcloud.com/fixture/exact'
        matches = [{'id': 1, 'title': 'Momentum (Remix)', 'user': {'username': 'Fixture Artist'},
                    'permalink_url': 'https://soundcloud.com/fixture/remix'},
                   {'id': 2, 'title': 'Momentum', 'user': {'username': 'Fixture Artist'}, 'permalink_url': sc_url, 'full_duration': 100000}]
        for vid in ('AbCdEf123_-', 'sp:fixture'):
            track = dict(videoId=vid, title='Momentum', artists='Fixture Artist', duration_s=100)
            def download(url, folder, progress):
                if url == yt:
                    raise ValueError('preferred source unavailable')
                return folder / 'audio.m4a', {'id': '2'}
            with self.subTest(vid=vid), patch('sc.search', return_value=matches) as search, \
                 patch.object(local_audio, 'download', side_effect=download) as request:
                path, facts, chosen = local_audio._download_first(track, [yt], None)
            self.assertEqual(chosen, sc_url)
            self.assertEqual(facts['id'], '2')
            self.assertEqual([call.args[0] for call in request.call_args_list], [yt, sc_url])
            search.assert_called_once_with('Fixture Artist Momentum', n=5)

    def test_download_rejects_wrong_youtube_recording_id_even_at_same_duration(self):
        from types import SimpleNamespace
        folder = Path(self.tmp.name) / 'wrong-recording'
        folder.mkdir()
        (folder / 'audio.m4a').write_bytes(b'a' * 2048)
        with patch('yt_dlp.YoutubeDL') as downloader, patch.object(local_audio.subprocess, 'run', return_value=SimpleNamespace(stdout=b'{"format":{"duration":"100"}}')):
            downloader.return_value.__enter__.return_value.extract_info.return_value = {'duration': 100, 'id': 'WrongId1234'}
            with self.assertRaisesRegex(ValueError, 'recording ID differs'):
                local_audio.download('https://music.youtube.com/watch?v=AbCdEf123_-', folder)

    def test_archive_byte_budget_reaches_downloader_before_transfer(self):
        with patch('yt_dlp.YoutubeDL') as downloader:
            downloader.return_value.__enter__.return_value.extract_info.side_effect = RuntimeError('transfer not started')
            with self.assertRaisesRegex(RuntimeError, 'transfer not started'):
                local_audio.download('https://music.youtube.com/watch?v=AbCdEf123_-',
                                     self.path.parent, max_bytes=32*1024*1024)
        self.assertEqual(downloader.call_args.args[0]['max_filesize'], 32*1024*1024)

    def test_completed_file_over_archive_budget_is_never_admitted(self):
        with patch('yt_dlp.YoutubeDL'), patch.object(local_audio.subprocess, 'run') as probe:
            with self.assertRaisesRegex(ValueError, 'byte budget'):
                local_audio.download('https://music.youtube.com/watch?v=AbCdEf123_-',
                                     self.path.parent, max_bytes=1024)
        probe.assert_not_called()

    def test_transfer_without_a_known_length_stops_at_byte_budget(self):
        def transfer(url, **kwargs):
            hooks = downloader.call_args.args[0]['progress_hooks']
            for hook in hooks:
                hook({'status': 'downloading', 'downloaded_bytes': 1025})
            self.fail('Oversized transfer was not stopped')
        with patch('yt_dlp.YoutubeDL') as downloader:
            downloader.return_value.__enter__.return_value.extract_info.side_effect = transfer
            with self.assertRaisesRegex(ValueError, 'byte budget'):
                local_audio.download('https://music.youtube.com/watch?v=AbCdEf123_-',
                                     self.path.parent, max_bytes=1024)

    def test_preferred_audio_success_does_not_search_fallback_platform(self):
        yt = 'https://music.youtube.com/watch?v=AbCdEf123_-'
        track = dict(videoId='sp:fixture', title='Momentum', artists='Fixture Artist')
        with patch('sc.search') as search, patch.object(local_audio, 'download', return_value=(self.path, {'id': 'AbCdEf123_-'})):
            self.assertEqual(local_audio._download_first(track, [yt], None)[2], yt)
        search.assert_not_called()

    def test_old_served_cache_does_not_block_preparing_a_new_track(self):
        player._tables(self.con)
        for i in range(6):
            self.con.execute("insert into local_audio(videoId,state,path) values(?,'ready',?)", (f'sc:old{i}', str(self.path)))
            self.con.execute("insert into served values(?,datetime('now'))", (f'sc:old{i}',))
        self.con.commit()
        with patch.object(local_audio, '_pending', set()), patch.object(local_audio, '_jobs', queue.Queue()), \
             patch.object(local_audio, '_runners', []), patch.object(local_audio.threading, 'Thread'):
            local_audio.prepare(self.con, [{'videoId': 'sc:new', 'title': 'New', 'artists': 'Fixture'}])
        self.assertEqual(self.con.execute("select state from local_audio where videoId='sc:new'").fetchone(), ('downloading',))

    def test_truncated_download_is_not_accepted_as_a_complete_track(self):
        with patch('yt_dlp.YoutubeDL') as downloader, patch.object(local_audio.subprocess, 'run', return_value=SimpleNamespace(stdout=b'{"format":{"duration":"50"}}')):
            downloader.return_value.__enter__.return_value.extract_info.return_value = {'duration': 100}
            with self.assertRaisesRegex(ValueError, 'duration differs'):
                local_audio.download('https://soundcloud.com/fixture/track', self.path.parent)

    def test_prefetch_interleaves_platforms_and_obeys_file_reserve(self):
        tracks = [dict(videoId=f'{prefix}{i}', title='New', artists='Fixture')
                  for prefix in ('sc:', 'sp:', 'youtube', 'tt:') for i in range(12)]
        jobs = queue.Queue()
        with patch.object(local_audio, '_pending', set()), patch.object(local_audio, '_jobs', jobs), \
             patch.object(local_audio, '_progress', {}), patch.object(local_audio, '_runners', []), \
             patch.object(local_audio.threading, 'Thread'), patch.object(local_audio, 'READY_RESERVE', 5):
            local_audio.prepare(self.con, tracks)
        self.assertEqual(jobs.qsize(), 4)  # one complete file already occupies the reserve
        self.assertEqual([jobs.get()['videoId'] for _ in range(4)], ['youtube0', 'sp:0', 'tt:0', 'sc:0'])

    def test_changed_ranking_does_not_overfill_existing_reserve(self):
        with patch.object(local_audio, '_pending', set()), patch.object(local_audio, '_jobs', queue.Queue()) as jobs, \
             patch.object(local_audio, '_runners', []), patch.object(local_audio.threading, 'Thread'), \
             patch.object(local_audio, 'READY_RESERVE', 1):
            local_audio.prepare(self.con, [dict(videoId='sc:new', title='New', artists='Fixture')])
        self.assertTrue(jobs.empty())

    def test_stale_uncommitted_draft_is_evicted_to_unblock_ranked_download(self):
        provenance = self.path.parent / 'source.json'
        provenance.write_text('{"source":"fixture"}', encoding='utf-8')
        with patch.object(local_audio, '_pending', set()), patch.object(local_audio, '_jobs', queue.Queue()) as jobs, \
             patch.object(local_audio, '_progress', {}), patch.object(local_audio, '_runners', []), \
             patch.object(local_audio.threading, 'Thread'):
            local_audio.prepare(self.con, [dict(videoId='sc:new', title='New', artists='Fixture')],
                                reserve_target=1, prune=True)
        self.assertEqual(jobs.qsize(), 1)
        self.assertEqual(self.con.execute("select state from local_audio where videoId='sc:fixture'").fetchone()[0], 'evicted')
        self.assertFalse(self.path.exists())
        self.assertTrue(provenance.exists())
        # Evicted is a retryable draft, not a user dislike/discard.
        with patch.object(local_audio, '_pending', set()), patch.object(local_audio, '_jobs', queue.Queue()) as jobs, \
             patch.object(local_audio, '_progress', {}), patch.object(local_audio, '_runners', []), \
             patch.object(local_audio.threading, 'Thread'):
            local_audio.prepare(self.con, [dict(videoId='sc:fixture', title='Old', artists='Fixture')], reserve_target=1)
        self.assertEqual(jobs.qsize(), 1)

    def test_prune_preserves_fifo_current_library_explicit_and_pending_files(self):
        player._tables(self.con)
        paths = {}
        for i, name in enumerate(('fifo', 'current', 'library', 'explicit', 'pending')):
            path = self.home / 'cache/audio' / name / 'audio.m4a'
            path.parent.mkdir(parents=True)
            path.write_bytes(self.data)
            paths[name] = path
            self.con.execute("insert into local_audio(videoId,state,path,title,artists,retained) values(?,'ready',?,'Protected','Fixture',?)",
                             ('sc:' + name, str(path), int(name == 'library')))
        self.con.execute("insert into served values('sc:current',datetime('now'))")
        self.con.execute("insert into play_queue(videoId,payload) values('sc:fifo','{}')")
        self.con.commit()
        with patch.object(local_audio, '_pending', {'sc:pending'}), patch.object(local_audio, '_jobs', queue.Queue()) as jobs, \
             patch.object(local_audio, '_progress', {}), patch.object(local_audio, '_runners', []), \
             patch.object(local_audio.threading, 'Thread'):
            local_audio.prepare(self.con, [dict(videoId='sc:new', title='New', artists='Fixture')],
                                reserve_target=5, preserve_ids=['sc:explicit'], prune=True)
        self.assertFalse(self.path.exists())
        self.assertTrue(all(path.exists() for path in paths.values()))
        self.assertEqual(jobs.qsize(), 1)
        states = dict(self.con.execute("select videoId,state from local_audio where videoId<>'sc:fixture'"))
        self.assertTrue(all(states['sc:' + name] == 'ready' for name in paths))
        counted = self.con.execute("select count(*) from local_audio where state in ('ready','downloading') and retained=0 and videoId<>'sc:current'").fetchone()[0]
        self.assertLessEqual(counted, 5)

    def test_unlink_failure_keeps_draft_capacity_and_does_not_overfill(self):
        with patch.object(local_audio, '_pending', set()), patch.object(local_audio, '_jobs', queue.Queue()) as jobs, \
             patch.object(local_audio, '_runners', []), patch.object(local_audio.threading, 'Thread'), \
             patch.object(Path, 'unlink', side_effect=PermissionError):
            local_audio.prepare(self.con, [dict(videoId='sc:new', title='New', artists='Fixture')], reserve_target=1, prune=True)
        self.assertTrue(self.path.exists())
        self.assertTrue(jobs.empty())
        self.assertEqual(self.con.execute("select state from local_audio where videoId='sc:fixture'").fetchone()[0], 'ready')

    def test_jev_usage_endpoint_reports_drive_tracks_read_only(self):
        sha = hashlib.sha256(self.data).hexdigest()
        drive_audio.register_verified(self.con, 'vidA', dict(name='a.webm', file_id='fA', size=len(self.data), sha256=sha, duration=100.0))
        drive_audio.register_verified(self.con, 'vidB', dict(name='b.webm', file_id='fB', size=len(self.data), sha256=sha, duration=100.0))
        h = server.Handler.__new__(server.Handler)
        h.path = '/api/jev-usage'
        h.headers = {}
        h.wfile = io.BytesIO(); result = {}
        h.send_response = lambda n: result.update(status=n)
        h.send_header = lambda k, v: None
        h.end_headers = lambda: None
        import recommendation_archive
        with patch.object(recommendation_archive, '_stall_memo', None), music._lock:
            h.do_GET()
        self.assertEqual(result['status'], 200)
        payload = json.loads(h.wfile.getvalue().decode('utf-8'))
        self.assertEqual(payload['drive_tracks'], 2)
        self.assertEqual(payload['drive_archive']['tracks'], 2)
        self.assertEqual(payload['drive_archive']['window_seconds'], 60)
        self.assertGreater(payload['drive_archive']['tracks_per_second'], 0)
        self.assertGreaterEqual(payload['drive_archive']['mbps'], 0)
        self.assertIsNone(payload['drive_archive']['stalled'], 'recordings arrived just now')
        # An alarm that cannot be read (a broken settings file, a bug) never costs the rest of the answer.
        h.wfile = io.BytesIO(); result.clear()
        with patch.object(recommendation_archive, 'stall', side_effect=ValueError('broken settings')), music._lock:
            h.do_GET()
        self.assertEqual(result['status'], 200)
        payload = json.loads(h.wfile.getvalue().decode('utf-8'))
        self.assertEqual((payload['drive_tracks'], payload['drive_archive']['stalled']), (2, None))

    def test_jev_usage_endpoint_says_when_no_new_recording_arrived_for_days(self):
        # Issue #430: a three-week archive stall went unsaid; the window's Drive row reads drive_archive.stalled.
        import recommendation_archive
        sha = hashlib.sha256(self.data).hexdigest()
        drive_audio.register_verified(self.con, 'vidA', dict(name='a.webm', file_id='fA', size=len(self.data), sha256=sha, duration=100.0))
        recommendation_archive.ensure(self.con)
        self.con.execute('update drive_audio set verified_at=?', (time.time() - 3 * 86400 - 60,))
        self.con.execute("insert into recommendation_audio(videoId,updated) values('Waiting0001',0)")
        self.con.commit()
        h = server.Handler.__new__(server.Handler)
        h.path = '/api/jev-usage'
        h.headers = {}
        h.wfile = io.BytesIO(); result = {}
        h.send_response = lambda n: result.update(status=n)
        h.send_header = lambda k, v: None
        h.end_headers = lambda: None
        with patch.object(recommendation_archive, '_stall_memo', None), \
             patch.object(recommendation_archive, '_last_failure', (time.time(), 'RouteAcquisitionUnknown')), \
             music._lock:
            h.do_GET()
        self.assertEqual(result['status'], 200)
        stalled = json.loads(h.wfile.getvalue().decode('utf-8'))['drive_archive']['stalled']
        self.assertEqual((stalled['days'], stalled['error']), (3, 'RouteAcquisitionUnknown'))

    def test_fetch_stream_bytes_reads_range_chunks_in_ram_and_enforces_budget(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading
        payload = bytes(range(256)) * 20  # 5120 bytes
        ranges_seen = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                hdr = self.headers.get('Range', '')
                ranges_seen.append(hdr)
                if hdr.startswith('bytes='):
                    a, b = hdr[6:].split('-')
                    start = int(a)
                    end = min(int(b), len(payload) - 1)
                    body = payload[start:end + 1]
                    self.send_response(206)
                    self.send_header('Content-Range', f'bytes {start}-{end}/{len(payload)}')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
        server = HTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/audio.webm'
        with patch.object(local_audio, 'STREAM_CHUNK_BYTES', 2048):
            data = local_audio._fetch_stream_bytes(url, max_bytes=len(payload))
            self.assertEqual(data, payload)
            self.assertEqual(len(ranges_seen), 3)
            with self.assertRaises(ValueError):
                local_audio._fetch_stream_bytes(url, max_bytes=len(payload) - 1)

    def test_prune_never_deletes_metadata_misreferenced_as_audio(self):
        provenance = self.path.parent / 'source.json'
        provenance.write_text('{"source":"fixture"}', encoding='utf-8')
        self.con.execute("update local_audio set path=? where videoId='sc:fixture'", (str(provenance),))
        self.con.commit()
        with patch.object(local_audio, '_pending', set()), patch.object(local_audio, '_jobs', queue.Queue()) as jobs, \
             patch.object(local_audio, '_runners', []), patch.object(local_audio.threading, 'Thread'):
            local_audio.prepare(self.con, [dict(videoId='sc:new', title='New', artists='Fixture')], reserve_target=1, prune=True)
        self.assertEqual(provenance.read_text(encoding='utf-8'), '{"source":"fixture"}')
        self.assertTrue(self.path.exists())
        self.assertTrue(jobs.empty())

    def test_one_list_of_audio_extensions_decides_download_stream_and_prune(self):
        # Issue #200: a format added to ALLOWED_AUDIO_EXTS alone is accepted everywhere local_audio checks one.
        url = 'https://soundcloud.com/fixture/track'
        with patch.object(local_audio, 'ALLOWED_AUDIO_EXTS', local_audio.ALLOWED_AUDIO_EXTS + ('.aac',)):
            folder = self.home / 'download-aac'
            folder.mkdir()
            (folder / 'audio.aac').write_bytes(b'a' * 2048)
            with patch('yt_dlp.YoutubeDL') as downloader, \
                 patch.object(local_audio.subprocess, 'run', return_value=SimpleNamespace(stdout=b'{"format":{"duration":"100"}}')):
                downloader.return_value.__enter__.return_value.extract_info.return_value = {'duration': 100, 'id': 'fixture'}
                path, _ = local_audio.download(url, folder)
            self.assertEqual(path, folder / 'audio.aac')

            with patch('yt_dlp.YoutubeDL') as downloader, \
                 patch.object(local_audio, '_fetch_stream_bytes', return_value=self.data) as fetch:
                downloader.return_value.__enter__.return_value.extract_info.return_value = {
                    'duration': 100, 'id': 'fixture', 'ext': 'aac', 'protocol': 'https', 'url': 'https://media.example/a.aac'}
                data, ext, _ = local_audio.download_bytes(url, probe=False)
            self.assertEqual((data, ext), (self.data, '.aac'))
            fetch.assert_called_once()

            draft = self.path.with_suffix('.aac')
            self.path.rename(draft)
            self.con.execute("update local_audio set path=? where videoId='sc:fixture'", (str(draft),))
            self.con.commit()
            with patch.object(local_audio, '_pending', set()), patch.object(local_audio, '_jobs', queue.Queue()), \
                 patch.object(local_audio, '_progress', {}), patch.object(local_audio, '_runners', []), \
                 patch.object(local_audio.threading, 'Thread'):
                local_audio.prepare(self.con, [dict(videoId='sc:new', title='New', artists='Fixture')],
                                    reserve_target=1, prune=True)
            self.assertFalse(draft.exists())
            self.assertEqual(self.con.execute("select state from local_audio where videoId='sc:fixture'").fetchone()[0], 'evicted')


if __name__ == '__main__':
    unittest.main()
