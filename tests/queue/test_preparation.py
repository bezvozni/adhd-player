"""Bulk preparation yields between operations and does not claim partial success."""
import hashlib
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import catalog
import catalog_sync
import drive_audio
import intro
import local_audio
import music
import player
import worker
from tests.paths import ROOT


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        self.addCleanup(self.con.close)
        catalog.ensure(self.con)

    def test_open_player_does_not_start_resource_fetch_or_write_success(self):
        fetch, store = Mock(), Mock()
        with patch.object(music, 'preparation_allowed', return_value=False):
            with self.assertRaises(catalog_sync.PreparationPaused):
                catalog_sync.refresh(self.con, 'youtube', 'liked', fetch, store)
        fetch.assert_not_called()
        store.assert_not_called()
        self.assertEqual(self.con.execute('select count(*) from catalog_refresh').fetchone()[0], 0)

    def test_opening_during_pagination_stops_before_next_request(self):
        fetch = Mock(return_value={'items': [1], 'next': 'https://api.spotify.com/v1/me/tracks?offset=1'})
        with patch.object(music, 'preparation_allowed', side_effect=[True, False]):
            with self.assertRaises(catalog_sync.PreparationPaused):
                catalog_sync.pages(fetch, 'me/tracks', 'api.spotify.com', '/v1/')
        self.assertEqual(fetch.call_count, 1)

    def test_yielded_resource_is_not_marked_failed_or_complete(self):
        fetch = Mock(side_effect=catalog_sync.PreparationPaused())
        with patch.object(music, 'preparation_allowed', return_value=True):
            with self.assertRaises(catalog_sync.PreparationPaused):
                catalog_sync.refresh(self.con, 'spotify', 'saved', fetch, len)
        self.assertEqual(self.con.execute('select count(*) from catalog_refresh').fetchone()[0], 0)

    def test_background_reassessment_does_not_start_next_candidate_in_battle(self):
        con = MagicMock()
        con.execute.return_value.fetchall.return_value = [('id', 'Song', 'Artist', 'TYPE', 'source')]
        with patch.object(music, 'preparation_allowed', return_value=False), patch.object(music, 'verdict') as judge:
            self.assertEqual(worker.reassess_pool(con), 0)
        judge.assert_not_called()

    def test_background_release_requests_yield_to_page_presence(self):
        con = MagicMock()
        con.execute.return_value.fetchall.return_value = [('id',)]
        con.execute.return_value.__iter__.return_value = [('id',)]
        with patch.object(music, 'preparation_allowed', return_value=False), patch.object(music, 'anon') as api:
            self.assertEqual(worker.fill_vtypes(con), 0)
        api.assert_not_called()

    def test_background_taste_embedding_does_not_start_in_battle(self):
        con = MagicMock()
        con.execute.return_value.fetchall.return_value = []
        with patch.object(music, 'preparation_allowed', return_value=False), patch.object(music, 'taste_sets', return_value=(['id'], [])), patch.object(music, 'emb_table'), patch.object(music, 'AUDIO', True), patch.object(music, 'embedding') as embed:
            self.assertEqual(music.taste_refresh(con)['fingerprinted_now'], 0)
        embed.assert_not_called()

    def test_bulk_sound_index_does_not_start_a_file_while_player_open(self):
        with patch.object(music, 'preparation_allowed', return_value=False), patch.object(intro, 'analyze') as analyze:
            self.assertEqual(intro.seed(self.con, [('known', None)], None), 0)
        analyze.assert_not_called()


class CountingLock:
    """Stands in for player._selection_lock and counts how often a selection took it."""

    def __init__(self):
        self._lock = threading.Lock()
        self.taken = 0

    def locked(self):
        return self._lock.locked()

    def acquire(self, blocking=True, timeout=-1):
        got = self._lock.acquire(blocking, timeout)
        self.taken += got
        return got

    def release(self):
        self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


