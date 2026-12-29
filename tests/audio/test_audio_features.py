from contextlib import redirect_stdout
import hashlib
import io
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

    def test_backfill_downloads_at_most_twice_the_workers_ahead_of_the_analysis(self):
        drive_audio.table(self.con)
        names = [f'{i:02d}.m4a' for i in range(30)]
        self.con.executemany('insert into drive_audio(videoId,name,file_id,size,sha256,duration,verified_at) '
                             'values(?,?,?,10,?,180,?)',
                             [(f'v{i:02d}', name, f'f{i}', 'sha', 1000 - i) for i, name in enumerate(names)])
        self.con.commit()
        lock, fetched, analysed, ahead = threading.Lock(), [], [], []
        def remote_bytes(name, file_id, size, sha256):  # a download that is much faster than the analysis
            with lock:
                fetched.append(name)
            if name == '05.m4a':
                raise ConnectionError('read failed')
            return name.encode()
        def analyze(data):
            time.sleep(.005)
            with lock:
                analysed.append(data.decode())
                # downloads started beyond this recording, which is the (index+1)-th the analysis takes
                ahead.append(len(fetched) - names.index(data.decode()) - 1)
            return fake_row()
        with patch.object(drive_audio, 'remote_bytes', side_effect=remote_bytes), \
             patch.object(audio_features, 'analyze', side_effect=analyze), patch.object(music, 'log'), \
             redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=2)
        self.assertLessEqual(max(ahead), 4)
        self.assertEqual(analysed, [n for n in names if n != '05.m4a'])  # newest first, the failed read skipped
        self.assertEqual(len(audio_features.load(self.con, [f'v{i:02d}' for i in range(30)])), 29)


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
