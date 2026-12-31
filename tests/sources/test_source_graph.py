"""Provenance migration and feedback contracts, isolated from live music DB."""
import random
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

    def test_kind_totals_equal_the_report_summed_per_platform_and_kind(self):
        # The source choice reads kind_totals instead of summing report rows itself (#188).
        rng = random.Random(188)
        kinds = [('spotify', 'saved'), ('spotify', 'search'), ('soundcloud', 'related'), ('youtube', 'home')]
        sids = [graph.register(self.con, platform, kind, f'{kind}-{i}') for i in range(5) for platform, kind in kinds]
        graph.register(self.con, 'tiktok', 'feed', 'no tracks yet')
        vids = [f'track-{i}' for i in range(60)]
        for vid in vids:
            self.track(vid)
            for sid in rng.sample(sids, rng.randint(0, 4)):
                graph.link(self.con, vid, sid)
        self.track('unlinked')
        self.con.executemany("insert into pool(videoId) values(?)", [(v,) for v in vids[::2]])
        self.con.executemany("insert into liked(videoId) values(?)", [(v,) for v in rng.sample(vids, 15)])
        # A dislike can be stored under several titles; it still counts once per track.
        self.con.executemany("insert into disliked(videoId,title) values(?,?)",
                             [(v, t) for v in rng.sample(vids + ['unlinked'], 15) for t in ('One', 'Alias')])
        outcomes = ['done', 'alt_x', 'early', 'skip', 'stopped', None]
        self.con.executemany("insert into plays(videoId,length_s,heard_s,outcome) values(?,?,?,?)",
                             [(rng.choice(vids + ['unlinked', None]), 200, rng.randint(0, 200), rng.choice(outcomes))
                              for _ in range(400)])
        fields = ('liked', 'skipped', 'played', 'done', 'skip_events')
        expected = {}
        for r in graph.report(self.con):
            totals = expected.setdefault((r['platform'], r['kind']), dict.fromkeys(fields, 0))
            for k in fields:
                totals[k] += r[k]
        self.assertEqual(graph.kind_totals(self.con), expected)
        self.assertEqual(expected[('tiktok', 'feed')], dict.fromkeys(fields, 0))
        self.assertTrue(all(expected[k]['played'] and expected[k]['skipped'] and expected[k]['liked'] for k in kinds))

    def edges(self):
        return self.con.execute("""select ts.videoId,s.platform,s.kind,s.key,s.title from track_sources ts
            join sources s using(source_id) order by 1,2,3,4""").fetchall()

    def test_a_worker_start_links_only_pool_rows_whose_label_has_no_edge_yet(self):
        # backfill() runs on every worker start, before the server answers (#89). Over a pool that is
        # already linked it must cost a handful of statements and write nothing; new rows still get linked.
        labels = [lambda i: f"spotify: «night drive {i % 40}»",
                  lambda i: f"soundcloud: «liquid {i % 30}» [instrumental]",
                  lambda i: f"spotify_search: uncertain {i % 50}",
                  lambda i: "feeds: home",
                  lambda i: None if i % 2 else ""]
        rows = [(f"track-{i}", f"Title {i}", "Fixture", labels[i % len(labels)](i)) for i in range(3000)]
        self.con.executemany("insert into pool values(?,?,?,?)", rows)
        self.con.execute("insert into liked values('liked-only','Liked','Fixture','2026-12-30')")
        self.con.commit()
        graph.backfill(self.con)
        self.con.commit()
        linked = self.edges()
        labelled = [r for r in rows if r[3]]
        self.assertEqual(sum(kind == 'historical' for _, _, kind, _, _ in linked), len(labelled))
        self.assertEqual(sum(kind == 'search' for _, _, kind, _, _ in linked),
                         sum('«' in r[3] for r in labelled))

        statements = []
        changes = self.con.total_changes
        self.con.set_trace_callback(statements.append)
        try:
            graph.backfill(self.con)
        finally:
            self.con.set_trace_callback(None)
        self.assertLess(len(statements), 20, statements[:8])
        writes = [s for s in statements if 'into track_sources' in s or 'into sources' in s or 'update sources' in s]
        self.assertEqual(writes, [])
        self.assertEqual(self.con.total_changes, changes)
        self.assertEqual(self.edges(), linked)

        # A new pool row is linked; a row whose label a migration rewrote (sources/seeds.py does this)
        # gains the new label's edge and keeps the old ones.
        self.con.execute("insert into pool values('new','New','Fixture','soundcloud: «fresh find»')")
        old = self.con.execute("select source from pool where videoId='track-0'").fetchone()[0]
        self.con.execute("update pool set source='seeds: '||source where videoId='track-0'")
        graph.backfill(self.con)
        self.assertEqual({(r['platform'], r['kind'], r['key']) for r in graph.sources_for(self.con, 'new')},
                         {('soundcloud', 'historical', 'soundcloud: «fresh find»'),
                          ('soundcloud', 'search', 'fresh find')})
        self.assertEqual({(r['platform'], r['kind'], r['key']) for r in graph.sources_for(self.con, 'track-0')},
                         {('spotify', 'historical', old), ('spotify', 'search', 'night drive 0'),
                          ('unknown', 'historical', 'seeds: ' + old)})
        self.assertEqual(len(self.edges()), len(linked) + 3)
        self.assertEqual(self.con.execute("pragma foreign_key_check").fetchall(), [])

    def test_registering_a_known_source_again_writes_only_a_changed_title(self):
        sid = graph.register(self.con, 'spotify', 'search', 'liquid', 'Liquid')
        changes = self.con.total_changes
        self.assertEqual(graph.register(self.con, 'spotify', 'search', 'liquid', 'Liquid'), sid)
        self.assertEqual(graph.register(self.con, 'spotify', 'search', 'liquid'), sid)
        self.assertEqual(self.con.total_changes, changes)
        graph.register(self.con, 'spotify', 'search', 'liquid', 'Liquid DnB')
        self.assertEqual(self.con.total_changes, changes + 1)
        self.assertEqual(self.con.execute("select title from sources where source_id=?", (sid,)).fetchone()[0],
                         'Liquid DnB')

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
