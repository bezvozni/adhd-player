"""Unit tests for M69 source-only live selection (other scoring algorithms disabled), and for the memory that keeps
its play history per source (#83)."""
import itertools
import random
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import music
import play_queue
import player
import retention
import source_graph
from tests.paths import ROOT


class SourceOnlySelectionTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / 'cache'
        cache.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix='test-source-sel-', dir=cache)
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / 'music.sqlite'
        p = patch.object(music, 'DB', str(self.db_path))
        p.start()
        self.addCleanup(p.stop)
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        music.plays_table(self.con)
        music.pool_table(self.con)
        self.con.commit()

    def test_default_selection_mode_is_source_only(self):
        with patch.dict('os.environ', {'MUSIC_SELECTION_MODE': ''}):
            self.assertEqual(player.selection_mode(), 'source_only')
        with patch.dict('os.environ', {'MUSIC_SELECTION_MODE': 'full'}):
            self.assertEqual(player.selection_mode(), 'full')

    def test_source_only_disables_other_scoring_algorithms(self):
        sid = source_graph.register(self.con, 'youtube', 'radio', 'RD_GOOD', 'Good Radio')
        self.con.execute("insert into tracks(videoId,title,artists) values('goodTrack01','Song','Artist')")
        source_graph.link(self.con, 'goodTrack01', sid)
        self.con.commit()
        cands = [dict(videoId='goodTrack01', title='Song', artists='Artist', source='youtube_recommendations')]
        with patch.object(retention.jev_mood, 'score_adjustments', side_effect=AssertionError('jev must be disabled')), \
             patch.object(retention.intro, 'scores', side_effect=AssertionError('intro must be disabled')), \
             patch.object(retention.session_mood, 'adjustments', side_effect=AssertionError('session_mood must be disabled')), \
             patch.object(retention.bet_forecast, 'corrections', side_effect=AssertionError('bet_forecast must be disabled')), \
             patch.object(retention.diversity, 'vectors', side_effect=AssertionError('vectors must be disabled')):
            out = retention.pick(self.con, cands, 1, sampling=False, mode='source_only')
        self.assertEqual(len(out), 1)
        self.assertIn('source', out[0]['bet_contributions'])
        self.assertNotIn('jev', out[0]['bet_contributions'])
        self.assertNotIn('session_mood', out[0])
        self.assertIn('по источникам', out[0]['why_pick'])

    def test_exploration_picks_proven_radios_and_untried_source_over_newest_bad_playlist(self):
        bad_sid = source_graph.register(self.con, 'youtube', 'playlist', 'PL_BAD', 'Her Lies')
        good_sids = [
            source_graph.register(self.con, 'youtube', 'radio', f'RD_WIN_{i}', f'Winning Radio {i}')
            for i in range(3)
        ]
        fresh_sid = source_graph.register(self.con, 'youtube', 'mix', 'MX_FRESH', 'Fresh Mix')

        for i in range(8):
            vid = f'histBad000{i}'
            self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (vid, f'Bad {i}', f'BadArt {i}'))
            source_graph.link(self.con, vid, bad_sid)
            self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) values(?,?,?,'early',datetime('now'),-0.9)",
                             (vid, f'Bad {i}', f'BadArt {i}'))
        for r_idx, gsid in enumerate(good_sids):
            for j in range(5):
                vid = f'histWin{r_idx}00{j}'
                self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (vid, f'Win {r_idx}-{j}', f'WinArt {r_idx}-{j}'))
                source_graph.link(self.con, vid, gsid)
                self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) values(?,?,?,'done',datetime('now'),1.0)",
                                 (vid, f'Win {r_idx}-{j}', f'WinArt {r_idx}-{j}'))

        for i in range(40):
            vid = f'banaNew00{i:02d}'
            self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (vid, f'Banana {i}', f'Up {i}'))
            self.con.execute("insert into pool(videoId,title,artists,source) values(?,?,?,'youtube_recommendations')", (vid, f'Banana {i}', f'Up {i}'))
            source_graph.link(self.con, vid, bad_sid)
            self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,?)",
                             (vid, f'Banana {i}', f'Up {i}', 2000 + i))
        win_vids = set()
        for r_idx, gsid in enumerate(good_sids):
            for j in range(2):
                vid = f'winRdy{r_idx}000{j}'
                win_vids.add(vid)
                self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (vid, f'Great {r_idx}-{j}', f'GoodArt {r_idx}-{j}'))
                self.con.execute("insert into pool(videoId,title,artists,source) values(?,?,?,'youtube_recommendations')", (vid, f'Great {r_idx}-{j}', f'GoodArt {r_idx}-{j}'))
                source_graph.link(self.con, vid, gsid)
                self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,?)",
                                 (vid, f'Great {r_idx}-{j}', f'GoodArt {r_idx}-{j}', 100 + r_idx * 10 + j))
        fresh_vids = set()
        for j in range(2):
            vid = f'freshRd000{j}'
            fresh_vids.add(vid)
            self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (vid, f'Fresh {j}', f'FreshArt {j}'))
            self.con.execute("insert into pool(videoId,title,artists,source) values(?,?,?,'youtube_recommendations')", (vid, f'Fresh {j}', f'FreshArt {j}'))
            source_graph.link(self.con, vid, fresh_sid)
            self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,?)",
                             (vid, f'Fresh {j}', f'FreshArt {j}', 50 + j))
        self.con.commit()

        with patch.object(play_queue, 'trust_profile', return_value={'selection_trust': 30, 'selection_depth': 1, 'selection_metrics': {}}), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: tracks):
            view = player.next_tracks(current='curVid00001', view=True, explore=True)
        chosen = view['exploration']
        ids = [t['videoId'] for t in chosen]
        self.assertEqual(len(chosen), 4)
        self.assertFalse(any(v.startswith('banaNew') for v in ids), ids)
        self.assertEqual(sum(v in win_vids for v in ids), 3, ids)
        self.assertEqual(sum(v in fresh_vids for v in ids), 1, ids)

    def test_hierarchical_kind_prior_ranks_unseen_mix_above_unseen_artist_and_album(self):
        hist_mix = source_graph.register(self.con, 'youtube', 'mix', 'RD_OLD_MIX', 'Old Mix')
        hist_artist = source_graph.register(self.con, 'youtube', 'artist', 'UC_OLD_ART', 'Old Artist')
        for i in range(6):
            vm = f'hMix000000{i}'
            self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (vm, f'Mix {i}', f'MixArt {i}'))
            source_graph.link(self.con, vm, hist_mix)
            self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) values(?,?,?,'done',datetime('now'),0.9)",
                             (vm, f'Mix {i}', f'MixArt {i}'))
            va = f'hArt000000{i}'
            self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (va, f'Art {i}', f'DeepArt {i}'))
            source_graph.link(self.con, va, hist_artist)
            self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) values(?,?,?,'early',datetime('now'),-0.7)",
                             (va, f'Art {i}', f'DeepArt {i}'))

        new_mix = source_graph.register(self.con, 'youtube', 'mix', 'RD_NEW_MIX', 'Unseen Mix')
        new_artist = source_graph.register(self.con, 'youtube', 'artist', 'UC_NEW_ART', 'Unseen Artist')
        self.con.execute("insert into tracks(videoId,title,artists) values('candMix0001','Mix Song','Nobody B')")
        self.con.execute("insert into tracks(videoId,title,artists) values('candArt0001','Deep Song','Nobody A')")
        source_graph.link(self.con, 'candMix0001', new_mix)
        source_graph.link(self.con, 'candArt0001', new_artist)
        self.con.commit()

        cands = [
            dict(videoId='candArt0001', title='Deep Song', artists='Nobody A', source='youtube_recommendations'),
            dict(videoId='candMix0001', title='Mix Song', artists='Nobody B', source='youtube_recommendations'),
        ]
        out = retention.pick(self.con, cands, 2, sampling=False, mode='source_only')
        self.assertEqual([t['videoId'] for t in out], ['candMix0001', 'candArt0001'])
        self.assertGreater(out[0]['bet_score'], out[1]['bet_score'])
        self.assertEqual(out[0]['bet_components']['source_n'], 0)
        self.assertIn('source_prior', out[0]['bet_components'])
        self.assertIn('youtube/mix', out[0]['why_pick'])

    def test_parent_shelf_prior_ranks_unseen_child_of_winning_shelf_first(self):
        self.con.execute('''create table if not exists recommendation_source_edges(
            parent_id text not null, child_id text not null, first_seen real not null, last_seen real not null,
            primary key(parent_id,child_id))''')
        good_shelf = source_graph.register(self.con, 'youtube', 'recommendations', 'home:Good Shelf', 'Good Shelf')
        bad_shelf = source_graph.register(self.con, 'youtube', 'recommendations', 'home:Bad Shelf', 'Bad Shelf')
        hist_good_pl = source_graph.register(self.con, 'youtube', 'playlist', 'PL_HIST_G', 'Hist Good PL')
        hist_bad_pl = source_graph.register(self.con, 'youtube', 'playlist', 'PL_HIST_B', 'Hist Bad PL')
        new_good_pl = source_graph.register(self.con, 'youtube', 'playlist', 'PL_NEW_G', 'New Good PL')
        new_bad_pl = source_graph.register(self.con, 'youtube', 'playlist', 'PL_NEW_B', 'New Bad PL')
        self.con.executemany("insert into recommendation_source_edges values(?,?,0,0)", [
            (good_shelf, hist_good_pl), (good_shelf, new_good_pl),
            (bad_shelf, hist_bad_pl), (bad_shelf, new_bad_pl),
        ])
        for i in range(5):
            vg, vb = f'pGood00000{i}', f'pBad000000{i}'
            self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (vg, f'G{i}', f'GA{i}'))
            self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (vb, f'B{i}', f'BA{i}'))
            source_graph.link(self.con, vg, hist_good_pl)
            source_graph.link(self.con, vb, hist_bad_pl)
            self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) values(?,?,?,'done',datetime('now'),0.9)",
                             (vg, f'G{i}', f'GA{i}'))
            self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) values(?,?,?,'early',datetime('now'),-0.9)",
                             (vb, f'B{i}', f'BA{i}'))
        self.con.execute("insert into tracks(videoId,title,artists) values('candGoodSh1','From Good Shelf','Art Y')")
        self.con.execute("insert into tracks(videoId,title,artists) values('candBadSh01','From Bad Shelf','Art X')")
        source_graph.link(self.con, 'candGoodSh1', new_good_pl)
        source_graph.link(self.con, 'candBadSh01', new_bad_pl)
        self.con.commit()

        cands = [
            dict(videoId='candBadSh01', title='From Bad Shelf', artists='Art X', source='youtube_recommendations'),
            dict(videoId='candGoodSh1', title='From Good Shelf', artists='Art Y', source='youtube_recommendations'),
        ]
        out = retention.pick(self.con, cands, 2, sampling=False, mode='source_only')
        self.assertEqual([t['videoId'] for t in out], ['candGoodSh1', 'candBadSh01'])
        self.assertIn('Good Shelf', out[0]['why_pick'])

    def test_direct_negative_source_history_still_overrides_positive_kind_prior(self):
        good_mix = source_graph.register(self.con, 'youtube', 'mix', 'RD_GREAT', 'Great Mix')
        bad_mix = source_graph.register(self.con, 'youtube', 'mix', 'RD_BAD', 'Bad Mix')
        unseen_mix = source_graph.register(self.con, 'youtube', 'mix', 'RD_UNSEEN', 'Unseen Mix')
        for i in range(10):
            v = f'gMix00000{i:02d}'
            self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (v, f'G{i}', f'GA{i}'))
            source_graph.link(self.con, v, good_mix)
            self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) values(?,?,?,'done',datetime('now'),1.0)",
                             (v, f'G{i}', f'GA{i}'))
        for i in range(6):
            v = f'bMix00000{i:02d}'
            self.con.execute("insert into tracks(videoId,title,artists) values(?,?,?)", (v, f'B{i}', f'BA{i}'))
            source_graph.link(self.con, v, bad_mix)
            self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) values(?,?,?,'early',datetime('now'),-0.9)",
                             (v, f'B{i}', f'BA{i}'))
        self.con.execute("insert into tracks(videoId,title,artists) values('candBadMix1','Bad Mix Song','Art 1')")
        self.con.execute("insert into tracks(videoId,title,artists) values('candNewMix1','New Mix Song','Art 2')")
        source_graph.link(self.con, 'candBadMix1', bad_mix)
        source_graph.link(self.con, 'candNewMix1', unseen_mix)
        self.con.commit()

        cands = [
            dict(videoId='candBadMix1', title='Bad Mix Song', artists='Art 1', source='youtube_recommendations'),
            dict(videoId='candNewMix1', title='New Mix Song', artists='Art 2', source='youtube_recommendations'),
        ]
        out = retention.pick(self.con, cands, 2, sampling=False, mode='source_only')
        self.assertEqual([t['videoId'] for t in out], ['candNewMix1', 'candBadMix1'])
        self.assertGreater(out[0]['bet_score'], out[1]['bet_score'])


