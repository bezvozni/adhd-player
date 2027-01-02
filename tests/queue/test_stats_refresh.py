"""/api/stats: the last snapshot at once, one collection at a time in the background. Synthetic data only."""
import concurrent.futures
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import music
import play_queue
import player
from tests.paths import ROOT


def wait_for_refresh(timeout=60):
    """Return once no stats collection is running."""
    deadline = time.monotonic() + timeout
    while player._stats_refresh.locked():
        if time.monotonic() > deadline:
            raise AssertionError('the stats collection did not finish')
        time.sleep(.01)


class StatsCase(unittest.TestCase):
    def setUp(self):
        snapshot = patch.object(player, '_stats_snapshot', None)
        snapshot.start(); self.addCleanup(snapshot.stop)
        answered = threading.Event()
        answered.set()   # the worker's first pick is over (FirstPickTests covers the time before)
        first_pick = patch.object(player, '_first_pick', answered)
        first_pick.start(); self.addCleanup(first_pick.stop)
        self.requests = concurrent.futures.ThreadPoolExecutor(max_workers=4)
        self.addCleanup(self.requests.shutdown)
        # Runs first on the way out: no collection may outlive the test's patches or its scratch database.
        self.addCleanup(wait_for_refresh)

    def at_once(self, **kwargs):
        """player.stats() on a request thread, which must have its answer within a second."""
        request = self.requests.submit(player.stats, **kwargs)
        try:
            return request.result(1)
        except concurrent.futures.TimeoutError:
            self.fail('player.stats() made the request wait for a collection')


class StatsRefreshTests(StatsCase):
    def setUp(self):
        super().setUp()
        self.entered, self.release = threading.Event(), threading.Event()
        self.addCleanup(self.release.set)

    def collect(self, result):
        def collect():
            self.entered.set()
            self.release.wait(5)
            return result
        return collect

    def test_two_calls_during_one_refresh_start_one_collection(self):
        snapshot = {"counts": {"pool": 24}}
        with patch.object(player, "_collect_stats", side_effect=self.collect(snapshot)) as scan:
            self.assertIsNone(self.at_once(), 'Nothing is collected yet: the page keeps what it shows')
            self.assertTrue(self.entered.wait(5))
            self.assertIsNone(self.at_once())
            scan.assert_called_once_with()
            self.release.set()
            wait_for_refresh()
            self.assertEqual(self.at_once(), snapshot, 'A later call returns the refreshed numbers')
            scan.assert_called_once_with()

    def test_simultaneous_cold_requests_share_one_collection(self):
        start = threading.Barrier(4)

        def request():
            start.wait(5)
            return player.stats()

        with patch.object(player, "_collect_stats", side_effect=self.collect({"ready": 1})) as scan:
            requests = [self.requests.submit(request) for _ in range(4)]
            try:
                self.assertEqual([request.result(2) for request in requests], [None] * 4)
            except concurrent.futures.TimeoutError:
                self.fail('player.stats() made the request wait for a collection')
            self.assertTrue(self.entered.wait(5))
            self.release.set()
            wait_for_refresh()
            scan.assert_called_once_with()

    def test_expired_snapshot_is_served_while_one_refresh_runs(self):
        old, new = {"ready": 1}, {"ready": 2}
        with patch.object(player, "_stats_snapshot", (player.music.DB, 0, old)), patch.object(
            player, "_collect_stats", side_effect=self.collect(new)
        ) as scan:
            self.assertEqual(self.at_once(), old)
            self.assertTrue(self.entered.wait(5))
            self.assertEqual(self.at_once(), old)
            self.release.set()
            wait_for_refresh()
            self.assertEqual(self.at_once(), new)
            scan.assert_called_once_with()

    def test_fresh_snapshot_starts_no_collection(self):
        fresh = {"ready": 4}
        with patch.object(player, "_stats_snapshot", (player.music.DB, time.monotonic() + 60, fresh)), patch.object(
            player, "_collect_stats"
        ) as scan:
            self.assertEqual(self.at_once(), fresh)
            wait_for_refresh()
            scan.assert_not_called()

    def test_fresh_request_collects_again_while_the_snapshot_is_fresh(self):
        """The page asks with ?fresh=1 when its track changed: the numbers from before the change are not wanted."""
        before, after = {"ready": 4}, {"ready": 5}
        with patch.object(player, "_stats_snapshot", (player.music.DB, time.monotonic() + 60, before)), patch.object(
            player, "_collect_stats", side_effect=self.collect(after)
        ) as scan:
            self.assertEqual(self.at_once(fresh=True), before)
            self.assertTrue(self.entered.wait(5))
            self.assertEqual(self.at_once(fresh=True), before)   # one collection at a time
            self.release.set()
            wait_for_refresh()
            self.assertEqual(self.at_once(), after)
            scan.assert_called_once_with()

    def test_failed_collection_is_retried_by_a_later_call(self):
        scan = Mock(side_effect=[RuntimeError("database busy"), {"ready": 3}])
        with patch.object(player, "_collect_stats", scan), patch.object(player.music, "log") as log:
            self.assertIsNone(self.at_once())
            wait_for_refresh()
            self.assertTrue(log.called, 'A failed collection is written to the log')
            self.assertIsNone(self.at_once(), 'The failure left nothing to serve; this call starts the next try')
            wait_for_refresh()
            self.assertEqual(self.at_once(), {"ready": 3})
            self.assertEqual(scan.call_count, 2)


