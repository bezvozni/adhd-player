"""Provenance migration and feedback contracts, isolated from live music DB."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

import source_graph as graph
from tests.paths import ROOT


class SourceGraphTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / "cache"
        cache.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix="test-source-graph-", dir=cache)
        self.con = sqlite3.connect(Path(self.tmp.name) / "fixture.sqlite")
        self.con.execute("pragma foreign_keys=on")
        self.con.executescript("""
          create table tracks(videoId text primary key,title text,artists text,verdict text);
          create table pool(videoId text primary key,title text,artists text,source text);
          create table liked(videoId text primary key,title text,artists text,at text);
          create table disliked(videoId text,title text,artists text,at text,primary key(videoId,title));
          create table plays(id integer primary key,videoId text,length_s real,heard_s real,outcome text);
        """)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def track(self, vid):
        self.con.execute("insert or ignore into tracks(videoId,title,artists) values(?,?,?)", (vid, vid, "Fixture"))

    def test_backfill_preserves_history_labels_likes_and_unknown_metadata(self):
        label = "soundcloud: «liquid 2026» [instrumental]"
        self.con.execute("insert into pool values('sc:1','One','Artist',?)", (label,))
        self.con.execute("insert into pool values('old','Old','Legacy','spotify_search: uncertain')")
        self.con.execute("insert into liked values('liked-only','My Song','Recorded Artist','2026-11-23')")
        self.con.execute("insert into plays values(1,'sc:1',100,100,'done')")
        self.con.commit()
        before = list(self.con.execute("select * from liked")), list(self.con.execute("select * from plays"))
        graph.backfill(self.con)
        first = list(self.con.execute("select * from track_sources order by 1,2"))
        graph.backfill(self.con)
        self.assertEqual(first, list(self.con.execute("select * from track_sources order by 1,2")))
        self.assertEqual(before, (list(self.con.execute("select * from liked")), list(self.con.execute("select * from plays"))))
        self.assertEqual(self.con.execute("select source from pool where videoId='sc:1'").fetchone()[0], label)
        self.assertEqual(self.con.execute("select title,artists,verdict from tracks where videoId='liked-only'").fetchone(),
                         ("My Song", "Recorded Artist", None))
        rows = graph.report(self.con)
        self.assertTrue(any(r['kind'] == 'historical' and r['key'] == label for r in rows))
        self.assertTrue(any(r['kind'] == 'search' and r['key'] == 'liquid 2026' for r in rows))
        self.assertTrue(any(r['platform'] == 'unknown' and r['key'] == 'spotify_search: uncertain' for r in rows))
        self.assertEqual(self.con.execute("pragma foreign_key_check").fetchall(), [])

    def test_multiple_discoveries_keep_all_edges_and_counts_do_not_multiply(self):
        self.track('one')
        a = graph.register(self.con, 'soundcloud', 'search', 'liquid')
        b = graph.register(self.con, 'soundcloud', 'artist', '123', 'Artist')
        self.assertEqual(a, graph.register(self.con, 'soundcloud', 'search', 'liquid'))
        self.assertNotEqual(a, b)
        for sid in (a, b, a):
            graph.link(self.con, 'one', sid)
        self.assertEqual({r['id'] for r in graph.sources_for(self.con, 'one')}, {a, b})
        self.assertEqual(graph.sources_for(self.con, 'absent'), [])
        self.con.execute("insert into pool values('one','One','A','original')")
        self.con.execute("insert into liked values('one','One','A','now')")
        self.con.executemany("insert into disliked values('one',?,'A','now')", [('One',), ('Alias',)])
        self.con.executemany("insert into plays(videoId,length_s,heard_s,outcome) values('one',100,?,?)", [(2, 'alt_x'), (100, 'done')])
        rows = graph.report(self.con, ['one', 'one', 'not-linked'])
        self.assertEqual(len(rows), 2)
        for r in rows:
            self.assertEqual([r[k] for k in ('found','pool','ready','liked','skipped','played','done','skip_events')],
                             [1, 1, 1, 1, 1, 2, 1, 1])
        self.con.execute("delete from liked where videoId='one'")
        self.assertTrue(all(r['liked'] == 0 for r in graph.report(self.con)))

    def test_feedback_demotes_repeated_skips_but_keeps_unexplored_source(self):
        ids = [graph.register(self.con, 'soundcloud', 'search', k) for k in ('bad', 'new', 'good')]
        for vid, sid in zip(('bad-track', 'new-track', 'good-track'), ids):
            self.track(vid)
            graph.link(self.con, vid, sid)
        self.assertEqual(graph.select_order(self.con, ids), ids)
        self.con.executemany("insert into plays(videoId,length_s,heard_s,outcome) values('bad-track',100,2,'alt_x')", [()] * 8)
        self.con.execute("insert into plays(videoId,length_s,heard_s,outcome) values('good-track',100,100,'done')")
        self.con.execute("insert into liked values('good-track','Good','A','now')")
        self.assertEqual(graph.select_order(self.con, ids), [ids[2], ids[1], ids[0]])
        self.assertEqual(graph.report(self.con)[0]['ready'], 0)

    def test_operations_preserve_callers_transaction_and_reject_orphans(self):
        self.track('owned')
        self.con.commit()
        self.con.execute('begin')
        sid = graph.register(self.con, 'spotify', 'playlist', 'abc')
        graph.link(self.con, 'owned', sid)
        graph.backfill(self.con)
        graph.report(self.con)
        self.assertTrue(self.con.in_transaction)
        with self.assertRaisesRegex(ValueError, 'unknown track'):
            graph.link(self.con, 'absent', sid)
        with self.assertRaisesRegex(ValueError, 'unknown source'):
            graph.link(self.con, 'owned', 'absent')
        self.con.rollback()
        self.assertFalse(self.con.execute("select name from sqlite_master where name='sources'").fetchone())


if __name__ == '__main__':
    unittest.main()