HOLD = 5        # seconds a pick held in its whole read of the history goes on after an event is sent, unless it returned
PROMPT = 1      # an event has to be recorded within this many seconds, whatever the pick is doing
PATIENCE = 120  # for steps the tests do not time: a loaded machine can take seconds to open a file
ARTISTS = ('Ann, Bo', 'Ann & Bo', 'Ann', 'Cy', 'Dee, Ann', '', None)
POOL_SOURCES = ('', 'youtube_recommendations', None, 'feed:one', 'search:two')
OLD_TOP_SOURCES = """
    select ts.source_id, (sum(p.reward) + 0.0) / (count(*) + 3.0)
    from plays p
    join track_sources ts on ts.videoId = p.videoId
    join sources s on s.source_id = ts.source_id
    where p.reward is not null and coalesce(p.outcome, '') != 'unheard' and s.kind != 'historical'
    group by ts.source_id
    having count(*) >= 2 and avg(p.reward) > 0.1
    order by (sum(p.reward) + 0.0) / (count(*) + 3.0) desc
"""


def old_top_source_candidates(con, blocked, limit=48, per_source=4):
    """player._top_source_candidates() as it was before #83, when one query ranked the sources: the reference order."""
    out, seen = [], set()
    for sid, _ in con.execute(OLD_TOP_SOURCES + ' limit 16').fetchall():
        rows = con.execute("""
            select a.videoId, a.title, a.artists
            from track_sources ts
            join local_audio a on a.videoId = ts.videoId
            left join disliked d on d.videoId = a.videoId
            where ts.source_id = ? and a.state = 'ready' and a.retained = 0 and d.videoId is null
            order by a.updated desc
            limit ?
        """, (sid, per_source * 3)).fetchall()
        taken = 0
        for vid, title, artists in rows:
            if vid in blocked or vid in seen:
                continue
            seen.add(vid)
            out.append((vid, title, artists))
            taken += 1
            if taken >= per_source or len(out) >= limit:
                break
        if len(out) >= limit:
            break
    return out