class FirstPickTests(StatsCase):
    """While the worker picks its first track nothing is collected: the page asks from its first second (issue #135)."""

    def setUp(self):
        super().setUp()
        for name, value in (('_first_pick', threading.Event()), ('_worker_started', time.monotonic())):
            patcher = patch.object(player, name, value)
            patcher.start(); self.addCleanup(patcher.stop)

    def test_no_collection_before_the_first_pick_has_answered(self):
        with patch.object(player, "_collect_stats", return_value={"ready": 1}) as scan:
            self.assertIsNone(self.at_once())
            self.assertIsNone(self.at_once(fresh=True), 'not even for a fresh request')
            self.assertFalse(player._stats_refresh.locked())
            scan.assert_not_called()

    def test_the_first_answer_to_next_lets_it_collect(self):
        import server
        handler = Mock()
        handler._json.side_effect = lambda body: body
        with patch.object(player, "next_tracks", return_value=[]) as pick, \
                patch.object(player, "_collect_stats", return_value={"ready": 0}) as scan:
            self.assertIsNone(self.at_once())
            self.assertEqual(server.get_next(handler, {}), [], 'an empty queue is an answer too')
            pick.assert_called_once()
            self.assertIsNone(self.at_once(), 'this call starts the collection')
            wait_for_refresh()
            self.assertEqual(self.at_once(), {"ready": 0})
            scan.assert_called_once_with()

    def test_after_90_s_without_an_answer_it_collects_anyway(self):
        with patch.object(player, "_worker_started", time.monotonic() - 91), \
                patch.object(player, "_collect_stats", return_value={"ready": 2}) as scan:
            self.assertIsNone(self.at_once())
            wait_for_refresh()
            self.assertEqual(self.at_once(), {"ready": 2})
            scan.assert_called_once_with()


