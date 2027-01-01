"""The snippet store (#543): cutting a recording's moments into one small file, and the backfill that fills it."""
from contextlib import redirect_stdout
import hashlib
import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import audio_features
import drive_audio
import moments
import music
import snippets
from moments import eval as moments_eval

FFMPEG = shutil.which('ffmpeg')


def has_libopus():
    if not FFMPEG:
        return False
    out = subprocess.run([FFMPEG, '-hide_banner', '-encoders'], capture_output=True, text=True).stdout
    return 'libopus' in out


def wav(samples, rate):
    """A mono 16-bit WAV of float samples: a recording's bytes for ffmpeg."""
    import wave
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes())
    return buf.getvalue()


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name, 'snippets.sqlite')

    def test_store_get_have_and_count(self):
        con = snippets.connect(self.path)
        parts = [dict(kind='head', at_s=0.5, from_s=0.0), dict(kind='moment1', at_s=60.0, from_s=3.0)]
        snippets.store(con, 'v1', 'r1', b'opus', parts)
        snippets.store(con, 'v2', 'r0', b'old', parts[:1])
        self.assertEqual(snippets.get(con, 'v1'), (b'opus', parts))
        self.assertIsNone(snippets.get(con, 'v2', 'r1'))
        self.assertEqual(snippets.have(con, 'r1'), {'v1'})
        self.assertEqual(snippets.count(con), (2, 7))
        con.close()
        reader = snippets.connect(self.path, readonly=True)
        self.assertEqual(snippets.get(reader, 'v1', 'r1')[1], parts)
        with self.assertRaises(Exception):
            snippets.store(reader, 'v3', 'r1', b'x', [])
        reader.close()

    def test_recipe_names_the_finder_and_the_format(self):
        self.assertEqual(snippets.recipe('moments:v9'), f'moments:v9+{snippets.FORMAT}')
        self.assertIn(moments.VERSION, audio_features.SNIPPET_RECIPE)

    def test_no_parts_no_file(self):
        self.assertEqual(snippets.cut(b'x', [], 'ffmpeg'), (None, []))
        self.assertEqual(snippets.cut(b'x', [('moment1', 99.8)], 'ffmpeg', duration_s=100), (None, []))

    def test_cut_asks_ffmpeg_for_each_part_in_order(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            Path(cmd[-1]).write_bytes(b'webm')
            return subprocess.CompletedProcess(cmd, 0)
        with patch.object(snippets.subprocess, 'run', side_effect=run):
            blob, parts = snippets.cut(b'audio', [('head', 0.25), ('moment1', 61.5), ('moment2', 30.0)], 'ff', 200)
        self.assertEqual(blob, b'webm')
        self.assertEqual([p['from_s'] for p in parts], [0.0, 3.0, 6.0])
        self.assertEqual([p['at_s'] for p in parts], [0.25, 61.5, 30.0])
        graph = calls[0][calls[0].index('-filter_complex') + 1]
        self.assertLess(graph.index('start=0.250'), graph.index('start=61.500'))
        self.assertLess(graph.index('start=61.500'), graph.index('start=30.000'))
        self.assertIn('concat=n=3', graph)
        self.assertIn('libopus', calls[0])

    def test_a_part_cut_short_by_the_end_moves_the_next_ones_up(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            Path(cmd[-1]).write_bytes(b'webm')
            return subprocess.CompletedProcess(cmd, 0)
        with patch.object(snippets.subprocess, 'run', side_effect=run):
            _, parts = snippets.cut(b'audio', [('head', 0.0), ('late', 99.0), ('after', 5.0)], 'ff', 100.0)
        self.assertEqual([p['from_s'] for p in parts], [0.0, 3.0, 4.0])
        graph = calls[0][calls[0].index('-filter_complex') + 1]
        self.assertIn('duration=1.000', graph)
        self.assertIn('afade=t=out:st=0.980', graph)

    @unittest.skipUnless(has_libopus(), 'needs ffmpeg with libopus')
    def test_preflight_passes_with_a_working_ffmpeg(self):
        self.assertIsNone(snippets.preflight(FFMPEG))

    def test_preflight_names_what_is_missing(self):
        self.assertIn('FileNotFoundError', snippets.preflight('/no/such/ffmpeg'))

    @unittest.skipUnless(has_libopus(), 'needs ffmpeg with libopus')
    def test_a_real_snippet_plays_its_parts_one_after_another(self):
        x, where = moments_eval.song('ACBC', seed=1, silence_s=1.0)
        data = wav(x, moments.RATE)
        blob, parts = audio_features.snippet(data, FFMPEG)
        self.assertTrue(blob.startswith(b'\x1a\x45\xdf\xa3'))          # WebM (EBML)
        self.assertLess(len(blob), 130_000)                             # 9 s at about 12 KB a second
        self.assertEqual([p['kind'] for p in parts], ['head', 'moment1', 'moment2'])
        self.assertAlmostEqual(parts[0]['at_s'], 1.0, delta=.3)
        self.assertIn('repeats', parts[1]['sources'])
        probe = subprocess.run([FFMPEG, '-v', 'error', '-i', 'pipe:0', '-f', 'null', '-'], input=blob,
                               capture_output=True)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        decoded = moments.decode(blob, FFMPEG)
        self.assertAlmostEqual(len(decoded) / moments.RATE, 3 * snippets.SNIPPET_S, delta=.15)


class MomentsTest(unittest.TestCase):
    """#556: the options carry each recording's signature moments, which the skip wind lands on."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name, 'snippets.sqlite')
        con = snippets.connect(self.path)
        snippets.store(con, 'v1', 'r1', b'opus', [dict(kind='head', at_s=0.5, from_s=0.0),
                                                  dict(kind='moment2', at_s=120.25, from_s=6.0),
                                                  dict(kind='moment1', at_s=60.0, from_s=3.0)])
        snippets.store(con, 'v2', 'r1', b'opus', [dict(kind='head', at_s=0.0, from_s=0.0)])
        snippets.store(con, 'v3', 'r1', b'opus', [dict(kind='moment1', at_s='x'), 'junk'])
        snippets.store(con, 'v4', 'r1', b'opus', [dict(kind='moment1', at_s=float('nan'), from_s=0),
                                                  dict(kind='moment2', at_s=True, from_s=3),
                                                  dict(kind='moment3', at_s=30, from_s=6), dict(kind='moment4', at_s=40),
                                                  dict(kind='moment5', at_s=10 ** 400, from_s=9)])
        con.execute("insert into snippet(videoId, recipe, parts, data) values('v5', 'r1', '{not json', x'00')")
        con.commit()
        con.close()

    def test_moments_of_the_recordings_that_have_them_in_order_without_the_head(self):
        con = snippets.connect(self.path, readonly=True)
        self.addCleanup(con.close)
        self.assertEqual(snippets.moments(con, ['v1', 'v2', 'v3', 'v4', 'v5', 'missing', 'v1']),
                         {'v1': [60.0, 120.25], 'v4': [30.0]}, 'no NaN or bool; a broken row costs only itself')

    def test_parts_say_where_each_part_lies_in_the_recording_and_in_the_snippet(self):
        con = snippets.connect(self.path, readonly=True)
        self.addCleanup(con.close)
        found = snippets.parts(con, ['v1', 'v2', 'v4', 'v5'])
        self.assertEqual(found['v1'], [dict(kind='head', at_s=0.5, from_s=0.0), dict(kind='moment1', at_s=60.0, from_s=3.0),
                                       dict(kind='moment2', at_s=120.25, from_s=6.0)], 'in the order of the file')
        self.assertEqual(found['v4'], [dict(kind='moment3', at_s=30.0, from_s=6.0)], 'a part without both times is left out')
        self.assertNotIn('v5', found)

    def test_the_worker_serves_a_snippet_with_ranges_and_404_without_one(self):
        import server

        class Handler:
            def __init__(self, headers=None):
                self.headers, self.wfile, self.status, self.sent = headers or {}, io.BytesIO(), None, {}

            def send_response(self, code):
                self.status = code

            def send_header(self, name, value):
                self.sent[name] = value

            def end_headers(self):
                pass

            def _send(self, code, body, ctype='application/json', headers=()):
                self.status, self.body = code, body

        with patch.object(server.player_paths, 'SNIPPETS', str(self.path)), \
                patch.object(snippets.player_paths, 'SNIPPETS', str(self.path)):
            whole = Handler()
            server.get_snippet(whole, {'v': ['v1']})
            self.assertEqual((whole.status, whole.wfile.getvalue()), (200, b'opus'))
            part = Handler({'Range': 'bytes=1-2'})
            server.get_snippet(part, {'v': ['v1']})
            self.assertEqual((part.status, part.wfile.getvalue()), (206, b'pu'))
            for qs in ({'v': ['missing']}, {}):
                none = Handler()
                server.get_snippet(none, qs)
                self.assertEqual(none.status, 404)
        with patch.object(server.player_paths, 'SNIPPETS', str(Path(self.folder.name, 'none.sqlite'))):
            absent = Handler()
            server.get_snippet(absent, {'v': ['v1']})
            self.assertEqual(absent.status, 404, 'no store: 404 at once, the page streams as before')

    def test_the_options_carry_them_and_a_missing_store_gives_none(self):
        import player
        with patch.object(player.player_paths, 'SNIPPETS', str(self.path)), \
                patch.object(snippets.player_paths, 'SNIPPETS', str(self.path)):
            self.assertEqual(player._moments([{'videoId': 'v1'}, {'videoId': 'v2'}]), {'v1': [60.0, 120.25]})
        with patch.object(player.player_paths, 'SNIPPETS', str(Path(self.folder.name, 'none.sqlite'))):
            self.assertEqual(player._moments([{'videoId': 'v1'}]), {})
        with patch.object(player.player_paths, 'SNIPPETS', str(self.path)), \
                patch.object(player.snippets, 'connect', side_effect=OSError('locked')):
            self.assertEqual(player._moments([{'videoId': 'v1'}]), {}, 'a broken store gives none')

    def test_a_locked_store_is_skipped_at_once(self):
        import sqlite3
        import time
        import player
        holder = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(holder.close)
        holder.execute('pragma locking_mode=exclusive')
        holder.execute('begin exclusive')
        holder.execute("update snippet set created=1 where videoId='v1'")
        began = time.monotonic()
        with patch.object(player.player_paths, 'SNIPPETS', str(self.path)):
            found = player._moments([{'videoId': 'v1'}])
        self.assertLess(time.monotonic() - began, 1.5, 'a skip never waits for the snippet store')
        self.assertEqual(found, {})


class BackfillTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        home = Path(self.folder.name)
        for name, value in (('DB', str(home / 'music.sqlite')), ('HERE', str(home))):
            p = patch.object(music, name, value)
            p.start(); self.addCleanup(p.stop)
        disk = patch.object(drive_audio, 'DISK', home / 'disk')
        disk.start(); self.addCleanup(disk.stop)
        (home / 'disk').mkdir()
        self.snip_path = home / 'snippets.sqlite'
        self.con = music.db()
        self.addCleanup(self.con.close)
        drive_audio.table(self.con)
        self.data = {}
        rows = []
        for i in range(4):
            data = f'recording {i}'.encode()
            sha = hashlib.sha256(data).hexdigest()
            self.data[f'v{i}'] = data
            rows.append((f'v{i}', f'{i}.webm', f'f{i}', len(data), sha, 180, 1000 - i))
        self.con.executemany('insert into drive_audio(videoId,name,file_id,size,sha256,duration,verified_at) '
                             'values(?,?,?,?,?,?,?)', rows)
        self.con.commit()
        self.cut = []
        ready = patch.object(snippets, 'preflight', return_value=None)   # no ffmpeg needed: snippet() is patched
        ready.start(); self.addCleanup(ready.stop)

    def snippet(self, data):
        self.cut.append(data)
        return b'snip:' + data, [dict(kind='head', at_s=0, from_s=0)]

    def test_snippets_only_cuts_the_recordings_without_one_and_prefers_the_disk_copy(self):
        con = snippets.connect(self.snip_path)
        snippets.store(con, 'v1', audio_features.SNIPPET_RECIPE, b'kept', [])
        snippets.store(con, 'v2', 'an older recipe', b'old', [])
        con.close()
        sha0 = hashlib.sha256(self.data['v0']).hexdigest()
        (drive_audio.DISK / f'{sha0}.webm').write_bytes(self.data['v0'])
        downloads = []

        def remote(name, file_id, size, sha):
            downloads.append(name)
            return self.data[f'v{name[0]}']
        with patch.object(drive_audio, 'remote_bytes', side_effect=remote), \
                patch.object(audio_features, 'snippet', side_effect=self.snippet), \
                patch.object(audio_features, '_load_models', side_effect=AssertionError('no models')), \
                patch.object(music, 'log'), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0, snippets_only=True, snippets_path=self.snip_path,
                                    wanted=lambda con: [])
        self.assertEqual(sorted(self.cut), sorted([self.data['v0'], self.data['v2'], self.data['v3']]))
        self.assertEqual(sorted(downloads), ['2.webm', '3.webm'])      # v0 came from the disk cache
        con = snippets.connect(self.snip_path)
        self.assertEqual(snippets.get(con, 'v1')[0], b'kept')
        self.assertEqual(snippets.get(con, 'v2', audio_features.SNIPPET_RECIPE)[0], b'snip:' + self.data['v2'])
        self.assertEqual(snippets.have(con, audio_features.SNIPPET_RECIPE), {'v0', 'v1', 'v2', 'v3'})
        con.close()

    def test_a_damaged_disk_copy_is_downloaded_instead_and_left_alone(self):
        sha0 = hashlib.sha256(self.data['v0']).hexdigest()
        bad = drive_audio.DISK / f'{sha0}.webm'
        bad.write_bytes(b'x' * len(self.data['v0']))
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: self.data[f'v{name[0]}']), \
                patch.object(audio_features, 'snippet', side_effect=self.snippet), \
                patch.object(music, 'log'), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0, snippets_only=True, snippets_path=self.snip_path,
                                    wanted=lambda con: [])
        self.assertIn(self.data['v0'], self.cut)
        self.assertTrue(bad.exists())                                   # the player's cache is not ours to clean

    def test_a_snippet_that_fails_is_skipped_and_the_run_goes_on(self):
        def snippet(data):
            if data == self.data['v1']:
                raise subprocess.CalledProcessError(1, 'ffmpeg')
            return self.snippet(data)
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: self.data[f'v{name[0]}']), \
                patch.object(audio_features, 'snippet', side_effect=snippet), \
                patch.object(music, 'log'), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0, snippets_only=True, snippets_path=self.snip_path,
                                    wanted=lambda con: [])
        con = snippets.connect(self.snip_path)
        self.assertEqual(snippets.have(con, audio_features.SNIPPET_RECIPE), {'v0', 'v2', 'v3'})
        con.close()

    def test_a_run_of_failed_snippets_stops_the_snippets_only_pass_and_says_why(self):
        logged = []
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: self.data[f'v{name[0]}']), \
                patch.object(audio_features, 'snippet', side_effect=subprocess.CalledProcessError(1, 'ffmpeg')), \
                patch.object(audio_features, 'FAILED_IN_A_ROW', 2), \
                patch.object(music, 'log', side_effect=lambda *a: logged.append(a)), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0, snippets_only=True, snippets_path=self.snip_path,
                                    wanted=lambda con: [])
        self.assertIn(('audio features: snippet failed', 'v0', 'CalledProcessError'), logged)
        self.assertEqual(sum(a[0] == 'audio features: snippet failed' for a in logged), 2)   # stopped after two

    def test_an_ffmpeg_that_cannot_cut_stops_the_pass_before_any_download(self):
        with patch.object(snippets, 'preflight', return_value='no libopus'), \
                patch.object(drive_audio, 'remote_bytes', side_effect=AssertionError('no download')), \
                patch.object(music, 'log'), redirect_stdout(io.StringIO()) as out:
            audio_features.backfill(workers=1, processes=0, snippets_only=True, snippets_path=self.snip_path,
                                    wanted=lambda con: [])
        self.assertIn('no libopus', out.getvalue())

    def features(self):
        models = patch.dict(audio_features._models, {'device': 'cpu', 'processor': object(), 'panns': object()})
        models.start(); self.addCleanup(models.stop)
        return dict(duration_s=180., device='cpu', **{c: np.ones(4, np.float32) for c in audio_features.COLUMNS})

    def test_the_features_go_on_when_snippets_keep_failing(self):
        row = self.features()
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: self.data[f'v{name[0]}']), \
                patch.object(audio_features, 'prepare', side_effect=lambda data, processor, panns: {}), \
                patch.object(audio_features, 'embed', return_value=row), \
                patch.object(audio_features, 'snippet',
                             side_effect=subprocess.CalledProcessError(1, 'ffmpeg')) as cut, \
                patch.object(audio_features, 'FAILED_IN_A_ROW', 2), \
                patch.object(music, 'log'), redirect_stdout(io.StringIO()) as out:
            audio_features.backfill(workers=1, processes=0, snippets_too=True, snippets_path=self.snip_path,
                                    wanted=lambda con: [])
        self.assertEqual(len(audio_features.load(self.con, list(self.data))), 4)   # every recording measured
        self.assertIn('snippets stopped', out.getvalue())
        self.assertLess(cut.call_count, 4)   # no more cutting once stopped (downloads ahead may still carry one)

    def test_a_broken_ffmpeg_leaves_the_features_backfill_without_snippets(self):
        row = self.features()
        with patch.object(snippets, 'preflight', return_value='no libopus'), \
                patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: self.data[f'v{name[0]}']), \
                patch.object(audio_features, 'prepare', side_effect=lambda data, processor, panns: {}), \
                patch.object(audio_features, 'embed', return_value=row), \
                patch.object(audio_features, 'snippet', side_effect=self.snippet), \
                patch.object(music, 'log'), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0, snippets_too=True, snippets_path=self.snip_path,
                                    wanted=lambda con: [])
        self.assertEqual(self.cut, [])
        self.assertEqual(len(audio_features.load(self.con, list(self.data))), 4)

    def test_the_features_backfill_cuts_snippets_from_the_same_download(self):
        models = patch.dict(audio_features._models, {'device': 'cpu', 'processor': object(), 'panns': object()})
        models.start(); self.addCleanup(models.stop)
        con = snippets.connect(self.snip_path)
        snippets.store(con, 'v3', audio_features.SNIPPET_RECIPE, b'kept', [])
        con.close()
        downloads = []

        def remote(name, *a):
            downloads.append(name)
            return self.data[f'v{name[0]}']
        row = dict(duration_s=180., device='cpu', **{c: np.ones(4, np.float32) for c in audio_features.COLUMNS})
        with patch.object(drive_audio, 'remote_bytes', side_effect=remote), \
                patch.object(audio_features, 'prepare', side_effect=lambda data, processor, panns: {}), \
                patch.object(audio_features, 'embed', return_value=row), \
                patch.object(audio_features, 'snippet', side_effect=self.snippet), \
                patch.object(music, 'log'), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0, snippets_too=True, snippets_path=self.snip_path,
                                    wanted=lambda con: [])
        self.assertEqual(sorted(downloads), ['0.webm', '1.webm', '2.webm', '3.webm'])   # one download each
        self.assertEqual(sorted(self.cut), sorted(self.data[v] for v in ('v0', 'v1', 'v2')))   # v3 had one
        self.assertEqual(len(audio_features.load(self.con, list(self.data))), 4)

    def test_without_the_flag_the_features_backfill_cuts_nothing(self):
        models = patch.dict(audio_features._models, {'device': 'cpu', 'processor': object(), 'panns': object()})
        models.start(); self.addCleanup(models.stop)
        row = dict(duration_s=180., device='cpu', **{c: np.ones(4, np.float32) for c in audio_features.COLUMNS})
        with patch.object(drive_audio, 'remote_bytes', side_effect=lambda name, *a: self.data[f'v{name[0]}']), \
                patch.object(audio_features, 'prepare', side_effect=lambda data, processor, panns: {}), \
                patch.object(audio_features, 'embed', return_value=row), \
                patch.object(audio_features, 'snippet', side_effect=self.snippet), \
                patch.object(music, 'log'), redirect_stdout(io.StringIO()):
            audio_features.backfill(workers=1, processes=0, snippets_path=self.snip_path, wanted=lambda con: [])
        self.assertEqual(self.cut, [])
        self.assertFalse(self.snip_path.exists())


if __name__ == '__main__':
    unittest.main()
