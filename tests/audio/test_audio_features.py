from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import queue
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

import audio_features
import drive_audio
import local_audio
import music
import voice_audio
from tests.paths import ROOT


def fake_row(seed=1.0):
    return {'panns_whole': np.full(527, .1 * seed), 'panns_first30': np.full(527, .2),
            'panns_emb': np.full(2048, .3), 'clap_whole': np.full(512, .04), 'clap_first30': np.full(512, .05),
            'duration_s': 180.0, 'device': 'cpu'}


class AudioFeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='features-test-', dir=ROOT / 'cache')
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        for key, value in {'HERE': str(self.home), 'DB': str(self.home / 'cache/music.sqlite')}.items():
            p = patch.object(music, key, value); p.start(); self.addCleanup(p.stop)
        self.con = music.db(); self.addCleanup(self.con.close)
        state = patch.dict(audio_features._state, {'disabled': None, 'done': 0, 'dropped': 0, 'failed': 0})
        state.start(); self.addCleanup(state.stop)
        jobs = patch.object(audio_features, '_jobs', queue.Queue(maxsize=2)); jobs.start(); self.addCleanup(jobs.stop)
        start = patch.object(audio_features, '_start'); start.start(); self.addCleanup(start.stop)

    def test_stored_row_round_trips_as_float_vectors(self):
        audio_features.store(self.con, 'abc', fake_row())
        got = audio_features.load(self.con, ['abc', 'missing'])
        self.assertEqual(set(got), {'abc'})
        self.assertEqual(got['abc']['panns_whole'].shape, (527,))
        self.assertEqual(got['abc']['clap_first30'].shape, (512,))
        self.assertAlmostEqual(float(got['abc']['panns_emb'][0]), .3, places=3)
        self.assertTrue(audio_features.has(self.con, 'abc'))

    def test_submit_never_blocks_and_counts_dropped_work(self):
        self.assertTrue(audio_features.submit('a', b'x'))
        self.assertTrue(audio_features.submit('b', b'x'))
        self.assertFalse(audio_features.submit('c', b'x'))  # queue full: dropped, caller not delayed
        self.assertEqual(audio_features.status()['dropped'], 1)

    def test_excerpts_empty_audio_and_disabled_module_are_not_queued(self):
        self.assertFalse(audio_features.submit('tt:1', b'x'))
        self.assertFalse(audio_features.submit('a', b''))
        audio_features._state['disabled'] = 'ModuleNotFoundError'
        self.assertFalse(audio_features.submit('a', b'x'))
        self.assertEqual(audio_features._jobs.qsize(), 0)

    def test_missing_models_disable_analysis_without_raising(self):
        with patch.dict('sys.modules', {'torch': None}), patch.object(audio_features, '_models', {}), \
             patch.object(music, 'log'):
            self.assertIsNone(audio_features.analyze(b'data'))
        self.assertTrue(audio_features._state['disabled'])

    def test_windows_pad_the_tail_and_cut_the_first_30_seconds(self):
        rate = 100
        samples = np.ones(25 * 10 * rate // 10, dtype=np.float32)  # 25 s
        self.assertEqual(audio_features.windows(samples, rate).shape, (3, 10 * rate))
        self.assertEqual(audio_features.windows(np.ones(80 * rate, dtype=np.float32), rate, 30).shape, (3, 10 * rate))
        self.assertEqual(audio_features.windows(np.zeros(0, dtype=np.float32), rate).shape, (1, 10 * rate))

    def test_worker_thread_stores_each_recording_once(self):
        calls = []
        audio_features._jobs.put(('abc', b'one'))
        audio_features._jobs.put(('abc', b'two'))
        def analyze(data):
            calls.append(data)
            return fake_row()
        stop = Mock(side_effect=[None, StopIteration])
        with patch.object(audio_features, 'analyze', side_effect=analyze), \
             patch.object(audio_features._jobs, 'task_done', side_effect=stop):
            with self.assertRaises(StopIteration):
                audio_features._run()
        self.assertEqual(calls, [b'one'])
        self.assertTrue(audio_features.has(self.con, 'abc'))

    def archive(self, count, size=10):
        drive_audio.table(self.con)
        names = [f'{i:02d}.m4a' for i in range(count)]
        self.con.executemany('insert into drive_audio(videoId,name,file_id,size,sha256,duration,verified_at) '
                             'values(?,?,?,?,?,180,?)',
                             [(f'v{i:02d}', name, f'f{i}', size, 'sha', 1000 - i) for i, name in enumerate(names)])
        self.con.commit()
        return names

    def models(self, panns=True):
        """Loaded models without torch: prepare() and embed() are patched by each test."""
        models = patch.dict(audio_features._models, {'device': 'cpu', 'processor': object(),
                                                     'panns': object() if panns else None})
        models.start(); self.addCleanup(models.stop)

    def test_backfill_downloads_at_most_twice_the_workers_ahead_of_the_models(self):
        names = self.archive(30)
        self.models()
        lock, fetched, analysed, ahead = threading.Lock(), [], [], []
        def remote_bytes(name, file_id, size, sha256):  # a download that is much faster than the analysis
            with lock:
                fetched.append(name)
            if name == '05.m4a':
                raise ConnectionError('read failed')
            return name.encode()
        def embed(prepared):
            time.sleep(.005)
            name = prepared['name']
            with lock:
                analysed.append(name)
                # downloads started beyond this recording, which is the (index+1)-th the models take
                ahead.append(len(fetched) - names.index(name) - 1)
            return fake_row()
        progress = self.home / 'progress.json'
        with patch.object(drive_audio, 'remote_bytes', side_effect=remote_bytes), \
             patch.object(audio_features, 'prepare', side_effect=lambda data, processor, panns: {'name': data.decode()}), \
             patch.object(audio_features, 'embed', side_effect=lambda prepared, batch: embed(prepared)), \
             patch.object(music, 'log'), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=2, processes=0, progress=progress)
        self.assertLessEqual(max(ahead), 4)
        self.assertEqual(analysed, [n for n in names if n != '05.m4a'])  # newest first, the failed read skipped
        self.assertEqual(len(audio_features.load(self.con, [f'v{i:02d}' for i in range(30)])), 29)
        report = json.loads(progress.read_text(encoding='utf-8'))
        self.assertEqual((report['total'], report['done'], report['failed']), (30, 29, 1))
        self.assertIn('finished', report)

    def test_backfill_resumes_without_measuring_stored_recordings_again(self):
        self.archive(5)
        self.models()
        audio_features.store(self.con, 'v01', fake_row())
        audio_features.store(self.con, 'v03', fake_row())
        seen = []
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: name.encode()), \
             patch.object(audio_features, 'prepare', side_effect=lambda data, processor, panns: seen.append(data) or {}), \
             patch.object(audio_features, 'embed', return_value=fake_row()), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0)
        self.assertEqual(seen, [b'00.m4a', b'02.m4a', b'04.m4a'])

    def test_backfill_measures_played_then_pool_tracks_first(self):
        self.archive(6)
        self.models()
        self.con.execute('create table if not exists plays(id integer primary key, videoId text)')
        self.con.execute('create table if not exists pool(videoId text primary key)')
        self.con.executemany('insert into plays(videoId) values(?)', [('v04',), ('v04',), ('v02',)])
        self.con.executemany('insert or ignore into pool(videoId) values(?)', [('v05',), ('v02',)])
        self.con.commit()
        seen = []
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: name.encode()), \
             patch.object(audio_features, 'prepare', side_effect=lambda data, processor, panns: seen.append(data) or {}), \
             patch.object(audio_features, 'embed', return_value=fake_row()), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0)
        # played (newest first), then the pool, then the rest newest first
        self.assertEqual(seen, [b'02.m4a', b'04.m4a', b'05.m4a', b'00.m4a', b'01.m4a', b'03.m4a'])

    def test_tracks_wanted_during_the_run_are_measured_next(self):
        # The owner, 2027-01-01, #476: tracks played an hour into the run waited at the end of the order.
        self.archive(6)
        self.models()
        calls = []

        def wanted(con):
            calls.append(1)
            if len(calls) == 1:
                return []
            drive_audio.table(con)
            con.execute("insert or ignore into drive_audio(videoId,name,file_id,size,sha256,duration,verified_at) "
                        "values('v99','99.m4a','f99',10,'sha',180,1)")   # archived after the start
            return ['v05', 'v99', 'v00', 'unknown']
        seen = []
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: name.encode()), \
             patch.object(audio_features, 'prepare', side_effect=lambda data, processor, panns: seen.append(data) or {}), \
             patch.object(audio_features, 'embed', return_value=fake_row()), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0, wanted=wanted, refresh_s=0)
        self.assertEqual(seen, [b'00.m4a', b'05.m4a', b'99.m4a', b'01.m4a', b'02.m4a', b'03.m4a', b'04.m4a'])

    def test_a_wanted_track_archived_later_is_measured_once_it_is_there(self):
        self.archive(3)
        self.models()
        calls = []

        def wanted(con):
            calls.append(1)
            if len(calls) == 3:   # archived between two refreshes, after a refresh that did not find it
                drive_audio.table(con)
                con.execute("insert into drive_audio(videoId,name,file_id,size,sha256,duration,verified_at) "
                            "values('v99','99.m4a','f99',10,'sha',180,1)")
            return ['v99']
        seen = []
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: name.encode()), \
             patch.object(audio_features, 'prepare', side_effect=lambda data, processor, panns: seen.append(data) or {}), \
             patch.object(audio_features, 'embed', return_value=fake_row()), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0, wanted=wanted, refresh_s=0)
        self.assertEqual(seen, [b'00.m4a', b'01.m4a', b'99.m4a', b'02.m4a'])

    def test_the_start_up_order_reads_plays_and_pool_once(self):
        drive_audio.table(self.con)
        audio_features.ensure(self.con)
        self.con.execute('create table if not exists plays(id integer primary key, videoId text)')
        self.con.execute('create table if not exists pool(videoId text primary key)')
        plan = {r[0]: r for r in self.con.execute('explain query plan ' + audio_features._order_sql(self.con),
                                                  (audio_features.RECIPE,))}
        reads = [step for step in plan.values() if 'SCAN plays' in step[3]]
        self.assertTrue(reads, plan)
        # read once into a list, not in a subquery run again for every recording
        self.assertTrue(all(plan[step[1]][3].startswith('LIST SUBQUERY') for step in reads), plan)

    def test_a_failing_wanted_list_leaves_the_order_as_it_was(self):
        self.archive(3)
        self.models()
        seen = []
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: name.encode()), \
             patch.object(audio_features, 'prepare', side_effect=lambda data, processor, panns: seen.append(data) or {}), \
             patch.object(audio_features, 'embed', return_value=fake_row()), patch.object(music, 'log'), \
             redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0, wanted=lambda con: 1 / 0, refresh_s=0)
        self.assertEqual(seen, [b'00.m4a', b'01.m4a', b'02.m4a'])

    def test_wanted_now_names_the_latest_plays_the_queue_and_the_offered_options(self):
        self.con.execute('create table if not exists plays(id integer primary key, videoId text)')
        self.con.executemany('insert into plays(videoId) values(?)', [('old',), ('new',)])
        self.con.execute('create table if not exists play_queue(id integer primary key, videoId text)')
        self.con.execute("insert into play_queue(videoId) values('queued')")
        self.con.commit()
        self.assertEqual(audio_features.wanted_now(self.con), ['new', 'old', 'queued'])
        options = Path(music.DB).parent / 'last-options.json'
        options.write_text(json.dumps({'at': 1, 'answer': {'tracks': [{'videoId': 'next'}],
                                                           'exploration': [{'videoId': 'option'}],
                                                           'spare': [{'videoId': 'spare'}]}}), encoding='utf-8')
        self.assertEqual(audio_features.wanted_now(self.con), ['new', 'old', 'queued', 'next', 'option', 'spare'])

    def test_clap_only_rows_are_measured_again_once_panns_is_there(self):
        self.archive(3)
        audio_features.store(self.con, 'v00', fake_row())
        audio_features.store(self.con, 'v01', dict(fake_row(), panns_whole=None, panns_first30=None, panns_emb=None))
        for panns, expected in ((False, [b'02.m4a']), (True, [b'01.m4a', b'02.m4a'])):
            self.models(panns=panns)
            seen = []
            with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: name.encode()), \
                 patch.object(audio_features, 'prepare', side_effect=lambda data, processor, p: seen.append(data) or {}), \
                 patch.object(audio_features, 'embed', return_value=None), \
                 patch.object(audio_features, 'store'), redirect_stdout(io.StringIO()):
                audio_features.backfill(workers=1, processes=0, require_panns=panns)
            self.assertEqual(seen, expected)

    def test_a_reader_holding_the_progress_file_does_not_stop_the_backfill(self):
        path = self.home / 'progress.json'
        with patch.object(audio_features.os, 'replace', side_effect=PermissionError(5, 'in use')):
            audio_features._write_progress(path, {'done': 1})  # skipped, no exception
        audio_features._write_progress(path, {'done': 2})
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'done': 2})

    def test_lost_cpu_processes_stop_the_backfill_cleanly(self):
        from concurrent.futures.process import BrokenProcessPool
        self.archive(5)
        self.models()
        progress = self.home / 'progress.json'
        out = io.StringIO()
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: name.encode()), \
             patch.object(audio_features, 'prepare', side_effect=BrokenProcessPool('child died')), \
             patch.object(music, 'log'), redirect_stdout(out):
            audio_features.backfill(workers=1, processes=0, progress=progress)
        self.assertIn('stopped: 1 recordings failed in a row (BrokenProcessPool)', out.getvalue())
        report = json.loads(progress.read_text(encoding='utf-8'))
        self.assertIn('finished', report)
        self.assertIn('BrokenProcessPool', report['stopped'])

    def test_clap_batches_cover_every_window(self):
        calls = []
        class Model:
            def get_audio_features(self, input_features):
                calls.append(len(input_features))
                return input_features.reshape(len(input_features), -1)[:, :4] + 1
        fake_torch = SimpleNamespace(from_numpy=lambda a: FakeTensor(a), no_grad=lambda: contextlib_null())
        with patch.dict(audio_features._models, {'torch': fake_torch, 'device': 'cpu', 'clap': Model()}):
            got = audio_features._clap_from_inputs({'input_features': np.arange(70 * 4, dtype=np.float32).reshape(70, 4)}, 32)
        self.assertEqual(calls, [32, 32, 6])
        self.assertEqual(got.shape, (70, 4))
        self.assertTrue(np.allclose(np.linalg.norm(got, axis=1), 1, atol=1e-5))

    def test_backfill_stops_when_recordings_keep_failing(self):
        self.archive(80)
        self.models()
        out = io.StringIO()
        with patch.object(drive_audio, 'remote_bytes', side_effect=ConnectionError('login gone')) as read, \
             patch.object(audio_features, 'embed') as embed, patch.object(music, 'log'), redirect_stdout(out):
            audio_features.backfill(workers=1, processes=0)
        embed.assert_not_called()
        self.assertIn(f'stopped: {audio_features.FAILED_IN_A_ROW} recordings failed in a row', out.getvalue())
        self.assertLess(read.call_count, 80)

    def test_backfill_without_panns_checkpoint_needs_explicit_clap_only(self):
        self.archive(1)
        with patch.object(audio_features, '_models', {}), patch.object(audio_features, '_panns_path', return_value=None), \
             patch.object(voice_audio, '_tagger', None), patch.object(music, 'log'), \
             patch.dict('sys.modules', {'torch': SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)),
                                        'transformers': SimpleNamespace(ClapModel=FakeClap, ClapProcessor=FakeClap)}):
            with redirect_stdout(io.StringIO()) as out:
                audio_features.backfill(workers=1, processes=0)
            self.assertIn('PANNs checkpoint', out.getvalue())
            audio_features._state['disabled'] = None
            self.assertTrue(audio_features._load_models(require_panns=False))
            self.assertIsNone(audio_features._models['panns'])
            self.assertFalse(audio_features._load_models())  # the player's own path still needs both

    def test_clap_only_row_leaves_panns_columns_empty(self):
        self.models(panns=False)
        prepared = {'clap': {'input_features': np.zeros((4, 1, 2, 2), np.float32)}, 'panns': None, 'duration_s': 35.0}
        clap = np.eye(4, 512, dtype=np.float32)
        with patch.object(audio_features, '_clap_from_inputs', return_value=clap):
            row = audio_features.embed(prepared)
        audio_features.store(self.con, 'abc', row)
        got = audio_features.load(self.con, ['abc'])['abc']
        self.assertEqual(set(got), {'clap_whole', 'clap_first30'})
        self.assertAlmostEqual(float(np.linalg.norm(got['clap_whole'])), 1.0, places=2)


