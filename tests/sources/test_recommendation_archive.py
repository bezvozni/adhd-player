import io
import json
import hashlib
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
import threading
from unittest.mock import Mock, patch
import wave

import numpy as np

import catalog
import player
import recommendation_archive as archive
from tests.paths import CACHE, ROOT
from tests.paths import ROOT


def setUpModule():
    # An archived recording is queued for sound analysis (#174). Here nothing loads the models: a machine with torch
    # would load them on the GPU in the middle of the tests.
    quiet = patch.object(archive.audio_features, 'submit')
    quiet.start()
    unittest.addModuleCleanup(quiet.stop)
    # The direct path's pacing (#624) is audio_download's and has its own tests; here downloads start at once.
    fast = patch.object(archive.audio_download, 'GATE', archive.audio_download.DirectGate(at_once=1000, gap=0))
    fast.start()
    unittest.addModuleCleanup(fast.stop)


def routed(directory=None):
    """Settings that send downloads through the route service, as before #624."""
    return patch.object(archive, 'settings', return_value={'download_paths': ['route']})


class RecommendationArchiveTests(unittest.TestCase):
    def test_unavailable_recommendation_does_not_starve_untouched_candidates(self):
        self.con.executemany('insert into recommendation_audio(videoId,updated) values(?,?)',
                             [('unavailable', 0), ('fresh-track', 1)])
        self.con.commit()
        @contextmanager
        def session(**kwargs):
            yield {'local_proxy_url': 'http://synthetic:synthetic@127.0.0.1:18888'}
        hub = Mock(new_request_id=lambda: 'synthetic-request', session=session)
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'cache/audio').mkdir(parents=True)
            with patch.object(archive.music, 'HERE', directory), \
                 patch.object(archive, 'client', return_value=hub), \
                 patch.object(archive.local_audio, 'download_bytes', side_effect=RuntimeError('unavailable')) as download:
                archive.archive_one(self.con)
                # Even when its retry becomes due, an untouched candidate goes first.
                self.con.execute('update recommendation_audio set next_attempt=0')
                self.con.commit()
                archive.archive_one(self.con)
        self.assertEqual([c.args[0].split('=')[-1] for c in download.call_args_list],
                         ['unavailable', 'fresh-track'])

    def test_queued_rows_of_a_switched_off_platform_do_not_starve_active_ones(self):
        # Issue #163: older rows of a switched-off platform headed the queue on every poll and blocked the rest.
        @contextmanager
        def session(**kwargs):
            yield {'local_proxy_url': 'http://synthetic:synthetic@127.0.0.1:18888'}
        hub = Mock(new_request_id=lambda: 'synthetic-request', session=session)
        cases = (('youtube', [f'sp:{i}' for i in range(15)] + [f'sc:{i}' for i in range(15)], 'AbCdEf123_-'),
                 ('spotify', [f'Yt{i:09d}' for i in range(30)], 'sp:active'))
        for platforms, backlog, wanted in cases:
            with self.subTest(platforms=platforms):
                self.con.execute('delete from recommendation_audio')
                self.con.executemany('insert into recommendation_audio(videoId,updated,priority) values(?,?,1)',
                                     [(vid, index) for index, vid in enumerate(backlog)] + [(wanted, 100)])
                self.con.commit()
                with patch.dict('os.environ', {'MUSIC_PLATFORMS': platforms}), \
                     patch.object(archive, 'client', return_value=hub), \
                     patch.object(archive.local_audio, 'audio_sources', return_value=['https://soundcloud.com/a/b']), \
                     patch.object(archive.local_audio, 'download_bytes', side_effect=RuntimeError('stop')) as download:
                    archive.archive_one(self.con)
                download.assert_called_once()
                # Only the active row was tried; the switched-off backlog stays queued and untouched.
                self.assertEqual(self.con.execute("select videoId,state from recommendation_audio "
                                                  "where state<>'queued' or request_id is not null").fetchall(),
                                 [(wanted, 'retry')])

    def _stall_state(self):
        # Issue #430: the stall facts live in the module; each test starts from a worker that has seen nothing yet.
        self.enterContext(patch.object(archive, '_last_failure', None))
        self.enterContext(patch.object(archive, '_stall_memo', None))
        self.enterContext(patch.object(archive, '_stall_logged', 0.0))
        archive.drive_audio.table(self.con)

    def test_stall_is_said_only_when_recordings_wait_and_none_arrived_for_a_day(self):
        self._stall_state()
        now = 1_800_000_000.0
        self.con.execute("insert into drive_audio values('AbCdEf123_-','f','n',1,?,1,?)", ('0' * 64, now - 3600))
        self.assertIsNone(archive.stall(self.con, now=now), 'nothing waits')
        self.con.execute("insert into recommendation_audio(videoId,updated) values('Waiting0001',0)")
        self.assertIsNone(archive.stall(self.con, now=now), 'a recording arrived an hour ago')
        later = now - 3600 + archive.STALL_AFTER_S * 24.5
        self.assertEqual(archive.stall(self.con, now=later), dict(days=24, since=now - 3600, error=None))
        archive._note_failure(archive.route_gateway.RouteAcquisitionUnknown('1' * 13 + '-' + 'a' * 32))
        self.assertEqual(archive.stall(self.con, now=later)['error'], 'RouteAcquisitionUnknown')
        self.con.execute("update recommendation_audio set state='archived'")
        self.assertIsNone(archive.stall(self.con, now=later), 'the backlog is done: nothing is missing')
        # Deep album/artist rows (priority 4) and switched-off platforms wait for good by design: no false alarm.
        self.con.execute("insert into recommendation_audio(videoId,updated,priority) values('DeepAlbum01',0,4)")
        self.con.execute("insert into recommendation_audio(videoId,updated,priority) values('sc:switched',0,1)")
        with patch.dict('os.environ', {'MUSIC_PLATFORMS': 'youtube'}):
            self.assertIsNone(archive.stall(self.con, now=later))
            self.con.execute("insert into recommendation_audio(videoId,updated,priority) values('Waiting0002',0,3)")
            self.assertEqual(archive.stall(self.con, now=later)['days'], 24)

    def test_stall_needs_both_tables_and_one_recording(self):
        self._stall_state()
        self.con.execute("insert into recommendation_audio(videoId,updated) values('Waiting0001',0)")
        bare = sqlite3.connect(':memory:')
        self.addCleanup(bare.close)
        self.assertIsNone(archive.stall(bare, now=1e10))
        self.assertIsNone(archive.stall(self.con, now=1e10), 'a new library has no recording yet: no stall to say')

    def test_stall_is_read_once_a_minute_on_usage_polls(self):
        self._stall_state()
        self.con.execute("insert into recommendation_audio(videoId,updated) values('Waiting0001',0)")
        self.con.execute("insert into drive_audio values('AbCdEf123_-','f','n',1,?,1,0)", ('0' * 64,))
        self.assertIsNone(archive.stall(self.con, now=1.0), 'an answer for a given moment is not kept')
        first = archive.stall(self.con)
        self.assertGreater(first['days'], 20000)
        self.con.execute('update drive_audio set verified_at=?', (time.time(),))
        self.assertEqual(archive.stall(self.con), first, 'kept for STALL_KEEP_S')
        with patch.object(archive.time, 'monotonic', return_value=time.monotonic() + archive.STALL_KEEP_S + 1):
            self.assertIsNone(archive.stall(self.con))

    def test_a_stall_is_logged_once_an_hour(self):
        self._stall_state()
        self.con.execute("insert into recommendation_audio(videoId,updated) values('Waiting0001',0)")
        self.con.execute("insert into drive_audio values('AbCdEf123_-','f','n',1,?,1,0)", ('0' * 64,))
        archive._note_failure(archive.route_gateway.RouteAcquisitionUnknown('1' * 13 + '-' + 'a' * 32))
        now = 30 * 86400.0
        with patch.object(archive.music, 'log') as log:
            archive.note_stall(self.con, now=now)
            archive.note_stall(self.con, now=now + archive.STALL_LOG_EVERY_S - 1)
            archive.note_stall(self.con, now=now + archive.STALL_LOG_EVERY_S)
        self.assertEqual([c.args for c in log.call_args_list], [
            ('recommendations: no new recording for 30 d while recordings wait (last error RouteAcquisitionUnknown)',),
        ] * 2)

    def test_a_stall_check_that_fails_never_stops_the_archive_and_is_said(self):
        self._stall_state()
        broken = Mock(execute=Mock(side_effect=sqlite3.OperationalError('database is locked')))
        with patch.object(archive.music, 'log') as log:
            self.assertIsNone(archive.note_stall(broken, now=10_000.0))
            self.assertIsNone(archive.note_stall(broken, now=10_001.0))
        self.assertEqual([c.args for c in log.call_args_list],
                         [('recommendations: stall check failed', 'OperationalError')], 'said once an hour')

    def test_the_archive_loop_checks_for_a_stall_after_an_attempt_that_archived_nothing(self):
        self._stall_state()
        stop = threading.Event()
        def audio(con):
            stop.set()
            return None
        with patch.object(archive, 'preparing', return_value=False), \
             patch.object(archive.music, 'db', return_value=Mock()), patch.object(archive, 'ensure'), \
             patch.object(archive, 'archive_one', side_effect=audio), \
             patch.object(archive, 'note_stall') as note:
            archive.maintain(stop, 1)
        note.assert_called_once()

    def test_a_failed_archive_attempt_is_remembered_for_the_stall(self):
        self._stall_state()
        self.con.execute("insert into recommendation_audio(videoId,updated) values('AbCdEf123_-',0)")
        self.con.commit()

        @contextmanager
        def session(**kwargs):
            raise archive.route_gateway.RouteAcquisitionUnknown(kwargs['request_id'])
            yield
        hub = Mock(new_request_id=lambda: '1' * 13 + '-' + 'b' * 32, session=session)
        with routed(), patch.object(archive, 'client', return_value=hub), \
             patch.object(archive, '_resolve_download', return_value=('https://www.youtube.com/watch?v=x', ())):
            self.assertIsNone(archive.archive_one(self.con))
        self.assertEqual(archive._last_failure[1], 'RouteAcquisitionUnknown')

    def test_http_client_needs_no_provider_source_tree(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(archive.music, 'HERE', directory):
            self.assertEqual(archive.client().api_url, 'http://127.0.0.1:18889')

    def test_unresolved_request_survives_worker_restart_and_gateway_downtime(self):
        request_id = '1796200000000-' + 'a'*32
        self.con.execute("insert into recommendation_audio(videoId,state,request_id,updated) "
                         "values('AbCdEf123_-','working',?,0)", (request_id,))
        self.con.commit()
        @contextmanager
        def session(**kwargs):
            self.assertEqual(kwargs['request_id'], request_id)
            raise archive.route_gateway.RouteUnavailable('route_api_unavailable')
            yield
        hub = Mock(session=session)
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'cache/audio').mkdir(parents=True)
            with patch.object(archive.music, 'HERE', directory), routed(), \
                 patch.object(archive, 'client', return_value=hub), \
                 patch.object(archive.local_audio, 'download_bytes') as download:
                self.assertIsNone(archive.archive_one(self.con))
                download.assert_not_called()
        self.assertEqual(self.con.execute('select state,request_id from recommendation_audio').fetchone(),
                         ('route_unknown', request_id))
        hub.new_request_id.assert_not_called()

    def test_album_source_keeps_release_year_with_the_recording(self):
        self.con.execute('update recommendation_frontier set next_fetch=9999999999')
        archive.frontier(self.con, 'album', 'MPREfixture', dict(title='Album'))
        track = dict(videoId='AbCdEf123_-', title='Track', artists=[dict(id='artist', name='Artist')],
                     album=dict(id='MPREfixture', name='Album'))
        api = Mock()
        api.get_album.return_value = dict(title='Album', year='2024', tracks=[track])
        with patch.object(archive.music, 'api', return_value=api):
            self.assertTrue(archive.collect(self.con))
        self.assertEqual(catalog.recording_metadata(self.con, track['videoId'])['release_year'], 2024)

    def test_activation_retires_old_audio_without_deleting_preferences_or_files(self):
        archive.drive_audio.table(self.con)
        for index in range(2):
            vid = 'new-' + str(index)
            self.con.execute("insert into local_audio(videoId,state) values(?,'ready')", (vid,))
            self.con.execute("insert into recommendation_audio(videoId,state,updated) values(?,'archived',0)", (vid,))
            self.con.execute("insert into drive_audio values(?,?,?,4,?,100,1)", (vid, vid, 'fixture.m4a', 'a'*64))
        self.con.execute("insert into local_audio(videoId,state,retained,path) values('old','ready',1,'rollback-original')")
        self.con.execute('create table liked(videoId text)')
        self.con.execute("insert into liked values('old')")
        self.assertEqual(archive.activate(self.con), 2)
        self.assertEqual(self.con.execute("select state,path from local_audio where videoId='old'").fetchone(),
                         ('legacy', 'rollback-original'))
        self.assertEqual(self.con.execute('select videoId from liked').fetchone()[0], 'old')
        self.assertTrue(archive.drive_audio.primary(self.con))

    def test_routed_archive_admits_into_an_extended_existing_pool_without_disk_cache(self):
        self.con.execute('create table pool(videoId text primary key,title text,artists text,added_at text,source text,src_pl text)')
        vid = 'AbCdEf123_-'
        sid = archive.frontier(self.con, 'mix', 'fixture', {})
        archive.ingest(self.con, sid, 'mix', 'fixture', 'Mix',
                       [dict(videoId=vid, title='Track', artists=[dict(id='artist', name='Artist')])], {})
        self.con.commit()
        @contextmanager
        def session(**kwargs):
            yield {'local_proxy_url': 'http://synthetic:synthetic@127.0.0.1:18888'}
        hub = Mock(new_request_id=lambda: 'synthetic-request', session=session)
        data = b'fixture audio'
        facts = dict(duration=100, sha256=hashlib.sha256(data).hexdigest())
        def download_bytes(url, **kwargs):
            self.assertIn('proxy', kwargs)
            self.assertEqual(kwargs['max_bytes'], archive.drive_audio.MAX_TRACK_BYTES)
            return data, '.webm', dict(facts, expected_duration=100, duration_verified=False)
        with tempfile.TemporaryDirectory(dir=ROOT / 'cache') as directory:
            Path(directory, 'cache/audio').mkdir(parents=True)
            with patch.object(archive.music, 'HERE', directory), patch.object(archive, 'client', return_value=hub), \
                 routed(), patch.object(archive.local_audio, 'download_bytes', side_effect=download_bytes), \
                 patch.object(archive.intro, 'analyze_bytes_with_duration', return_value=(None, [], None, 100.0)), \
                 patch.object(archive.intro, 'cache'), \
                 patch.object(archive.drive_audio, 'archive_bytes', return_value=dict(size=len(data), sha256=facts['sha256'])), \
                 patch.object(archive.audio_features, 'submit') as submit:
                result = archive.archive_one(self.con)
            self.assertIsNotNone(result)
            submit.assert_called_once_with(vid, data)   # #174: every archived recording gets its sound measured
            self.assertEqual(list(Path(directory, 'cache/audio').iterdir()), [])
        self.assertEqual(self.con.execute('select videoId,src_pl from pool').fetchone(), (vid, None))
        self.assertEqual(self.con.execute('select state,path from local_audio').fetchone(), ('ready', None))
        self.assertEqual(self.con.execute('select state from recommendation_audio').fetchone()[0], 'archived')

    def test_archived_recording_keeps_its_audible_onset_like_a_local_file(self):
        # Issue #162: without the onset, a skip during the silent intro of an archived recording is not a misskip.
        def wav_with_silent_lead(seconds):
            rate = archive.intro.RATE
            pcm = (.3 * np.sin(2 * np.pi * 220 * np.arange(30 * rate) / rate) * 32767).astype('<i2')
            pcm[:seconds * rate] = 0
            buffer = io.BytesIO()
            with wave.open(buffer, 'wb') as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(rate)
                out.writeframes(pcm.tobytes())
            return buffer.getvalue()

        def ffmpeg(command, input=None, **kwargs):
            # Stands in for ffmpeg: decodes the WAV into the mono float PCM that intro.py reads.
            source = command[command.index('-i') + 1]
            if source == 'pipe:0' and ext == '.m4a':
                raise subprocess.CalledProcessError(1, command)  # an .m4a with its index at the end needs a file
            with wave.open(io.BytesIO(input if source == 'pipe:0' else Path(source).read_bytes())) as decoded:
                samples = np.frombuffer(decoded.readframes(decoded.getnframes()), '<i2') / 32768
            return subprocess.CompletedProcess(command, 0, samples.astype('<f4').tobytes(), b'')

        @contextmanager
        def session(**kwargs):
            yield {'local_proxy_url': 'http://synthetic:synthetic@127.0.0.1:18888'}
        hub = Mock(new_request_id=lambda: 'synthetic-request', session=session)
        # From the downloaded bytes, and from the temporary file when ffmpeg cannot read an .m4a from a pipe.
        for vid, ext, silent_lead in (('OnsetWebm01', '.webm', 4), ('OnsetM4a001', '.m4a', 3)):
            with self.subTest(ext=ext):
                data = wav_with_silent_lead(silent_lead)
                facts = dict(duration=30, sha256=hashlib.sha256(data).hexdigest(), duration_verified=True)
                self.con.execute('insert into recommendation_audio(videoId,updated) values(?,0)', (vid,))
                self.con.commit()
                with tempfile.TemporaryDirectory(dir=ROOT / 'cache') as directory:
                    with patch.object(archive.music, 'HERE', directory), patch.object(archive, 'client', return_value=hub), \
                         patch.object(archive.local_audio, 'download_bytes', return_value=(data, ext, facts)), \
                         patch.object(archive.ffmpeg_tool, 'ffmpeg', return_value=Path('ffmpeg')), \
                         patch.object(archive.intro, 'subprocess',
                                      SimpleNamespace(run=ffmpeg, SubprocessError=subprocess.SubprocessError)), \
                         patch.object(archive.drive_audio, 'archive_bytes', return_value=dict(size=len(data), sha256=facts['sha256'])):
                        self.assertEqual(archive.archive_one(self.con)['videoId'], vid)
                self.assertEqual(archive.intro.onset(self.con, vid), silent_lead * 1000)

    def test_slow_metadata_source_does_not_block_audio_queue(self):
        entered, release, archived, stop = (threading.Event() for _ in range(4))
        def collect(con):
            entered.set()
            release.wait(2)
        def audio(con):
            if entered.wait(1):
                archived.set()
            stop.set()
            release.set()
            return None
        with patch.object(archive, 'preparing', return_value=True), \
             patch.object(archive.music, 'db', return_value=Mock()), patch.object(archive, 'ensure'), \
             patch.object(archive, 'collect', side_effect=collect), patch.object(archive, 'archive_one', side_effect=audio):
            worker = threading.Thread(target=archive.maintain, args=(stop,))
            worker.start()
            worker.join(4)
            release.set()
        self.assertTrue(archived.is_set())
        self.assertFalse(worker.is_alive())

    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        self.addCleanup(self.con.close)
        self.con.execute('create table tracks(videoId text primary key,title text,artists text)')
        archive.ensure(self.con)

    def test_due_home_refreshes_before_a_deep_album_and_artist_backlog(self):
        # M47: 78k albums/artists with next_fetch=0 starved Home for ~38 hours.
        for index in range(50):
            archive.frontier(self.con, 'album', f'MPRE{index:04d}', dict(title='Album'))
            archive.frontier(self.con, 'artist', f'UC{index:04d}', dict(title='Artist'))
        self.con.execute("update recommendation_frontier set next_fetch=0 where kind in ('album','artist')")
        self.con.execute("update recommendation_frontier set next_fetch=9999999999 where kind in ('explore','charts','moods')")
        self.con.execute("update recommendation_frontier set next_fetch=5 where kind='home'")
        self.con.commit()
        api = Mock()
        api.get_home.return_value = []
        with patch.object(archive.music, 'api', return_value=api):
            self.assertTrue(archive.collect(self.con))
        api.get_home.assert_called_once()
        api.get_album.assert_not_called()
        api.get_artist.assert_not_called()

    def test_fresh_home_recommendations_are_archived_before_older_album_backfill(self):
        album = archive.frontier(self.con, 'album', 'MPREold', dict(title='Old album'))
        archive.ingest(self.con, album, 'album', 'MPREold', 'Old album',
                       [dict(videoId='OldAlbum001', title='Old')], {})
        self.con.execute('update recommendation_audio set updated=0')
        home = archive.frontier(self.con, 'recommendations', 'home:Quick picks', dict(title='Quick picks'))
        archive.ingest(self.con, home, 'recommendations', 'home:Quick picks', 'Quick picks',
                       [dict(videoId='FreshHome01', title='Fresh')], {})
        self.con.commit()
        self.assertEqual(self.con.execute(
            "select videoId from recommendation_audio order by priority,updated,videoId").fetchone()[0], 'FreshHome01')
        # The same recording later seen in an album keeps its better priority.
        archive.ingest(self.con, album, 'album', 'MPREold', 'Old album', [dict(videoId='FreshHome01', title='Fresh')], {})
        self.assertEqual(self.con.execute(
            "select priority from recommendation_audio where videoId='FreshHome01'").fetchone()[0], 0)

    def test_explore_charts_and_moods_add_recommendation_sources(self):
        self.con.execute("update recommendation_frontier set next_fetch=9999999999")
        self.con.commit()
        api = Mock()
        api.get_explore.return_value = dict(
            top_songs=dict(items=[dict(videoId='TopSong0001', title='Top')]),
            trending=dict(items=[dict(videoId='Trending001', title='Trend')]),
            moods_and_genres=[dict(title='Chill', params='p')])
        api.get_charts.return_value = dict(countries=dict(selected='ZZ'),
                                           videos=[dict(playlistId='PLchart', title='Top videos')])
        api.get_mood_categories.return_value = {'Moods': [dict(title=f'm{i}', params=f'p{i}') for i in range(40)]}
        api.get_mood_playlists.return_value = [dict(playlistId='PLmood', title='Focus')]
        with patch.object(archive.music, 'api', return_value=api):
            for kind in ('explore', 'charts', 'moods'):
                self.con.execute('update recommendation_frontier set next_fetch=9999999999')
                self.con.execute('update recommendation_frontier set next_fetch=0 where kind=?', (kind,))
                self.con.commit()
                self.assertTrue(archive.collect(self.con))
        queued = {row[0] for row in self.con.execute('select videoId from recommendation_audio')}
        self.assertEqual(queued, {'TopSong0001', 'Trending001'})
        kinds = {row[0] for row in self.con.execute(
            "select kind from recommendation_frontier where source_key in ('PLchart','PLmood')")}
        self.assertEqual(kinds, {'playlist'})
        self.assertEqual(api.get_mood_playlists.call_count, archive.MOOD_PLAYLIST_CATEGORIES)
        self.assertTrue(archive.REFRESH_SECONDS['explore'] < archive.REFRESH_SECONDS['charts']
                        < archive.REFRESH_SECONDS['moods'])

    def test_existing_audio_queue_gains_a_priority_column(self):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        con.execute('create table tracks(videoId text primary key,title text,artists text)')
        con.execute("create table recommendation_audio(videoId text primary key, state text not null default 'queued', "
                    "next_attempt real not null default 0, request_id text, error text, updated real not null)")
        con.execute("insert into recommendation_audio(videoId,updated) values('Existing001',1)")
        con.execute("insert into recommendation_audio(videoId,updated) values('SeenOnHome1',2)")
        con.execute("create table recommendation_seen(source_id text not null, videoId text not null, "
                    "observed_at real not null, position integer not null, primary key(source_id,videoId,observed_at,position))")
        con.execute("create table recommendation_source_edges(parent_id text not null, child_id text not null, "
                    "first_seen real not null, last_seen real not null, primary key(parent_id,child_id))")
        archive.source_graph.ensure(con)
        home = archive.source_graph.register(con, 'youtube', 'home', 'home', 'YouTube Music Home')
        con.execute("insert into recommendation_source_edges values(?,'shelf',0,0)", (home,))
        con.execute("insert into recommendation_seen values('shelf','SeenOnHome1',0,0)")
        archive.ensure(con)
        self.assertEqual(dict(con.execute('select videoId,priority from recommendation_audio').fetchall()),
                         {'Existing001': 3, 'SeenOnHome1': 0})

    def test_multiple_sources_keep_attributes_and_occurrences_but_one_audio_job(self):
        row = dict(videoId='AbCdEf123_-', title='Track', artists=[dict(id='artist', name='Artist')],
                   album=dict(id='album', name='Album'), custom_feature=dict(value=7), duration_seconds=100)
        for key in ('first mix', 'second mix'):
            sid = archive.frontier(self.con, 'mix', key, dict(title=key))
            archive.ingest(self.con, sid, 'mix', key, key, [row, row], dict(custom_source_attribute='kept'))
        self.assertEqual(self.con.execute('select count(*) from recommendation_audio').fetchone()[0], 1)
        self.assertEqual(self.con.execute('select count(*) from track_sources').fetchone()[0], 2)
        self.assertEqual(self.con.execute('select count(*) from recommendation_seen').fetchone()[0], 4)
        values = [json.loads(r[0]) for r in self.con.execute('select metadata_json from catalog_observation')]
        self.assertTrue(any(v.get('custom_feature') == {'value': 7} for v in values))
        self.assertTrue(any(v.get('custom_source_attribute') == 'kept' for v in values))

    def test_discovered_playlists_albums_and_artists_keep_parent_links(self):
        parent = archive.frontier(self.con, 'home', 'fixture-home', {})
        rows = [dict(playlistId='RDfixture', title='Mix'), dict(playlistId='PLfixture', title='Playlist'),
                dict(browseId='MPREfixture', title='Album'), dict(browseId='UCfixture', title='Artist')]
        archive.ingest(self.con, parent, 'home', 'fixture-home', 'Home', rows, {})
        self.assertEqual(self.con.execute('select count(*) from recommendation_source_edges where parent_id=?',
                                         (parent,)).fetchone()[0], 4)

    def test_open_player_keeps_audio_archiving_running_while_pausing_metadata(self):
        with patch.object(archive, 'preparing', return_value=False), \
             patch.object(archive.music, 'db', return_value=Mock()), patch.object(archive, 'ensure'), \
             patch.object(archive, 'collect') as collect, \
             patch.object(archive, 'archive_one', return_value=dict(videoId='AbCdEf123_-', bytes=4, sha256='a'*64)) as audio:
            result = archive.step()
            collect.assert_not_called()
            audio.assert_called_once()
            self.assertEqual(result['collected'], False)
            self.assertEqual(result['archived']['videoId'], 'AbCdEf123_-')

    def test_maintain_runs_multiple_archive_workers_concurrently_even_with_open_player(self):
        barrier = threading.Barrier(2, timeout=2)
        both_ran = threading.Event()
        stop = threading.Event()
        def audio(con):
            try:
                barrier.wait()
                both_ran.set()
            except threading.BrokenBarrierError:
                pass
            stop.set()
            return None
        with patch.object(archive, 'preparing', return_value=False), \
             patch.object(archive.music, 'db', return_value=Mock()), patch.object(archive, 'ensure'), \
             patch.object(archive, 'collect') as collect, patch.object(archive, 'archive_one', side_effect=audio):
            worker = threading.Thread(target=archive.maintain, args=(stop, 2))
            worker.start()
            worker.join(4)
        self.assertTrue(both_ran.is_set())
        collect.assert_not_called()
        self.assertFalse(worker.is_alive())

    def test_adaptive_controller_scales_up_down_and_enforces_ram_byte_budget(self):
        t = [100.0]
        free_ram = [2000 * 1024 * 1024]
        ctrl = archive.AdaptiveController(
            initial=4, minimum=2, maximum=8,
            inflight_budget=40 * 1024 * 1024,
            ram_probe=lambda: free_ram[0],
            upload_interval=0.0,
            clock=lambda: t[0],
        )
        stop = threading.Event()
        # Acquire 4 slots (100% saturated) with small 2 MiB tracks -> scale up after STEP_UP_INTERVAL.
        slots = [ctrl.acquire_slot(stop, estimate=2 * 1024 * 1024) for _ in range(4)]
        self.assertEqual(ctrl.active, 4)
        t[0] += archive.STEP_UP_INTERVAL + 1.0
        ctrl.note_success()
        self.assertEqual(ctrl.target, 8)
        # Update one active slot to a large 30 MiB file -> byte budget (40 MiB) prevents grabbing another 8 MiB slot.
        ctrl.update_bytes(slots[0], 30 * 1024 * 1024)
        self.assertEqual(ctrl.inflight_bytes, 36 * 1024 * 1024)
        blocked_stop = threading.Event()
        timer = threading.Timer(0.15, blocked_stop.set)
        timer.start()
        try:
            self.assertIsNone(ctrl.acquire_slot(blocked_stop, estimate=8 * 1024 * 1024))
        finally:
            timer.cancel()
        # Releasing the large 30 MiB slot immediately frees RAM byte budget for new workers.
        ctrl.release_slot(slots[0])
        self.assertEqual(ctrl.inflight_bytes, 6 * 1024 * 1024)
        extra = ctrl.acquire_slot(stop, estimate=8 * 1024 * 1024)
        self.assertIsNotNone(extra)
        # Isolated RouteAcquisitionUnknown does not shrink; burst of 3 does.
        ctrl.note_congestion('RouteAcquisitionUnknown')
        ctrl.note_congestion('RouteAcquisitionUnknown')
        self.assertEqual(ctrl.target, 8)
        # Drive rate_limited shrinks immediately (8 -> 5), with cooldown preventing immediate cascade.
        ctrl.note_congestion('drive_rate_limited')
        self.assertEqual(ctrl.target, 5)
        ctrl.note_congestion('drive_rate_limited')
        self.assertEqual(ctrl.target, 5)
        # Low system free RAM shrinks further once cooldown passes.
        t[0] += archive.STEP_DOWN_COOLDOWN + 1.0
        free_ram[0] = 500 * 1024 * 1024
        ctrl._cached_ram_at = 0.0
        ctrl.note_congestion('low_ram')
        self.assertEqual(ctrl.target, 3)
        for s in slots[1:] + [extra]:
            ctrl.release_slot(s)
        self.assertEqual((ctrl.active, ctrl.inflight_bytes), (0, 0))

    def test_route_selector_avoids_bot_blocked_services_and_prefers_fast_routes(self):
        t = [100.0]
        sel = archive.RouteSelector(clock=lambda: t[0])
        hub = Mock()
        hub.status.return_value = {'providers': [
            {'id': 'psiphon-00', 'service': 'psiphon', 'healthy': True, 'available': True, 'latency_ms': 200, 'speed': {'download_mbps': 7.0}},
            {'id': 'psiphon-01', 'service': 'psiphon', 'healthy': True, 'available': True, 'latency_ms': 250, 'speed': {'download_mbps': 5.0}},
            {'id': 'opera-fast', 'service': 'opera', 'healthy': True, 'available': True, 'latency_ms': 400, 'speed': {'download_mbps': 4.5}},
            {'id': 'opera-slow', 'service': 'opera', 'healthy': True, 'available': True, 'latency_ms': 1500, 'speed': {'download_mbps': 0.3}},
        ]}
        p1, s1 = sel.pick(hub)
        self.assertEqual((p1, s1), ('psiphon-00', 'psiphon'))
        sel.record_failure(p1, s1, kind='bot')
        sel.release(p1)
        p2, s2 = sel.pick(hub)
        self.assertEqual((p2, s2), ('psiphon-01', 'psiphon'))
        # Second bot block cools down the entire psiphon service for 600s.
        sel.record_failure(p2, s2, kind='bot')
        sel.release(p2)
        p3, s3 = sel.pick(hub)
        self.assertEqual((p3, s3), ('opera-fast', 'opera'))
        sel.release(p3)
        # Error classifier distinguishes bot-check, proxy error, and dead video.
        self.assertEqual(archive._classify_download_error(RuntimeError("Sign in to confirm you're not a bot")), 'bot')
        self.assertEqual(archive._classify_download_error(RuntimeError('Tunnel connection failed: 502 Proxy Error')), 'proxy')
        self.assertEqual(archive._classify_download_error(RuntimeError('ERROR: [youtube] x: Video unavailable')), 'video_unavailable')

    def _archive_direct(self, settings, download):
        """archive_one on one queued YouTube row with these settings; returns (result, route client mock)."""
        self.con.execute("insert or ignore into recommendation_audio(videoId,updated) values('AbCdEf123_-',0)")
        self.con.commit()
        hub = Mock(new_request_id=lambda: '1' * 13 + '-' + 'c' * 32)
        with tempfile.TemporaryDirectory(dir=ROOT / 'cache') as directory:
            Path(directory, 'cache/audio').mkdir(parents=True)
            with patch.object(archive.music, 'HERE', directory), \
                 patch.object(archive, 'settings', return_value=settings), \
                 patch.object(archive, 'client', return_value=hub) as client, \
                 patch.object(archive.local_audio, 'download_bytes', side_effect=download), \
                 patch.object(archive.intro, 'analyze_bytes_with_duration', return_value=(None, [], None, 100.0)), \
                 patch.object(archive.intro, 'cache'), \
                 patch.object(archive.drive_audio, 'archive_bytes',
                              side_effect=lambda con, vid, data, *a, **k: dict(size=len(data), sha256='a' * 64)):
                return archive.archive_one(self.con), client

    @staticmethod
    def _audio(url, **kwargs):
        data = b'direct audio'
        return data, '.webm', dict(duration=100, sha256=hashlib.sha256(data).hexdigest(), duration_verified=True)

    def test_the_archive_downloads_directly_and_never_asks_the_route_service_by_default(self):
        # Issue #624: the owner asked (2027-01-02) to download without the route service, whose silence had kept
        # the archive empty for 25 days. With no `download_paths` the route client is never even made.
        def download(url, **kwargs):
            self.assertNotIn('proxy', kwargs, "the direct path uses this PC's own connection")
            return self._audio(url)
        result, client = self._archive_direct({'route_api_url': 'http://127.0.0.1:18889'}, download)
        self.assertEqual(result['videoId'], 'AbCdEf123_-')
        client.assert_not_called()
        self.assertEqual(self.con.execute('select state,request_id from recommendation_audio').fetchone(),
                         ('archived', None))

    def test_a_silent_route_service_falls_through_to_the_direct_path(self):
        calls = []
        def download(url, **kwargs):
            calls.append(kwargs.get('proxy'))
            return self._audio(url)
        with patch.object(archive.audio_download, '_via_route',
                          side_effect=archive.route_gateway.RouteAcquisitionUnknown('1' * 13 + '-' + 'c' * 32)) as route:
            result, client = self._archive_direct({'download_paths': ['route', 'direct']}, download)
        route.assert_called_once()
        self.assertEqual(result['videoId'], 'AbCdEf123_-')
        self.assertEqual(calls, [None], 'one direct download after the route gave no lease')
        self.assertEqual(self.con.execute('select state,request_id from recommendation_audio').fetchone(),
                         ('archived', None))

    def test_a_row_left_uncertain_by_the_route_service_is_downloaded_directly(self):
        # About 2,600 rows waited in `route_unknown` with a lease request ID; the direct path takes them as usual.
        self.con.execute("insert into recommendation_audio(videoId,state,request_id,updated) "
                         "values('AbCdEf123_-','route_unknown',?,0)", ('1' * 13 + '-' + 'd' * 32,))
        result, client = self._archive_direct({}, self._audio)
        self.assertEqual(result['videoId'], 'AbCdEf123_-')
        self.assertEqual(self.con.execute('select state,request_id from recommendation_audio').fetchone(),
                         ('archived', None))

    def test_a_direct_failure_is_a_plain_retry_without_a_request_id(self):
        def download(url, **kwargs):
            raise RuntimeError('ERROR: [youtube] AbCdEf123_-: Video unavailable')
        result, client = self._archive_direct({}, download)
        self.assertIsNone(result)
        state, request_id, error, due = self.con.execute(
            'select state,request_id,error,next_attempt from recommendation_audio').fetchone()
        self.assertEqual((state, request_id, error), ('retry', None, 'RuntimeError'))
        self.assertGreater(due, time.time() + archive.VIDEO_UNAVAILABLE_RETRY_SECONDS - 60)

    def test_no_row_is_taken_while_direct_downloads_pause_after_a_bot_check(self):
        t = [1000.0]
        gate = archive.audio_download.DirectGate(at_once=4, gap=0, pause=600, clock=lambda: t[0])
        gate._cond.wait = lambda timeout: t.__setitem__(0, t[0] + timeout)   # no real sleep in the pause
        def download(url, **kwargs):
            raise RuntimeError("ERROR: [youtube] AbCdEf123_-: Sign in to confirm you're not a bot")
        with patch.object(archive.audio_download, 'GATE', gate), patch.object(archive.audio_download.music, 'log'):
            self._archive_direct({}, download)
            self.assertEqual(gate.paused(), 600)
            self.con.execute('update recommendation_audio set next_attempt=0')
            self.con.commit()
            with patch.object(archive, 'settings', return_value={}), \
                 patch.object(archive.local_audio, 'download_bytes') as again:
                self.assertIsNone(archive.archive_one(self.con))
                again.assert_not_called()
        self.assertEqual(self.con.execute('select state from recommendation_audio').fetchone(), ('retry',))

    def test_artist_and_album_crawl_does_not_fan_out_recursively_into_more_albums_or_artists(self):
        self.con.execute('update recommendation_frontier set next_fetch=9999999999')
        archive.frontier(self.con, 'artist', 'UCseed0001', dict(title='Seed Artist'))
        self.con.commit()
        api = Mock()
        api.get_artist.return_value = dict(
            title='Seed Artist',
            songs=dict(results=[dict(videoId='SongTrack01', title='Song')]),
            videos=dict(results=[dict(videoId='VideoTrk001', title='Video')]),
            albums=dict(results=[dict(browseId='MPREchild01', title='Child Album')]),
            singles=dict(results=[dict(browseId='MPREsingle1', title='Child Single')]),
            related=dict(results=[dict(browseId='UCrelated01', title='Related Artist')]),
        )
        with patch.object(archive.music, 'api', return_value=api):
            self.assertTrue(archive.collect(self.con))
        keys = {row[0] for row in self.con.execute('select source_key from recommendation_frontier')}
        self.assertIn('UCseed0001', keys)
        self.assertNotIn('MPREchild01', keys)
        self.assertNotIn('MPREsingle1', keys)
        self.assertNotIn('UCrelated01', keys)
        # Also verify direct ingest() from an album/playlist does not enqueue deep album/artist frontier nodes.
        album_sid = archive.frontier(self.con, 'album', 'MPREdirect1', dict(title='Direct Album'))
        archive.ingest(self.con, album_sid, 'album', 'MPREdirect1', 'Direct Album',
                       [dict(browseId='MPREnested1', title='Nested'), dict(browseId='UCnested001', title='Nested Art')], {})
        keys = {row[0] for row in self.con.execute('select source_key from recommendation_frontier')}
        self.assertNotIn('MPREnested1', keys)
        self.assertNotIn('UCnested001', keys)

    def test_archive_one_skips_deep_album_and_artist_audio_unless_promoted_by_surface(self):
        album_sid = archive.frontier(self.con, 'album', 'MPREdeep001', dict(title='Deep Album'))
        archive.ingest(self.con, album_sid, 'album', 'MPREdeep001', 'Deep Album',
                       [dict(videoId='DeepAlbum01', title='Deep Track')], {})
        self.con.commit()
        self.assertEqual(self.con.execute("select priority from recommendation_audio where videoId='DeepAlbum01'").fetchone()[0], 4)

        hub = Mock()
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(archive.music, 'HERE', directory), \
                 patch.object(archive, 'client', return_value=hub), \
                 patch.object(archive.local_audio, 'download_bytes') as download:
                self.assertIsNone(archive.archive_one(self.con))
                download.assert_not_called()

        # Once the same track appears on a recommendation surface (mix), its priority promotes and archive_one picks it up.
        mix_sid = archive.frontier(self.con, 'mix', 'RDgood00001', dict(title='Good Mix'))
        archive.ingest(self.con, mix_sid, 'mix', 'RDgood00001', 'Good Mix',
                       [dict(videoId='DeepAlbum01', title='Deep Track')], {})
        self.con.commit()
        self.assertEqual(self.con.execute("select priority from recommendation_audio where videoId='DeepAlbum01'").fetchone()[0], 1)

    def test_ensure_backfills_active_spotify_and_soundcloud_pool_tracks_and_archives_them(self):
        self.con.execute('create table pool(videoId text primary key,title text,artists text,added_at text,source text)')
        self.con.execute("insert into tracks(videoId,title,artists) values('sp:abc123','Sp Track','Sp Artist')")
        self.con.execute("insert into tracks(videoId,title,artists) values('sc:987654','Sc Track','Sc Artist')")
        self.con.execute("insert into pool values('sp:abc123','Sp Track','Sp Artist','2026-12-08','spotify_saved: me')")
        self.con.execute("insert into pool values('sc:987654','Sc Track','Sc Artist','2026-12-08','soundcloud_related: sc:1')")
        self.con.commit()

        archive.ensure(self.con)
        queued = dict(self.con.execute("select videoId,priority from recommendation_audio where videoId in ('sp:abc123','sc:987654')").fetchall())
        self.assertEqual(queued, {'sp:abc123': 1, 'sc:987654': 1})

        seen_domains, seen_urls = [], []
        @contextmanager
        def session(**kwargs):
            seen_domains.append(kwargs['allowed_domains'])
            yield {'local_proxy_url': 'http://synthetic:synthetic@127.0.0.1:18888'}
        hub = Mock(new_request_id=lambda: 'req-foreign', session=session)
        data = b'foreign audio bytes'
        facts = dict(duration=120, sha256=hashlib.sha256(data).hexdigest(), expected_duration=120, duration_verified=True)

        def fake_sources(con, track):
            if track['videoId'] == 'sp:abc123':
                return ['https://music.youtube.com/watch?v=TwinVid0001']
            return ['https://soundcloud.com/sc-artist/sc-track']

        def fake_download(url, **kwargs):
            seen_urls.append(url)
            return data, '.m4a', dict(facts)

        with tempfile.TemporaryDirectory(dir=ROOT / 'cache') as directory:
            Path(directory, 'cache/audio').mkdir(parents=True)
            with patch.object(archive.music, 'HERE', directory), routed(), \
                 patch.object(archive, 'client', return_value=hub), \
                 patch.object(archive.local_audio, 'audio_sources', side_effect=fake_sources), \
                 patch.object(archive.local_audio, 'download_bytes', side_effect=fake_download), \
                 patch.object(archive.intro, 'analyze_bytes_with_duration', return_value=(None, [], None, 120.0)), \
                 patch.object(archive.intro, 'cache'), \
                 patch.object(archive.drive_audio, 'archive_bytes', return_value=dict(size=len(data), sha256=facts['sha256'])):
                r1 = archive.archive_one(self.con)
                r2 = archive.archive_one(self.con)

        self.assertEqual({r1['videoId'], r2['videoId']}, {'sp:abc123', 'sc:987654'})
        self.assertIn('https://music.youtube.com/watch?v=TwinVid0001', seen_urls)
        self.assertIn('https://soundcloud.com/sc-artist/sc-track', seen_urls)
        self.assertIn(archive.DOMAINS, seen_domains)
        self.assertIn(archive.SOUNDCLOUD_DOMAINS, seen_domains)
        # Pool source provenance is preserved and local_audio marks both ready for Drive playback.
        self.assertEqual(dict(self.con.execute("select videoId,source from pool").fetchall()),
                         {'sp:abc123': 'spotify_saved: me', 'sc:987654': 'soundcloud_related: sc:1'})
        self.assertEqual(dict(self.con.execute("select videoId,state from local_audio").fetchall()),
                         {'sp:abc123': 'ready', 'sc:987654': 'ready'})

    def test_archive_one_skips_shelved_platform_candidates(self):
        self.con.execute("insert into recommendation_audio(videoId,updated,priority) values('sc:999',0,1)")
        self.con.commit()
        hub = Mock(new_request_id=lambda: 'req-skip')
        with patch.dict('os.environ', {'MUSIC_PLATFORMS': 'youtube'}), \
             patch.object(archive, 'client', return_value=hub), \
             patch.object(archive.local_audio, 'download_bytes') as download:
            self.assertIsNone(archive.archive_one(self.con))
            download.assert_not_called()

    def test_idle_archive_poll_reads_pending_rows_through_an_index(self):
        # Issue #187: idle workers poll every 2 s under music._lock and the archive only grows,
        # so the candidate query must neither step over archived rows nor sort them.
        self.con.executemany("insert into recommendation_audio(videoId,state,updated,priority) values(?,'archived',?,?)",
                             [(f'Archived{index:04d}', index, index % 4) for index in range(2000)])
        self.con.execute("insert into recommendation_audio(videoId,state,updated,priority,next_attempt) "
                         "values('RetryLater1','retry',0,0,9999999999)")
        self.con.commit()
        con = Mock(wraps=self.con)
        with tempfile.TemporaryDirectory() as directory, patch.object(archive.music, 'HERE', directory), \
             patch.object(archive, 'client', return_value=Mock()):
            self.assertIsNone(archive.archive_one(con))
        sql, params = con.execute.call_args.args
        self.assertIn('from recommendation_audio', sql)
        plan = ' '.join(row[3] for row in self.con.execute('explain query plan ' + sql, params))
        self.assertIn('recommendation_audio_pending', plan)
        self.assertNotIn('TEMP B-TREE', plan)

    def audio_indexes(self, con):
        return {row[0] for row in con.execute(
            "select name from sqlite_master where type='index' and tbl_name='recommendation_audio' "
            "and name not like 'sqlite_autoindex_%'")}

    def test_archive_queue_keeps_only_the_pending_index(self):
        # Issue #255: no query reads recommendation_audio in (priority, updated) order outside the partial pending
        # index, so the old full index recommendation_audio_order only cost every write. It is not created again,
        # and a database from before keeps it no longer.
        self.assertEqual(self.audio_indexes(self.con), {'recommendation_audio_pending'})
        self.con.execute('create index recommendation_audio_order on recommendation_audio(priority, updated)')
        self.con.commit()
        archive.ensure(self.con)
        self.assertEqual(self.audio_indexes(self.con), {'recommendation_audio_pending'})

    def collect_noting_open_writes(self, api):
        """One collect with a music._lock that notes, at each release, whether the collector left a write open."""
        open_at_release, real, con = [], threading.Lock(), self.con

        class Lock:
            def __enter__(self):
                real.acquire()

            def __exit__(self, *exc):
                open_at_release.append(con.in_transaction)
                real.release()

        with patch.object(archive.music, '_lock', Lock()), patch.object(archive.music, 'api', return_value=api):
            return archive.collect(self.con), open_at_release

    def due_only(self, sid):
        self.con.execute('update recommendation_frontier set next_fetch=9999999999')
        self.con.execute('update recommendation_frontier set next_fetch=0 where source_id=?', (sid,))
        self.con.commit()

    def test_collector_commits_before_it_releases_the_music_lock(self):
        # Issue #85: an ingest left uncommitted kept SQLite's write lock while music._lock was free. The next thread
        # to write under music._lock (a skip, a queue request) then waited out the busy timeout, and the collector,
        # which needed music._lock to commit, waited for it.
        track = dict(videoId='AbCdEf123_-', title='Track', artists=[dict(id='artist', name='Artist')])
        api = Mock()
        api.get_home.return_value = [dict(title='Quick picks', contents=[track, dict(playlistId='RDhome', title='M')]),
                                     dict(title='Albums', contents=[dict(browseId='MPREhome', title='Album')])]
        api.get_watch_playlist.return_value = dict(title='Mix', tracks=[track])
        api.get_playlist.return_value = dict(title='Playlist', tracks=[track])
        api.get_album.return_value = dict(title='Album', year='2024', tracks=[track])
        api.get_artist.return_value = dict(name='Artist', songs=dict(results=[track]))
        api.get_explore.return_value = dict(top_songs=dict(items=[track]))
        api.get_charts.return_value = dict(videos=[dict(playlistId='PLchart', title='Top videos')])
        api.get_mood_categories.return_value = {'Moods': [dict(title=f'm{i}', params=f'p{i}') for i in range(3)]}
        api.get_mood_playlists.side_effect = lambda params: [dict(playlistId='PLmood' + params, title=params)]
        roots = dict(self.con.execute("select kind,source_id from recommendation_frontier "
                                      "where kind in ('home','explore','charts','moods')").fetchall())
        jobs = [('home', roots['home']), ('explore', roots['explore']), ('charts', roots['charts']),
                ('moods', roots['moods'])] + [
            (kind, archive.frontier(self.con, kind, key, dict(title=kind)))
            for kind, key in (('mix', 'RDfixture'), ('playlist', 'PLfixture'), ('album', 'MPREfixture'),
                              ('artist', 'UCfixture'))]
        for kind, sid in jobs:
            with self.subTest(kind=kind):
                self.due_only(sid)
                before = time.time()
                collected, open_at_release = self.collect_noting_open_writes(api)
                self.assertTrue(collected)
                self.assertTrue(open_at_release)
                self.assertNotIn(True, open_at_release)
                error, next_fetch = self.con.execute('select error,next_fetch from recommendation_frontier '
                                                     'where source_id=?', (sid,)).fetchone()
                self.assertIsNone(error)
                self.assertGreaterEqual(next_fetch, before + archive.REFRESH_SECONDS[kind])
        self.assertEqual(api.get_mood_playlists.call_count, 3)

        # A step that fails under the lock is rolled back before the lock is released; the error is still noted,
        # and the retry a minute later fetches the album again.
        broken = archive.frontier(self.con, 'album', 'MPREbroken', dict(title='Broken'))
        api.get_album.return_value = dict(title='Broken', tracks=[dict(videoId='Broken00001', title='Lost')])
        self.due_only(broken)
        with patch.object(archive.catalog, 'capture_youtube_detail', side_effect=RuntimeError('detail failed')):
            collected, open_at_release = self.collect_noting_open_writes(api)
        self.assertFalse(collected)
        self.assertNotIn(True, open_at_release)
        self.assertEqual(self.con.execute('select error from recommendation_frontier where source_id=?',
                                          (broken,)).fetchone()[0], 'RuntimeError')
        self.assertIsNone(self.con.execute("select 1 from recommendation_audio where videoId='Broken00001'").fetchone())

        # A Moods category that fails on the network keeps the categories already ingested.
        self.con.execute("delete from recommendation_frontier where source_key like 'PLmood%'")
        self.con.commit()
        api.get_mood_playlists.side_effect = [[dict(playlistId='PLmoodkept', title='Kept')], OSError('offline')]
        self.due_only(roots['moods'])
        collected, open_at_release = self.collect_noting_open_writes(api)
        self.assertFalse(collected)
        self.assertNotIn(True, open_at_release)
        self.assertEqual(self.con.execute("select source_key from recommendation_frontier "
                                          "where source_key like 'PLmood%'").fetchall(), [('PLmoodkept',)])
        self.assertEqual(self.con.execute('select error from recommendation_frontier where source_id=?',
                                          (roots['moods'],)).fetchone()[0], 'OSError')


