"""Issue #447: vocals count against a track in the live picks (retention.pick_by_source), by a penalty learned from
the listener's own plays (rules/vocal), and the worker stores the evidence in the background (worker.label_vocals)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import music
import player
import retention
import source_graph
import worker
from rules import vocal
from tests.paths import ROOT


class VocalScoreTests(unittest.TestCase):
    def test_scores_come_from_stored_evidence_only(self):
        self.assertIsNone(vocal.quick_score('Jack', None), 'nothing known: no score, no penalty')
        self.assertEqual(vocal.quick_score('Song', 1200), 0.9)
        self.assertEqual(vocal.quick_score('Track', 0), 0.1)
        self.assertEqual(vocal.quick_score('A feat. B', None), 0.8)
        self.assertEqual(vocal.quick_score('Song (Instrumental)', None), 0.0)
        self.assertEqual(vocal.quick_score('Song (Instrumental)', 1200), 0.4)
        self.assertEqual(vocal.quick_score('Track', None, verdict='vocal'), 0.8, 'heard or tagged vocal')
        self.assertEqual(vocal.quick_score('A feat. B', 0, vocal_score=0.3), 0.3, 'assess() already weighed the title')

    def test_the_penalty_costs_nothing_for_instrumentals_and_the_whole_gap_for_a_song(self):
        self.assertEqual(vocal.penalty(None, 0.3), 0.0)
        self.assertEqual(vocal.penalty(0.1, 0.3), 0.0)
        self.assertAlmostEqual(vocal.penalty(0.9, 0.3), 0.3)
        self.assertAlmostEqual(vocal.penalty(0.6, 0.3), 0.15)

    def test_the_gap_learns_from_the_listener_and_never_flips(self):
        self.assertEqual(vocal.learned_gap([]), (vocal.PRIOR_GAP, 0, 0), 'the owner\'s word until there are plays')
        skipped_songs = [(-0.8, 0.9)] * 60 + [(0.7, 0.1)] * 60
        self.assertEqual(vocal.learned_gap(skipped_songs)[0], vocal.MAX_GAP)
        kept_songs = [(0.9, 0.9)] * 200 + [(0.1, 0.1)] * 200
        self.assertEqual(vocal.learned_gap(kept_songs)[0], vocal.MIN_GAP, 'a few lucky songs cannot make vocals a plus')
        gap, sung, plain = vocal.learned_gap([(0.0, 0.9)] * 20 + [(0.5, 0.1)] * 20)
        self.assertAlmostEqual(gap, (20 * 0.5 + vocal.PRIOR_PLAYS * vocal.PRIOR_GAP) / (20 + vocal.PRIOR_PLAYS))
        self.assertEqual((sung, plain), (20, 20))


class VocalPickTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / 'cache'
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix='test-vocal-sel-', dir=cache)
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(music, 'DB', str(Path(tmp.name) / 'music.sqlite')))
        self.enterContext(patch.object(retention, '_vocal_gap_memo', None))
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        music.plays_table(self.con)
        music.pool_table(self.con)
        sid = source_graph.register(self.con, 'youtube', 'radio', 'RD_SAME', 'Same Radio')
        for vid, title, lyrics in (('songTrack01', 'A Song', 1500), ('instrTrack1', 'A Tune', 0),
                                   ('unknownTrk1', 'Unknown', None)):
            self.con.execute('insert into tracks(videoId,title,artists,lyrics_chars) values(?,?,?,?)',
                             (vid, title, 'Artist ' + vid, lyrics))
            source_graph.link(self.con, vid, sid)
        self.con.commit()

    def cands(self):
        return [dict(videoId=v, title=v, artists='Artist ' + v, source='youtube_recommendations')
                for v in ('songTrack01', 'unknownTrk1', 'instrTrack1')]

    def test_a_known_vocal_track_ranks_below_otherwise_equal_tracks(self):
        out = retention.pick(self.con, self.cands(), 3, sampling=False, mode='source_only')
        order = [t['videoId'] for t in out]
        self.assertEqual(order[-1], 'songTrack01')
        song = out[-1]
        self.assertAlmostEqual(song['bet_components']['vocal'], -vocal.PRIOR_GAP)
        self.assertIn(f'вокал −{vocal.PRIOR_GAP:.2f}', song['why_pick'])
        self.assertNotIn('vocal', out[0]['bet_components'])

    def test_the_penalty_grows_with_the_listeners_skips_of_vocal_tracks(self):
        for i in range(40):
            for vid, title, lyrics, reward in ((f'sung{i:07d}', 'Sung', 900, -0.9), (f'tune{i:07d}', 'Tune', 0, 0.8)):
                self.con.execute('insert into tracks(videoId,title,artists,lyrics_chars) values(?,?,?,?)',
                                 (vid, title, 'Other', lyrics))
                self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) "
                                 "values(?,?,?,'early',datetime('now'),?)", (vid, title, 'Other', reward))
        self.con.commit()
        out = retention.pick(self.con, self.cands(), 3, sampling=False, mode='source_only')
        song = next(t for t in out if t['videoId'] == 'songTrack01')
        self.assertLess(song['bet_components']['vocal'], -0.5)

    def test_a_broken_vocal_record_never_stops_a_pick(self):
        with patch.object(vocal, 'known', side_effect=TypeError('broken')):
            out = retention.pick(self.con, self.cands(), 3, sampling=False, mode='source_only')
        self.assertEqual(len(out), 3)
        self.assertTrue(all('vocal' not in t['bet_components'] for t in out))

    def test_the_pick_never_asks_the_network(self):
        with patch.object(vocal.evidence, 'lyrics_chars', side_effect=AssertionError('no network in a pick')):
            retention.pick(self.con, self.cands(), 3, sampling=False, mode='source_only')


class VocalLabelTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / 'cache'
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix='test-vocal-label-', dir=cache)
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(music, 'DB', str(Path(tmp.name) / 'music.sqlite')))
        self.enterContext(patch.object(music, 'log'))
        self.con = music.db()
        self.addCleanup(self.con.close)
        music.plays_table(self.con)
        self.con.execute("insert into tracks(videoId,title,lyrics_chars) values('doneTrack01','Done',0)")
        for vid in ('olderPlay01', 'doneTrack01', 'latestPlay1'):
            self.con.execute("insert into plays(videoId,outcome,at) values(?,'done',datetime('now'))", (vid,))
        self.con.commit()

    def test_played_tracks_are_labelled_first_then_the_recordings_held_locally(self):
        asked = []
        def lyrics(vid):
            asked.append(vid)
            return 800 if vid == 'latestPlay1' else 0
        with patch('drive_audio.cached_recordings', return_value={'heldTrack01': {}, 'olderPlay01': {}}):
            done = worker.label_vocals(self.con, sleep=lambda s: None, lyrics=lyrics)
        self.assertEqual(asked, ['latestPlay1', 'olderPlay01', 'heldTrack01'], 'newest play first, nothing twice')
        self.assertEqual(done, (3, 1, False))
        self.assertEqual(vocal.known(self.con, ['latestPlay1', 'heldTrack01']), {'latestPlay1': 0.9, 'heldTrack01': 0.1})
        with patch('drive_audio.cached_recordings', return_value={}):
            self.assertEqual(worker.label_vocals(self.con, sleep=lambda s: None, lyrics=lyrics), (0, 0, False))

    def test_a_failed_lookup_pauses_the_round_and_stores_nothing(self):
        def lyrics(vid):
            raise OSError('YouTube Music refused')
        with patch('drive_audio.cached_recordings', return_value={}):
            self.assertEqual(worker.label_vocals(self.con, sleep=lambda s: None, lyrics=lyrics), (0, 0, True))
        self.assertEqual(vocal.unlabelled(self.con, ['latestPlay1', 'olderPlay01']), ['latestPlay1', 'olderPlay01'])

    def test_only_youtube_ids_are_looked_up(self):
        self.assertEqual(vocal.unlabelled(self.con, ['sp:abc', 'sc:1', 'tt:2', 'latestPlay1', 'latestPlay1']),
                         ['latestPlay1'])


if __name__ == '__main__':
    unittest.main()