class SourceHistoryMemoTests(unittest.TestCase):
    """#83: pick_by_source() and the top-source candidates take the play history per source from memory. It is read
    whole once, on a connection of its own and without the database lock; each new play is added by keyed reads of its
    own rows. The picks are those a whole read gives, and an event never waits for a whole read."""

    def setUp(self):
        cache = ROOT / 'cache'
        cache.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix='test-source-memo-', dir=cache)
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / 'music.sqlite'
        self.enterContext(patch.object(music, 'DB', str(self.db_path)))
        self.enterContext(patch.object(music, 'log'))
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        music.pool_table(self.con)
        self.con.commit()
        self.reads = []   # the thread of each whole read of the play history (retention._source_history)
        whole = self.whole = retention._source_history

        def counted(con):
            self.reads.append(threading.current_thread().name)
            return whole(con)
        self.enterContext(patch.object(retention, '_source_history', counted))
        self.copies = itertools.count()
        self.rnd = random.Random(83)

    # ---- a synthetic library with a history ----

    def track(self, vid, sources=(), ready=None, pool=False, artists='Fixture'):
        self.con.execute('insert into tracks(videoId,title,artists) values(?,?,?)', (vid, 'T ' + vid, artists))
        for sid in sources:
            source_graph.link(self.con, vid, sid)
        if ready is not None:
            self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,?)",
                             (vid, 'T ' + vid, artists, ready))
        if pool:
            self.con.execute('insert into pool(videoId,title,artists,source) values(?,?,?,?)',
                             (vid, 'T ' + vid, artists, self.rnd.choice(POOL_SOURCES)))

    def play(self, vid, outcome=None, reward=None, artists=...):
        """A row of plays as player.on_event writes one; outcome, reward and artists drawn when not given."""
        outcome = outcome or self.rnd.choice(('done', 'early', 'alt_x', 'unheard'))
        if reward is None and outcome != 'unheard':
            reward = self.rnd.choice((1.0, -0.9, 0.57, 0.12, -0.6, None, round(self.rnd.uniform(-1, 1), 4)))
        artists = self.rnd.choice(ARTISTS) if artists is ... else artists
        self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) values(?,'x',?,?,datetime('now'),?)",
                         (vid, artists, outcome, reward))

    def history(self):
        """Sources of every kind on three platforms, shelves over them (one shelf has no sources row), tracks linked to
        one to three sources (some also to a source id with no row), pool sources, artists written in several ways,
        plays of every outcome, twenty radios that tie at the top, and 24 ready candidates."""
        con, rnd = self.con, self.rnd
        con.execute('''create table if not exists recommendation_source_edges(
            parent_id text not null, child_id text not null, first_seen real not null, last_seen real not null,
            primary key(parent_id,child_id))''')
        kinds = ('radio', 'mix', 'playlist', 'artist', 'album', 'search', 'historical')
        sources = [source_graph.register(con, platform, kind, f'{platform}:{kind}', None if i % 5 == 0 else f'{kind} {i}')
                   for i, (platform, kind) in enumerate(itertools.product(('youtube', 'spotify', 'soundcloud'), kinds))]
        shelves = [source_graph.register(con, 'youtube', 'recommendations', f'home:{i}', f'Shelf {i}') for i in range(4)]
        dangling = 'd' * 64
        for child in sources + [dangling]:
            for shelf in rnd.sample(shelves + ['f' * 64], rnd.randint(0, 2)):
                con.execute('insert into recommendation_source_edges values(?,?,0,0)', (shelf, child))
        self.heard = [f'hist{i:07d}' for i in range(90)]
        for i, vid in enumerate(self.heard):
            self.track(vid, rnd.sample(sources, rnd.randint(1, 3)), pool=i % 3 == 0, artists=rnd.choice(ARTISTS))
            if i % 7 == 0:
                con.execute('insert into track_sources(videoId,source_id) values(?,?)', (vid, dangling))
        ties = [source_graph.register(con, 'youtube', 'radio', f'tie:{i}', f'Tie {i}') for i in range(20)]
        for i, sid in enumerate(ties):
            for j in range(2):
                self.track(f'tieP{i:02d}{j:05d}', [sid])
                self.play(f'tieP{i:02d}{j:05d}', 'done', 1.0, f'Tie {i}')
            self.track(f'tieR{i:02d}00000', [sid], ready=i)
        for _ in range(150):
            self.play(rnd.choice(self.heard))
        self.cands = []
        for i in range(24):
            vid, artists = f'cand{i:07d}', rnd.choice(ARTISTS) or ''
            self.track(vid, rnd.sample(sources + ties, rnd.randint(0, 2)), ready=100 + i, pool=True, artists=artists)
            self.cands.append(dict(videoId=vid, title='T ' + vid, artists=artists, source=rnd.choice(POOL_SOURCES) or ''))
        con.commit()

    def new_plays(self, count):
        """More plays: of tracks with a history, of candidates, of a track no source knows, a row without a videoId,
        and an unheard row with a reward (which no history counts)."""
        for _ in range(count):
            self.play(self.rnd.choice(self.heard + [c['videoId'] for c in self.cands] + ['unknown0001', None]))
        self.play(self.rnd.choice(self.heard), 'unheard', 0.5)
        self.con.commit()

    # ---- what a pick gives ----

    def picks(self, con=None):
        out = retention.pick(con or self.con, [dict(c) for c in self.cands], len(self.cands), sampling=False,
                             mode='source_only')
        return [(t['videoId'], t['bet_score'], t['why_pick'], t['bet_components']) for t in out]

    def top(self, con=None, old=False):
        with music._lock:
            return (old_top_source_candidates if old else player._top_source_candidates)(con or self.con, set())

    def fresh(self, what):
        """what(con) on a copy of the database made now, on a connection of its own: no memory has seen that copy, so
        its play history is read whole, as every pick read it before #83."""
        target = Path(self.tmp.name) / f'copy-{next(self.copies)}.sqlite'
        with closing(sqlite3.connect(target)) as copy:
            self.con.backup(copy)
        with closing(sqlite3.connect(target)) as con:
            return what(con)

    def traced(self, what):
        statements = []
        self.con.set_trace_callback(statements.append)
        try:
            return what(), statements
        finally:
            self.con.set_trace_callback(None)

    # ---- the tests ----

    def test_a_second_pick_reads_no_history_and_a_new_play_only_its_own_rows(self):
        self.history()
        first = self.picks()
        self.assertEqual(len(self.reads), 1)
        second, statements = self.traced(self.picks)
        self.assertEqual(second, first)
        self.assertEqual(len(self.reads), 1, 'the second pick read the whole play history again')
        self.assertEqual([s for s in statements if 'sum(p.reward)' in s], [])

        self.new_plays(3)
        third, statements = self.traced(self.picks)
        self.assertEqual(len(self.reads), 1, 'new plays made the pick read the whole play history again')
        self.assertEqual([s for s in statements if 'sum(p.reward)' in s], [])
        plays = [s for s in statements if re.search(r'\bfrom plays\b', s)]
        self.assertTrue(plays)
        for statement in plays:   # each read of plays goes by its id, never through the whole table
            plan = [row[3] for row in self.con.execute('explain query plan ' + statement)]
            self.assertEqual([step for step in plan if re.match(r'SCAN (plays|p)\b', step)], [], (statement, plan))
        self.assertNotEqual(third, second)   # the new plays count at once
        self.assertEqual(third, self.fresh(self.picks))

    def test_picks_and_top_sources_from_memory_are_those_of_a_whole_read(self):
        self.history()
        ranked = self.con.execute(OLD_TOP_SOURCES).fetchall()
        self.assertGreater(len(ranked), 16)
        self.assertEqual(ranked[15][1], ranked[16][1])   # the cut at 16 falls among ties: their order counts
        for batch in range(4):
            if batch:
                self.new_plays(5 * batch)
            picks, top = self.picks(), self.top()
            self.assertEqual(picks, self.fresh(self.picks), f'batch {batch}')
            self.assertEqual(top, self.top(old=True), f'batch {batch}')
            self.assertEqual(top, self.fresh(self.top), f'batch {batch}')
            self.assertTrue(top)

    def test_the_memory_holds_the_counts_and_sums_of_a_whole_read(self):
        self.history()
        self.picks()
        for _ in range(3):
            self.new_plays(7)
            with music._lock:
                kept = retention.source_history(self.con)
            whole = self.whole(self.con)
            self.assertAlmostEqual(kept[0], whole[0], places=12)
            for got, expected in zip(kept[1:], whole[1:]):
                self.assertEqual(got.keys(), expected.keys())
                for key, (count, total, *labels) in expected.items():
                    self.assertEqual(got[key][0], count, key)
                    self.assertAlmostEqual(got[key][1], total, places=9, msg=key)
                    self.assertEqual(list(got[key][2:]), labels, key)
        self.assertEqual(len(self.reads), 1)

    def test_a_start_is_recorded_while_a_pick_reads_the_whole_history(self):
        self.history()
        self.enterContext(patch.object(player.local_audio, 'finish'))
        play_queue.append(self.con, [dict(self.cands[0])], 1)
        self.con.commit()
        queued = play_queue.snapshot(self.con)[0]
        reached, resume, picked = threading.Event(), threading.Event(), []
        counted = retention._source_history

        def held(con):
            if not reached.is_set():
                reached.set()
                resume.wait(PATIENCE)
            return counted(con)

        def pick():
            with closing(music.db()) as con:
                picked.append(retention.pick(con, [dict(c) for c in self.cands], 3, lock=music._lock, sampling=False,
                                             mode='source_only'))
        with patch.object(retention, '_source_history', held):
            picker = threading.Thread(target=pick)
            picker.start()
            self.addCleanup(picker.join, PATIENCE)
            self.addCleanup(resume.set)   # a failed test must not leave the pick waiting
            self.assertTrue(reached.wait(PATIENCE))
            gives_up = threading.Timer(HOLD, resume.set)
            gives_up.start()
            began = time.monotonic()
            try:
                player.on_event(dict(queued, kind='start'))
                waited = time.monotonic() - began
            finally:
                gives_up.cancel()
                resume.set()
            picker.join(PATIENCE)
        self.assertLess(waited, PROMPT, 'the start waited for the whole read of the play history')
        self.assertEqual(self.con.execute('select count(*) from served where videoId=?',
                                          (queued['videoId'],)).fetchone()[0], 1)
        self.assertEqual(len(picked[0]), 3)

    def test_a_new_source_of_a_played_track_comes_in_with_a_background_read(self):
        self.history()
        late = source_graph.register(self.con, 'youtube', 'radio', 'late:radio', 'Late Radio')
        source_graph.link(self.con, self.cands[-1]['videoId'], late)
        self.con.commit()
        before = self.picks()
        source_graph.link(self.con, 'tieP0000000', late)   # heard to the end twice, now found on that radio too
        self.con.commit()
        with patch.object(retention, 'SOURCE_HISTORY_REFRESH_S', 0.0):
            stale = self.picks()
            retention._refreshes[retention._database(self.con)].join(PATIENCE)
        self.assertEqual(stale, before)   # from memory at once, while a read in the background brings the link in
        self.assertEqual(self.reads, ['MainThread', 'music-source-history'])
        after = self.picks()
        self.assertNotEqual(after, before)
        self.assertEqual(after, self.fresh(self.picks))

    def test_the_worker_reads_the_history_at_start_and_the_first_pick_finds_it(self):
        import server
        import worker
        with patch.object(worker, '_thread') as thread, patch.object(server, 'open_server'), \
                patch.object(worker, '_start_volume_owner'):   # no real volume owner left running (#285)
            worker._start_background_jobs(server.WORKER_STARTED)   # the start time as it is (#89)
        self.assertIn((retention.warm_source_history, 'music-source-history', (music.DB,)),
                      [call.args for call in thread.call_args_list])
        self.history()
        retention.warm_source_history(music.DB)   # what that thread runs
        self.assertEqual(len(self.reads), 1)
        _, statements = self.traced(self.picks)
        self.assertEqual(len(self.reads), 1, 'the first pick read the whole play history although the worker had')
        self.assertEqual([s for s in statements if 'sum(p.reward)' in s], [])

    def test_plays_emptied_are_read_whole_again(self):
        self.history()
        before = self.picks()
        self.con.execute('delete from plays')   # data_scopes.py forget-private
        self.con.commit()
        emptied = self.picks()
        self.assertNotEqual(emptied, before)
        self.assertEqual(emptied, self.fresh(self.picks))
        self.new_plays(4)
        self.assertEqual(self.picks(), self.fresh(self.picks))

    def test_a_database_in_memory_is_read_whole_each_time(self):
        self.history()
        with closing(sqlite3.connect(':memory:')) as con:
            self.con.backup(con)
            self.assertEqual(self.picks(con), self.fresh(self.picks))
            self.assertEqual(self.picks(con), self.fresh(self.picks))


if __name__ == '__main__':
    unittest.main()