class FakeTensor:
    def __init__(self, a):
        self.a = a

    def __len__(self):
        return len(self.a)

    def to(self, device):
        return self

    def reshape(self, *shape):
        return FakeTensor(self.a.reshape(*shape))

    def __getitem__(self, key):
        return FakeTensor(self.a[key])

    def __add__(self, other):
        return FakeTensor(self.a + other)

    def float(self):
        return self

    def cpu(self):
        return self

    def numpy(self):
        return self.a


def contextlib_null():
    from contextlib import nullcontext
    return nullcontext()


class FakeClap:
    @classmethod
    def from_pretrained(cls, *a, **k):
        return cls()

    def to(self, device):
        return self

    def eval(self):
        return self


class DownloadWorkerHandsAudioToFeatures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='features-worker-', dir=ROOT / 'cache')
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        for key, value in {'HERE': str(self.home), 'DB': str(self.home / 'cache/music.sqlite')}.items():
            p = patch.object(music, key, value); p.start(); self.addCleanup(p.stop)
        self.con = music.db(); self.addCleanup(self.con.close)
        local_audio.table(self.con)

    def test_prepared_file_is_submitted_before_it_becomes_ready(self):
        data = bytes(range(256)) * 8
        staging = self.home / 'cache/audio/new/audio.m4a'
        staging.parent.mkdir(parents=True)
        staging.write_bytes(data)
        vid = 'abcdefghijk'
        track = dict(videoId=vid, title='New', artists='Fixture')
        self.con.execute("insert into local_audio(videoId,state,title,artists) values(?,'downloading',?,?)",
                         (vid, 'New', 'Fixture'))
        self.con.commit()
        jobs = SimpleNamespace(get=Mock(side_effect=[track, StopIteration]), task_done=Mock())
        seen = []
        def submit(v, payload):
            state = self.con.execute('select state from local_audio where videoId=?', (v,)).fetchone()[0]
            seen.append((v, hashlib.sha256(payload).hexdigest(), state))
            return True
        with patch.object(local_audio, '_jobs', jobs), patch.object(local_audio, '_pending', {vid}), \
             patch.object(local_audio, '_progress', {}), patch.object(local_audio, 'audio_sources', return_value=['url']), \
             patch.object(local_audio, '_download_first', return_value=(staging, dict(duration=100), 'url')), \
             patch.object(local_audio.intro, 'analyze_full', return_value=(None, [], None)), \
             patch.object(local_audio.intro, 'cache'), patch.object(local_audio.drive_audio, 'primary', return_value=False), \
             patch.object(audio_features, 'submit', side_effect=submit), patch.object(music, 'log'):
            with self.assertRaises(StopIteration):
                local_audio._work()
        self.assertEqual(seen, [(vid, hashlib.sha256(data).hexdigest(), 'downloading')])
        self.assertEqual(self.con.execute('select state from local_audio where videoId=?', (vid,)).fetchone()[0], 'ready')


if __name__ == '__main__':
    unittest.main()