class StatsCollectionTests(StatsCase):
    """The real collection on a small synthetic library."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='stats-', dir=ROOT / 'cache')
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        audio = home / 'cache' / 'audio'
        audio.mkdir(parents=True)
        for name, value in (('DB', str(home / 'cache' / 'music.sqlite')), ('HERE', str(home)),
                            ('_dis_cache', dict(at=0.0, ids=set(), titles=set(), pairs=set()))):
            patcher = patch.object(music, name, value)
            patcher.start(); self.addCleanup(patcher.stop)
        con = music.db()
        self.addCleanup(con.close)
        player._tables(con)
        player.local_audio.table(con)
        tracks = [('sp:a', 'Alpha', 'One', 'SPOTIFY'), ('sp:b', 'Beta', 'Two', 'SPOTIFY'),
                  ('sc:c', 'Gamma', 'Three', 'SOUNDCLOUD'), ('sp:d', 'Delta', 'Four', 'SPOTIFY')]
        for vid, title, artists, vtype in tracks:
            con.execute("insert into tracks(videoId,title,artists,vtype) values(?,?,?,?)", (vid, title, artists, vtype))
            con.execute("insert into pool(videoId,title,artists,added_at,source) values(?,?,?,datetime('now'),'fixture')",
                        (vid, title, artists))
        playlist = player.source_graph.register(con, 'spotify', 'playlist', 'pl1', 'Night drive')
        search = player.source_graph.register(con, 'soundcloud', 'search', 'liquid', 'liquid')
        legacy = player.source_graph.register(con, 'unknown', 'historical', 'fixture', 'fixture')
        for vid, source in (('sp:a', playlist), ('sp:b', playlist), ('sp:d', playlist), ('sc:c', search), ('sp:a', legacy)):
            player.source_graph.link(con, vid, source)
        con.execute("insert into liked values('sp:a','Alpha','One',datetime('now'))")
        con.execute("insert into disliked values('sp:d','Delta','Four',datetime('now'))")
        for name, vid in (('a.m4a', 'sp:a'), ('c.m4a', 'sc:c')):   # two complete files; sp:b has none
            (audio / name).write_bytes(b'x' * 2048)
            con.execute("insert into local_audio(videoId,state,path,retained,updated) values(?,'ready',?,0,1)",
                        (vid, str(audio / name)))
        con.execute("insert into plays(videoId,title,artists,length_s,heard_s,outcome,at,dwell_s,reward,queue_id,bet_score) "
                    "values('sp:a','Alpha','One',120,30,'early',datetime('now'),30,-.5,7,.4)")
        play_queue.append(con, [dict(videoId='sp:b', title='Beta', artists='Two')], 2)
        con.commit()
        super().setUp()

    def test_numbers_of_a_small_library(self):
        snapshot = player._collect_stats()
        self.assertEqual(snapshot['counts'], {'pool': 4, 'liked': 1, 'disliked': 1})
        self.assertEqual((snapshot['candidates'], snapshot['ready'], snapshot['queued']), (3, 2, 1))
        self.assertEqual(snapshot['plays_24h'], {'early': 1})
        self.assertEqual((snapshot['prepared'], snapshot['library'], snapshot['available']), (2, 0, 2))
        self.assertEqual(snapshot['bet_history'],
                         [dict(queue_id=7, videoId='sp:a', title='Alpha', bet_score=.4, reward=-.5)])
        self.assertEqual(snapshot['listening'],
                         [dict(queue_id=7, videoId='sp:a', title='Alpha', artists='One', outcome='early', dwell_s=30,
                               length_s=120, reaction_ms=None, reward=-.5, at=snapshot['listening'][0]['at'])])
        self.assertRegex(snapshot['listening'][0]['at'], r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$')
        self.assertEqual(snapshot['sound'], {'measured': None}, 'No sound was read for this database yet')
        self.assertEqual(snapshot['finish_rate'], {w: {'done': 0, 'plays': 1} for w in ('session', 'day', 'week')},
                         'the finish rate, first on the panel (#566)')
        self.assertEqual(snapshot['health'], {'state': 'learning', 'moves': 1})
        self.assertEqual(snapshot['queue_target'], 2)
        self.assertEqual(snapshot['selection_metrics']['catalog_size'], 4)
        rows = [{k: r[k] for k in ('platform', 'kind', 'key', 'source', 'found', 'pool', 'passed', 'ready', 'liked',
                                   'skipped', 'played', 'done', 'skip_events', 'listened')} for r in snapshot['sources']]
        self.assertEqual(rows, [
            dict(platform='soundcloud', kind='search', key='liquid', source='liquid', found=1, pool=1, passed=1,
                 ready=1, liked=0, skipped=0, played=0, done=0, skip_events=0, listened=0),
            dict(platform='spotify', kind='playlist', key='pl1', source='Night drive', found=3, pool=3, passed=3,
                 ready=1, liked=1, skipped=1, played=1, done=0, skip_events=1, listened=.25)])

    def test_source_report_runs_without_the_lock(self):
        held = []
        report = player.source_graph.report

        def watched(con, ready_ids=()):
            held.append(music._lock.locked())
            return report(con, ready_ids)

        with patch.object(player.source_graph, 'report', side_effect=watched):
            snapshot = player._collect_stats()
        self.assertEqual(held, [False], 'The slowest query of the collection must not hold music._lock')
        self.assertEqual(len(snapshot['sources']), 2)

    def test_a_large_worker_log_is_read_from_its_end_only(self):
        """The log only grows: the stats show its last 25 lines from its last 64 KiB, not from the whole file (#185)."""
        log = Path(music.HERE) / 'cache' / 'worker.log'
        lines = [f'2026-12-29 10:{i // 60 % 60:02d}:{i % 60:02d} upkeep: проход {i} — done' for i in range(100_000)]
        log.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        self.assertGreater(log.stat().st_size, 50 * player._LOG_TAIL_BYTES)
        read = []
        real_open = open

        class Counted:
            """The log file, counting what is read from it."""
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *error):
                self.handle.close()

            def __getattr__(self, name):
                return getattr(self.handle, name)

            def read(self, *size):
                data = self.handle.read(*size)
                read.append(len(data))
                return data

        def counted_open(path, *args, **kwargs):
            handle = real_open(path, *args, **kwargs)
            return Counted(handle) if Path(path) == log else handle

        with patch('player.open', counted_open, create=True):
            snapshot = player._collect_stats()
        self.assertEqual(snapshot['worker_log'], lines[-25:], 'The same tail as a read of the whole log')
        self.assertTrue(read, 'The collection reads the log')
        self.assertLessEqual(sum(read), player._LOG_TAIL_BYTES, 'Only the end of the log is read')

    def test_cold_request_answers_while_another_thread_holds_the_lock(self):
        holding, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hold():
            with music._lock:
                holding.set()
                release.wait(10)

        holder = self.requests.submit(hold)
        self.assertTrue(holding.wait(5))
        self.assertIsNone(self.at_once(), 'No snapshot yet, and the collection needs the lock the other thread holds')
        release.set()
        holder.result(5)
        wait_for_refresh()
        self.assertEqual(self.at_once()['counts'], {'pool': 4, 'liked': 1, 'disliked': 1},
                         'A later call returns the collected numbers')


