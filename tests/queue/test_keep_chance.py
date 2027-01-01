"""Issue #469: the timeline shows the chance that the listener keeps a track (reward 1: heard through or liked),
fitted on their own plays from the bet (retention.keep_fit, Platt scaling), because the raw bets ran about 20 points
above what the tracks then earned. Too few plays or a broken fit give no chance, and a pick goes on."""
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import music
import play_queue
import player
import retention
import source_graph
from tests.paths import ROOT


def plays(count, chance_at, seed=7):
    rng = random.Random(seed)
    out = []
    for _ in range(count):
        bet = rng.uniform(-0.2, 1.0)
        out.append((bet, 1.0 if rng.random() < chance_at(bet) else -0.6))
    return out


class KeepFitTests(unittest.TestCase):
    def test_too_few_plays_give_no_chance(self):
        self.assertIsNone(retention.keep_fit(plays(retention.KEEP_MIN_PLAYS - 1, lambda bet: 0.5)))
        self.assertIsNone(retention.keep_chance(None, 0.5))

    def test_inflated_bets_come_out_at_the_rate_the_tracks_are_kept(self):
        # The live picture on 2026-12-31: bets around 85 points (raw 0.7) while half the tracks were kept.
        pairs = [(0.7, 1.0 if i % 2 else -0.4) for i in range(200)]
        self.assertAlmostEqual(retention.keep_chance(retention.keep_fit(pairs), 0.7), 0.5, delta=0.02)

    def test_the_mean_chance_matches_the_kept_share_and_higher_bets_get_more(self):
        pairs = plays(300, lambda bet: 0.2 + 0.5 * max(0.0, bet))
        fit = retention.keep_fit(pairs)
        weights = [0.5 ** (i / retention.KEEP_HALF_LIFE) for i in range(len(pairs))]
        chances = [retention.keep_chance(fit, bet) for bet, _ in pairs]
        kept = sum(w for w, (_, reward) in zip(weights, pairs) if reward >= 1) / sum(weights)
        mean = sum(w * c for w, c in zip(weights, chances)) / sum(weights)
        self.assertAlmostEqual(mean, kept, delta=0.02, msg='the recency-weighted kept share')
        self.assertGreater(retention.keep_chance(fit, 0.9), retention.keep_chance(fit, 0.0))

    def test_only_a_track_heard_through_or_liked_counts_as_kept(self):
        # A reward of 0.57 (about a minute heard) is not kept: only reward 1 is.
        pairs = ([(0.5, 0.57)] * 2 + [(0.5, 1.0)] + [(0.5, 0.57)] * 2) * 10   # one in five kept, spread evenly
        self.assertAlmostEqual(retention.keep_chance(retention.keep_fit(pairs), 0.5), 0.2, delta=0.02)

    def test_separable_plays_keep_a_finite_slope_and_no_sure_chance(self):
        pairs = [(-0.5, -0.6)] * 40 + [(0.5, 1.0)] * 40
        a, b = retention.keep_fit(pairs)
        self.assertLess(abs(b), 10, 'the ridge holds the slope')
        self.assertLessEqual(retention.keep_chance((a, b), 1.0), 1 - retention.KEEP_FLOOR)
        self.assertGreaterEqual(retention.keep_chance(retention.keep_fit([(0.5, -0.6)] * 40), 0.5), retention.KEEP_FLOOR)

    def test_the_chance_follows_how_the_listener_listens_now(self):
        # #537, the live picture on 2027-01-01: a third kept the day before, then a skim that kept 2 of the last 50.
        # Newest first, as keep_calibration reads them.
        pairs = plays(50, lambda bet: 0.04, seed=3) + plays(250, lambda bet: 0.3, seed=4)
        chance = retention.keep_chance(retention.keep_fit(pairs), 0.5)
        self.assertLess(chance, 0.12, 'single digits while skimming, not the 25% of the last 300 plays')
        settled = plays(40, lambda bet: 0.5, seed=5) + pairs
        self.assertGreater(retention.keep_chance(retention.keep_fit(settled), 0.5), 0.3,
                           'and up again within a few dozen plays heard through')

    def test_with_little_known_about_a_track_the_chance_is_even(self):
        # The owner, 2027-01-01 (#537): much uncertainty means 50/50, not the listener's usual share.
        fit = retention.keep_fit(plays(300, lambda bet: 0.05))
        self.assertEqual(retention.keep_chance(fit, 0.5, evidence=0), 0.5)
        few, some, many = (retention.keep_chance(fit, 0.5, evidence=n) for n in (5, 20, 400))
        self.assertGreater(few, some)
        self.assertAlmostEqual(some, (0.5 + retention.keep_chance(fit, 0.5)) / 2, delta=0.001, msg='halfway at 20 plays')
        self.assertLess(many, 0.1, 'a well-known source shows the fitted chance')
        self.assertEqual(retention.keep_chance(fit, 0.5, evidence=None), retention.keep_chance(fit, 0.5))

    def test_odd_rows_are_skipped_not_fatal(self):
        pairs = plays(40, lambda bet: 0.5) + [(None, 1.0), ('x', 1.0), (float('nan'), 1.0), (0.5, None)]
        self.assertIsNotNone(retention.keep_fit(pairs))


class KeepChancePickTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / 'cache'
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix='test-keep-chance-', dir=cache)
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(music, 'DB', str(Path(tmp.name) / 'music.sqlite')))
        retention._keep_memo.clear()
        self.addCleanup(retention._keep_memo.clear)
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        music.plays_table(self.con)
        retention.table(self.con)
        sid = source_graph.register(self.con, 'youtube', 'radio', 'RD_SAME', 'Same Radio')
        for vid in ('trackAAAA01', 'trackBBBB02'):
            self.con.execute('insert into tracks(videoId,title,artists) values(?,?,?)', (vid, vid, 'Artist ' + vid))
            source_graph.link(self.con, vid, sid)
        self.con.commit()

    def cands(self):
        return [dict(videoId=v, title=v, artists='Artist ' + v, source='youtube_recommendations')
                for v in ('trackAAAA01', 'trackBBBB02')]

    def add_plays(self, pairs):
        self.con.executemany("insert into plays(videoId,title,artists,outcome,at,reward,bet_score) "
                             "values('pastTrack01','Past','Someone','done',datetime('now'),?,?)",
                             [(reward, bet) for bet, reward in pairs])
        self.con.commit()

    def test_picks_carry_the_chance_once_enough_plays_have_a_bet(self):
        out = retention.pick(self.con, self.cands(), 2, sampling=False, mode='source_only')
        self.assertFalse(any('keep_chance' in t for t in out), 'no plays yet: no chance')
        self.add_plays([(0.7, 1.0 if i % 2 else -0.4) for i in range(60)])
        out = retention.pick(self.con, self.cands(), 2, sampling=False, mode='source_only')
        for t in out:
            self.assertEqual(t['keep_chance'], retention.keep_chance(retention.keep_calibration(self.con), t['bet_score'],
                                                                     t['bet_components']['source_n']))
            self.assertTrue(0.0 < t['keep_chance'] < 1.0)

    def test_a_track_from_an_unheard_source_shows_even_odds(self):
        self.add_plays(plays(60, lambda bet: 0.05))   # past plays of another track, whose source these do not share
        out = retention.pick(self.con, self.cands(), 2, sampling=False, mode='source_only')
        self.assertEqual([t['bet_components']['source_n'] for t in out], [0, 0])
        self.assertEqual([t['keep_chance'] for t in out], [0.5, 0.5])

    def test_the_full_scorer_carries_it_too(self):
        self.add_plays(plays(60, lambda bet: 0.5))
        out = retention.pick(self.con, self.cands(), 2, sampling=False, mode='full')
        self.assertTrue(all('keep_chance' in t for t in out))

    def test_a_broken_calibration_never_stops_a_pick(self):
        self.add_plays(plays(60, lambda bet: 0.5))
        with patch.object(retention, 'keep_calibration', side_effect=TypeError('broken')):
            out = retention.pick(self.con, self.cands(), 2, sampling=False, mode='source_only')
        self.assertEqual(len(out), 2)
        self.assertFalse(any('keep_chance' in t for t in out))

    def test_the_latest_plays_in_the_database_set_the_level(self):
        # Review of #537: the fit needs its plays newest first, as keep_calibration reads them by id.
        self.add_plays(plays(250, lambda bet: 0.3, seed=4))
        self.add_plays(plays(50, lambda bet: 0.04, seed=3))   # inserted last: the newest
        self.assertLess(retention.keep_chance(retention.keep_calibration(self.con), 0.5), 0.12)

    def test_the_fit_is_learned_again_only_after_a_new_play(self):
        self.add_plays(plays(60, lambda bet: 0.5))
        first = retention.keep_calibration(self.con)
        with patch.object(retention, 'keep_fit', side_effect=AssertionError('fitted again')):
            self.assertEqual(retention.keep_calibration(self.con), first)
        self.add_plays([(0.9, 1.0)])
        self.assertNotEqual(retention.keep_calibration(self.con), first)

    def test_repricing_keeps_the_chance_current(self):
        play_queue.ensure(self.con)
        self.assertTrue(play_queue.append(self.con, [dict(videoId='trackAAAA01', bet_score=0.5, keep_chance=0.6)], 1))
        queued = play_queue.snapshot(self.con)[0]
        play_queue.reprice(self.con, [dict(queued, keep_chance=0.4)], 'k1')
        self.assertEqual(play_queue.snapshot(self.con)[0]['keep_chance'], 0.4)
        cleared = dict(queued)
        cleared.pop('keep_chance')
        play_queue.reprice(self.con, [cleared], 'k2')
        self.assertNotIn('keep_chance', play_queue.snapshot(self.con)[0])


if __name__ == '__main__':
    unittest.main()