class CollectorBesideListeningTests(unittest.TestCase):
    """Issue #85 as the listener meets it: a skip and a queue request arrive while Moods are being collected."""
    BUSY_SECONDS = 2.0   # the worker waits 120 s (music.db); a short wait keeps the failure on the old code quick

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='collector-', dir=CACHE))
        self.enterContext(patch.object(archive.music, 'DB', str(Path(directory) / 'music.sqlite')))
        self.enterContext(patch.object(archive.music, 'HERE', directory))
        self.enterContext(patch.object(archive.music, 'log'))
        self.enterContext(patch.object(player.feedback, 'submit'))
        with closing(archive.music.db()) as con:
            player._tables(con)
            player.local_audio.table(con)
            archive.ensure(con)
            con.execute('update recommendation_frontier set next_fetch=9999999999')
            con.execute("update recommendation_frontier set next_fetch=0 where kind='moods'")
            con.commit()
        real_db = archive.music.db

        def db():
            con = real_db()
            con.execute(f'pragma busy_timeout={int(self.BUSY_SECONDS * 1000)}')
            return con
        self.enterContext(patch.object(archive.music, 'db', db))

    def test_skip_and_queue_request_during_moods_collection_do_not_wait_out_the_busy_timeout(self):
        second = threading.Event()
        asked = []

        def mood_playlists(params):
            asked.append(params)
            if len(asked) == 2:
                second.set()
            time.sleep(.3)   # the network call between two categories
            return [dict(playlistId='PLmood' + params, title=params)]
        api = Mock()
        api.get_mood_categories.return_value = {'Moods': [dict(title=f'm{i}', params=f'p{i}') for i in range(4)]}
        api.get_mood_playlists.side_effect = mood_playlists
        collected = []

        def collect():
            with closing(archive.music.db()) as con:
                collected.append(archive.collect(con))
        calls = (('queue request', lambda: player.next_tracks(view=True, explore=True)),
                 ('skip', lambda: player.on_event(dict(kind='early', manual_switch=True, videoId='sc:1', queue_id=1,
                                                      dur=100, dwell=.5))))
        outcomes = {}
        with patch.object(archive.music, 'api', return_value=api):
            collector = threading.Thread(target=collect, daemon=True)
            collector.start()
            self.assertTrue(second.wait(10))
            for name, call in calls:
                started = time.monotonic()
                try:
                    call()
                    error = None
                except sqlite3.OperationalError as failure:
                    error = str(failure)
                outcomes[name] = (error, time.monotonic() - started)
            collector.join(30)
        self.assertFalse(collector.is_alive())
        for name, (error, seconds) in outcomes.items():
            with self.subTest(name):
                self.assertIsNone(error)
                self.assertLess(seconds, self.BUSY_SECONDS / 2)
        self.assertEqual(collected, [True])
        with closing(sqlite3.connect(archive.music.DB)) as con:
            self.assertEqual(con.execute("select count(*) from recommendation_frontier "
                                         "where source_key like 'PLmood%'").fetchone()[0], 4)
            self.assertIsNone(con.execute("select error from recommendation_frontier where kind='moods'").fetchone()[0])
            self.assertEqual(con.execute("select count(*) from queue_transitions").fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
