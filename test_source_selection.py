"""Unit tests for M69 source-only live selection (other scoring algorithms disabled)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import music
import play_queue
import player
import retention
import source_graph


class SourceOnlySelectionTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).parent / 'cache'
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


if __name__ == '__main__':
    unittest.main()
