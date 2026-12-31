"""The queue request counts the pool and looks up only the sources it needs (issue #292).

Python's sqlite3 gives up the GIL around every row it fetches and must win it back before the next one, so while
other worker threads keep Python busy each fetched row waits behind them. Every queue request read the whole pool
(`select videoId,source from pool`, about 58,600 rows on a library the size of the owner's) under music._lock,
although it needed only the pool size and the sources of a few tracks. In synthetic runs with one CPU-bound thread
that one read held the lock for tens of seconds per reserve pass.

The rows Python fetches are counted here, not timed: the count is exact, and a timing beside a busy thread would be
flaky. The picks must stay what they were: the same requests are answered once with the sources read the old way
(the whole pool) and once as the player reads them now.
"""
import collections
import itertools
import random
import re
import secrets
import sqlite3
import unittest
from contextlib import ExitStack, closing
from unittest.mock import patch

import local_audio
import music
import play_queue
import player
import retention
from tests.queue.test_next_availability import Library, video_id

# Pool sources of the synthetic tracks: named shelves, and the generic labels the player does not group by.
SOURCES = ['shelf:%d' % k for k in range(12)] + ['', 'youtube_recommendations']


def source(i):
    return SOURCES[(i * 7) % len(SOURCES)]


def fill_pool(con, n):
    """n tracks in the pool. The first ones are the library's recordings; the rest have no audio yet."""
    con.executemany('insert or replace into pool(videoId,title,artists,added_at,source) values(?,?,?,?,?)',
                    [(video_id(i), 'Track %d' % i, 'Artist %d' % (i % 400), '2026-12-%02d' % (1 + i % 28), source(i))
                     for i in range(n)])


def fill_history(con, start, n):
    """Listening that makes the pool source count: rewards per shelf, on tracks outside the library."""
    con.executemany("insert into plays(videoId,title,artists,outcome,at,reward) values(?,?,?,'early',?,?)",
                    [(video_id(i), 'Track %d' % i, 'Listened %d' % i, '2026-12-01 10:00:00',
                      (1.0 if (i * 7) % len(SOURCES) < 6 else -0.8)) for i in range(start, start + n)])


def counting(fetched):
    """sqlite3.connect for connections whose cursors add each row Python fetches to fetched[statement]."""
    class Cursor(sqlite3.Cursor):
        def execute(self, sql, parameters=()):
            self.statement = ' '.join(sql.split())
            return super().execute(sql, parameters)

        def executemany(self, sql, rows):
            self.statement = ' '.join(sql.split())
            return super().executemany(sql, rows)

        def __next__(self):
            row = super().__next__()
            fetched[self.statement] += 1
            return row

        def fetchone(self):
            row = super().fetchone()
            fetched[self.statement] += row is not None
            return row

        def fetchmany(self, *size):
            rows = super().fetchmany(*size)
            fetched[self.statement] += len(rows)
            return rows

        def fetchall(self):
            rows = super().fetchall()
            fetched[self.statement] += len(rows)
            return rows

    class Connection(sqlite3.Connection):
        def cursor(self, factory=Cursor):
            return super().cursor(factory)

        def execute(self, sql, parameters=()):
            return self.cursor().execute(sql, parameters)

        def executemany(self, sql, rows):
            return self.cursor().executemany(sql, rows)

    connect = sqlite3.connect
    return lambda *args, **kwargs: connect(*args, factory=Connection, **kwargs)


class RowsFetched(Library):
    """The same library with a pool of 2,000 and of 8,000 tracks: the request fetches the same rows."""

    def fetched(self, pool, **request):
        """One next_tracks(**request) on a copy of the library whose pool holds `pool` tracks.
        Returns the rows Python fetched, per statement."""
        fetched = collections.Counter()
        with ExitStack() as stack:
            stack.enter_context(patch.object(music, 'DB', self.copy('pool-%d.sqlite' % pool)))
            with closing(music.db()) as con:
                fill_pool(con, pool)
                con.commit()
            stack.enter_context(patch.object(music, 'pool_ready', side_effect=AssertionError('no preparation here')))
            stack.enter_context(patch.object(sqlite3, 'connect', counting(fetched)))
            self.answer = player.next_tracks(**request)
        return fetched

    def assert_pool_size_does_not_matter(self, **request):
        small, large = self.fetched(2000, **request), self.fetched(8000, **request)
        work = dict(small=sum(small.values()), large=sum(large.values()), largest=large.most_common(3))
        self.assertEqual(large['select videoId,source from pool'], 0, work)
        # No statement that reads the pool fetches more than one row; the pool's size is a count.
        self.assertEqual({s: n for s, n in large.items() if re.search(r'\b(from|join) pool\b', s) and n > 1}, {},
                         work)
        # Before: 2,000 and 8,000 rows more, one per track of the pool.
        self.assertEqual(sum(large.values()), sum(small.values()), work)
        return large

    def test_a_reserve_pass_with_the_reserve_satisfied_fetches_the_same_rows_for_any_pool(self):
        self.drive_library(2000)          # 2% in the disk cache: more prepared recordings than the reserve asks
        fetched = self.assert_pool_size_does_not_matter(n=0, explore=True)
        self.assertEqual(self.answer, [])
        self.assertIn('select count(*) from pool', fetched)

    def test_a_page_request_fetches_the_same_rows_for_any_pool(self):
        self.drive_library(2000)
        self.assert_pool_size_does_not_matter(current='v0000000033', view=True, explore=True)
        self.assertEqual(len(self.answer['exploration']), self.answer['discovery_reserve'])