class ReserveLoopYieldsTests(unittest.TestCase):
    """The audio-reserve loop (local_audio.maintain) yields to the page (#87).

    A scratch home with Drive as the only store: 12 recordings, 2 of them in the disk cache, a page open. Fewer than
    8 drafts are ready, so every pass that runs ranks the whole pool (music.pool_ready) and queues Drive prefetches,
    holding the selection lock that the page's /api/next needs."""

    RECORDINGS, CACHED = 12, 2

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='reserve-loop-', dir=ROOT / 'cache')
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        disk = home / 'drive-audio'
        disk.mkdir()
        self.ranked = []        # one entry per pool ranking
        self.prefetched = []    # Drive file ids a pass asked to prefetch
        self.lock = CountingLock()

        def no_drive(*args):
            raise AssertionError('a test must not ask Drive for audio')
        for target, name, value in (
                (music, 'HERE', str(home)), (music, 'DB', str(home / 'music.sqlite')),
                (music, '_dis_cache', dict(at=0.0, ids=set(), titles=set(), pairs=set())),
                (music, 'preparation_allowed', lambda: False),     # a page is open: the reserve target is 8
                (music, 'pool_ready', self.rank),
                (drive_audio, 'DISK', disk), (drive_audio, 'RAM', drive_audio.AudioRAM(loader=no_drive)),
                (drive_audio, 'prefetch', lambda facts: self.prefetched.append(facts['file_id'])),
                (drive_audio, 'AUTH', dict(drive_audio.AUTH, expired_at=0.0)),
                (player, '_selection_lock', self.lock),
                (player, '_first_pick', threading.Event()),         # the worker has not answered /api/next yet
                (player, '_worker_started', time.monotonic())):    # and it has just started
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.pool = []
        with closing(music.db()) as con:
            player._tables(con)
            local_audio.table(con)
            drive_audio.table(con)
            for i in range(self.RECORDINGS):
                vid, title, artists = 'v%010d' % i, 'Track %d' % i, 'Artist %d' % i
                sha = hashlib.sha256(vid.encode()).hexdigest()
                con.execute('insert into local_audio(videoId,state,title,artists,retained,updated) '
                            "values(?,'ready',?,?,0,?)", (vid, title, artists, float(i)))
                con.execute('insert into drive_audio values(?,?,?,16,?,120.0,1)', (vid, 'f%d' % i, '%d.m4a' % i, sha))
                if i < self.CACHED:
                    (disk / (sha + '.m4a')).write_bytes(b'a' * 16)
                else:
                    self.pool.append(dict(videoId=vid, title=title, artists=artists))
            drive_audio.enable(con)
            con.commit()

    def rank(self, con):
        self.ranked.append(True)
        return [dict(t) for t in self.pool]

    def assert_no_pass(self):
        self.assertEqual(self.ranked, [], 'the reserve pass ranked the pool')
        self.assertEqual(self.lock.taken, 0, 'the reserve pass took the selection lock')
        self.assertEqual(self.prefetched, [])

    def assert_one_pass(self):
        self.assertEqual(len(self.ranked), 1)
        self.assertEqual(self.lock.taken, 1)
        self.assertTrue(self.prefetched, 'the pass queued no Drive prefetch for the uncached recordings')

    def test_the_pass_waits_until_the_first_pick_has_answered(self):
        local_audio.maintain_once()
        self.assert_no_pass()
        player.first_pick_answered()
        local_audio.maintain_once()
        self.assert_one_pass()

    def test_a_worker_with_no_page_tops_up_once_the_first_pick_wait_is_over(self):
        with patch.object(player, '_worker_started', time.monotonic() - player._FIRST_PICK_WAIT - 1):
            local_audio.maintain_once()
        self.assert_one_pass()

    def test_the_pass_skips_its_turn_while_a_selection_holds_the_lock(self):
        player.first_pick_answered()
        finished = threading.Event()
        loop = threading.Thread(target=lambda: (local_audio.maintain_once(), finished.set()), daemon=True)
        with self.lock:                         # a page's /api/next is selecting
            loop.start()
            returned = finished.wait(10)        # well over what a skipped pass takes, even on a loaded machine
        loop.join(60)                           # a pass that waited runs now: let it end inside this test
        self.assertTrue(returned, 'the reserve pass waited for the selection in flight')
        self.assertEqual(self.ranked, [], 'the reserve pass ranked the pool')
        self.assertEqual(self.lock.taken, 1)    # only the page's selection took the lock

    def test_with_drive_as_the_only_store_an_expired_sign_in_pauses_the_pass(self):
        player.first_pick_answered()
        drive_audio.AUTH['expired_at'] = time.time()
        local_audio.maintain_once()
        self.assert_no_pass()
        drive_audio.AUTH['expired_at'] = 0.0    # signed in again
        local_audio.maintain_once()
        self.assert_one_pass()

    def test_local_files_keep_their_reserve_while_the_drive_sign_in_is_expired(self):
        player.first_pick_answered()
        with closing(music.db()) as con:
            con.execute('delete from audio_storage')    # recordings are local files; Drive is not the store
            con.commit()
        drive_audio.AUTH['expired_at'] = time.time()
        with patch.object(local_audio, 'prepare') as prepare:   # local downloads would start here
            local_audio.maintain_once()
        self.assertEqual(len(self.ranked), 1)
        prepare.assert_called_once()


if __name__ == '__main__':
    unittest.main()