class LogTailTests(unittest.TestCase):
    """player._log_tail: the last lines of a log, read from its end (issue #185)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='log-tail-', dir=ROOT / 'cache')
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / 'worker.log'

    def test_no_log_shows_nothing(self):
        self.assertEqual(player._log_tail(self.log), [])

    def test_a_short_log_shows_every_line_from_its_first(self):
        self.log.write_bytes('first\r\nвторой\r\nthird\r\n'.encode('utf-8'))   # Windows line ends
        self.assertEqual(player._log_tail(self.log), ['first', 'второй', 'third'])

    def test_a_window_inside_the_log_shows_no_cut_line(self):
        lines = [f'{i:04d} ' + 'x' * 2995 for i in range(100)]   # 3001 bytes a line with its line end
        self.log.write_bytes(('\n'.join(lines) + '\n').encode('utf-8'))
        tail = player._log_tail(self.log)
        self.assertEqual(len(tail), player._LOG_TAIL_BYTES // 3001, 'Every whole line of the window')
        self.assertEqual(tail, lines[-len(tail):])

    def test_a_byte_that_is_not_utf8_does_not_lose_the_tail(self):
        self.log.write_bytes(b'one\nbroken \xff byte\nthree\n')
        self.assertEqual(player._log_tail(self.log), ['one', 'broken \ufffd byte', 'three'])

    def test_just_after_the_log_moved_the_tail_goes_on_in_worker_log_1(self):
        """The log moves to worker.log.1 past its cap (#252): the panel still shows the last lines, not one or none."""
        older = self.log.with_name('worker.log.1')
        lines = [f'line {i}' for i in range(40)]
        older.write_text('\n'.join(lines[:38]) + '\n', encoding='utf-8')
        self.assertEqual(player._log_tail(self.log), lines[13:38], 'No worker.log yet: the end of worker.log.1')
        self.log.write_text('\n'.join(lines[38:]) + '\n', encoding='utf-8')
        self.assertEqual(player._log_tail(self.log), lines[-25:], 'The new lines after the end of worker.log.1')

    def test_a_log_with_enough_lines_does_not_open_worker_log_1(self):
        self.log.with_name('worker.log.1').write_text('older\n', encoding='utf-8')
        lines = [f'line {i}' for i in range(30)]
        self.log.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        opened = []
        real_open = open
        with patch('player.open', lambda path, *a, **k: opened.append(Path(path).name) or real_open(path, *a, **k),
                   create=True):
            self.assertEqual(player._log_tail(self.log), lines[-25:])
        self.assertEqual(opened, ['worker.log'])