def _whole_pool(con, video_ids):
    """How the request read the pool's sources before issue #292: every track of the pool, one row each."""
    return dict(con.execute('select videoId,source from pool'))


class SamePicks(Library):
    """Each request offers, prepares and admits the same tracks as when it read the whole pool's sources."""

    def setUp(self):
        super().setUp()
        self.picked, self.prepared, self.sizes = [], [], []
        pick, profile = retention.pick, play_queue.trust_profile

        def picking(con, cands, n, **kwargs):
            extra = kwargs.get('extra')
            self.picked.append(([(t['videoId'], t.get('source')) for t in cands],
                                extra and (extra[0], extra[1])))
            return pick(con, cands, n, **kwargs)

        def trusting(con, now, target, prepared, size):
            self.sizes.append(size)
            return profile(con, now, target, prepared, size)
        for target, name, value in (
                (retention, 'pick', picking), (play_queue, 'trust_profile', trusting),
                (local_audio, 'prepare', lambda con, tracks, **kw: self.prepared.append(
                    [(t['videoId'], t.get('source')) for t in tracks]))):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def library(self, every):
        self.drive_library(1500, every=every)
        with closing(music.db()) as con:
            fill_pool(con, 2400)                  # 900 tracks in the pool without audio yet
            fill_history(con, 1500, 600)
            con.commit()
        # Candidates for preparation come from the pool (music.pool_ready reads its tracks and their checks).
        ready = [dict(videoId=video_id(i), title='Track %d' % i, artists='Artist %d' % (i % 400))
                 for i in range(0, 2400, 3)]
        patcher = patch.object(music, 'pool_ready', return_value=ready)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_requests(self, name, requests, sources=None):
        """Every request on its own fresh copy of the library. Returns what each one answered, ranked,
        prepared and asked Drive for."""
        seen = []
        for index, request in enumerate(requests):
            for record in (self.picked, self.prepared, self.sizes, self.prefetched):
                record.clear()
            random.seed(292)                      # admission samples its bets
            with ExitStack() as stack:
                stack.enter_context(patch.object(music, 'DB', self.copy('%s-%d.sqlite' % (name, index))))
                stack.enter_context(patch.object(secrets, 'randbits', lambda bits, ids=itertools.count(1): next(ids)))
                stack.enter_context(patch.object(local_audio.time, 'time_ns', return_value=1))
                if sources is not None:
                    stack.enter_context(patch.object(player, '_pool_sources', sources))
                answer = player.next_tracks(**request)
            seen.append(dict(request=request, answer=answer, picked=list(self.picked), prepared=list(self.prepared),
                             sizes=list(self.sizes), prefetched=list(self.prefetched)))
        return seen

    def assert_same_picks(self, requests):
        before = self.run_requests('whole', requests, sources=_whole_pool)
        now = self.run_requests('keyed', requests)
        for old, new in zip(before, now):
            with self.subTest(request=new['request']):
                self.assertEqual(new['answer'], old['answer'])
                self.assertEqual(new['picked'], old['picked'])
                self.assertEqual(new['prepared'], old['prepared'])
                self.assertEqual(new['prefetched'], old['prefetched'])
                self.assertEqual(new['sizes'], [2400])   # the catalog size given to the trust is the pool's
        # The comparison means something only if the sources change the picks in this library.
        blind = self.run_requests('blind', requests, sources=lambda con, ids: {})
        self.assertNotEqual([(r['answer'], r['picked'], r['prepared']) for r in blind],
                            [(r['answer'], r['picked'], r['prepared']) for r in now])
        return now

    def test_a_page_request_offers_the_same_tracks(self):
        self.library(every=10)                    # many recordings in the disk cache: a full walk of options
        now = self.assert_same_picks([dict(current='v0000000033', view=True, explore=True),
                                      dict(current='v0000000034', view=True, explore=True)])
        for seen in now:
            options = seen['answer']['exploration']
            self.assertEqual(len(options), seen['answer']['discovery_reserve'])
            self.assertTrue(any(t['source'].startswith('shelf:') for t in options))

    def test_a_reserve_pass_prepares_and_an_admission_admits_the_same_tracks(self):
        self.library(every=200)                   # few prepared recordings: the reserve pass prepares more
        now = self.assert_same_picks([dict(n=0, explore=True), dict(n=3, current='v0000000600'),
                                      dict(n=3, current='v0000000600', view=True)])
        reserve, admission, page = now
        self.assertTrue(reserve['prepared'] and reserve['prepared'][0])
        self.assertTrue(any(origin.startswith('shelf:') for _, origin in reserve['prepared'][0]))
        self.assertTrue(admission['answer'])
        extras = [extra for _, extra in admission['picked'] if extra]
        self.assertTrue(extras)
        self.assertEqual(extras[0][0]['source'], source(600))
        self.assertTrue(page['answer']['tracks'])


if __name__ == '__main__':
    unittest.main()
