"""An audio Range request is answered with at most 1 MiB, so a paused preload frees its connection (issue #290).

The page prepares the current track, the queued ones and the offered options with preload='auto'. Each audio element
asks for `Range: bytes=0-`. When that answer was the whole rest of a long recording, Chromium stopped reading it
once it held about 3 MB and kept the request open for about 15 s. A browser has six connections to the worker and
two of them are always held by the page's long polls, so a few such answers made the next track's audio, its seek
and /api/next wait in the browser. A 1 MiB answer is smaller than what Chromium buffers ahead for a paused file, so
every answer is read to its end and frees its connection; the browser asks for the next range itself.

The real Handler runs on a free port against a synthetic database and a synthetic 5 MiB recording: once from the
Drive disk cache (the live path) and once as a local file. Nothing reaches the network.
"""
import hashlib
import http.client
import random
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import drive_audio
import local_audio
import music
import server
from tests.paths import CACHE

MiB = 1024 * 1024
SIZE = 5 * MiB + 12345          # not a multiple of the chunk, so the last answer is a short one
VID = 'sc:range-fixture'


class AudioRanges:
    """The checks both storage paths share. Subclasses put the recording where get_audio finds it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='audio-ranges-', dir=CACHE)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / 'cache').mkdir()
        for key, value in {'HERE': str(self.home), 'DB': str(self.home / 'cache' / 'music.sqlite')}.items():
            p = patch.object(music, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.data = random.Random(290).randbytes(SIZE)
        with closing(sqlite3.connect(music.DB)) as con:
            self.store(con)
        self.httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        # A short poll so shutdown() in the cleanup does not wait half a second per test.
        threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def get(self, range_header=None):
        """Status, headers and the whole body of one GET /api/audio, the way an audio element asks."""
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        try:
            conn.putrequest('GET', '/api/audio?v=sc%3Arange-fixture')
            if range_header:
                conn.putheader('Range', range_header)
            conn.endheaders()
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    def test_an_open_range_from_the_start_gets_one_mebibyte(self):
        status, headers, body = self.get('bytes=0-')
        self.assertEqual(status, 206)
        self.assertEqual(len(body), MiB)
        self.assertEqual(headers['Content-Length'], str(MiB))
        self.assertEqual(headers['Content-Range'], f'bytes 0-{MiB - 1}/{SIZE}')
        self.assertEqual(headers['Accept-Ranges'], 'bytes')
        self.assertEqual(body, self.data[:MiB])

    def test_following_open_ranges_reassemble_the_recording_exactly(self):
        parts, start, answers = [], 0, 0
        while start < SIZE:
            status, headers, body = self.get(f'bytes={start}-')
            answers += 1
            self.assertEqual(status, 206)
            self.assertLessEqual(len(body), MiB)
            first, last = map(int, headers['Content-Range'].removeprefix('bytes ').split('/')[0].split('-'))
            self.assertEqual((first, last + 1 - first), (start, len(body)))
            parts.append(body)
            start = last + 1
        self.assertEqual(answers, -(-SIZE // MiB))
        self.assertEqual(hashlib.sha256(b''.join(parts)).digest(), hashlib.sha256(self.data).digest())

    def test_a_seek_gets_one_mebibyte_from_where_it_asks(self):
        start = 3_000_000
        status, headers, body = self.get(f'bytes={start}-')
        self.assertEqual(status, 206)
        self.assertEqual(headers['Content-Range'], f'bytes {start}-{start + MiB - 1}/{SIZE}')
        self.assertEqual(body, self.data[start:start + MiB])

    def test_a_large_closed_range_is_capped_and_a_small_one_is_kept(self):
        status, headers, body = self.get(f'bytes=0-{2 * MiB - 1}')
        self.assertEqual((status, headers['Content-Range']), (206, f'bytes 0-{MiB - 1}/{SIZE}'))
        self.assertEqual(body, self.data[:MiB])
        status, headers, body = self.get('bytes=10-19')
        self.assertEqual((status, headers['Content-Range'], body), (206, f'bytes 10-19/{SIZE}', self.data[10:20]))
        status, headers, body = self.get('bytes=-500')
        self.assertEqual((status, headers['Content-Range']), (206, f'bytes {SIZE - 500}-{SIZE - 1}/{SIZE}'))
        self.assertEqual(body, self.data[-500:])

    def test_a_range_outside_the_recording_is_still_refused(self):
        status, headers, _ = self.get(f'bytes={SIZE}-')
        self.assertEqual((status, headers['Content-Range']), (416, f'bytes */{SIZE}'))

    def test_without_a_range_the_whole_recording_comes_in_one_answer(self):
        status, headers, body = self.get()
        self.assertEqual(status, 200)
        self.assertIsNone(headers['Content-Range'])
        self.assertEqual(headers['Content-Length'], str(SIZE))
        self.assertEqual(body, self.data)


class DriveRecordingRanges(AudioRanges, unittest.TestCase):
    """A Drive recording in the disk cache, served from RAM by drive_audio.serve (audio_storage is 'drive')."""

    def store(self, con):
        facts = dict(name='range-fixture.opus', file_id='synthetic-range', size=SIZE,
                     sha256=hashlib.sha256(self.data).hexdigest(), duration=330.0)
        for target, value in {'DISK': self.home / 'cache' / 'drive-audio',
                              'remote_bytes': self.no_drive}.items():
            p = patch.object(drive_audio, target, value)
            p.start()
            self.addCleanup(p.stop)
        # The loader is the (patched) remote_bytes, so RAM.get reads the disk copy first, as in the worker.
        p = patch.object(drive_audio, 'RAM', drive_audio.AudioRAM(loader=drive_audio.remote_bytes))
        p.start()
        self.addCleanup(p.stop)
        drive_audio.write_disk(facts, self.data)
        drive_audio.register_verified(con, VID, facts)
        con.execute('create table audio_storage(id integer primary key check(id=1), backend text not null)')
        con.execute("insert into audio_storage values(1,'drive')")
        con.commit()

    @staticmethod
    def no_drive(*args):
        raise AssertionError('the test must not ask Google Drive')


class LocalFileRanges(AudioRanges, unittest.TestCase):
    """A local recording, served by server.serve_local_file while Drive is not the primary storage."""

    def store(self, con):
        path = self.home / 'cache' / 'audio' / 'range-fixture' / 'audio.opus'
        path.parent.mkdir(parents=True)
        path.write_bytes(self.data)
        local_audio.table(con)
        con.execute("insert into local_audio(videoId,state,path) values(?,'ready',?)", (VID, str(path)))
        con.commit()


if __name__ == '__main__':
    unittest.main()
