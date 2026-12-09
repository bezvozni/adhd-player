import sqlite3
import unittest

import numpy as np

import intro


class IntroTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.opening = np.zeros((len(intro.PREFIXES), len(intro.TRAITS), 4), dtype=np.float32)

    def test_fractional_playback_excludes_seeking_and_unconfirmed_exit(self):
        event = dict(videoId="song", queue_id=5, kind="early", manual_switch=True, played=[[0, .637], [25, 30]])
        self.assertEqual(intro.exposure(event), (0, 637))
        self.assertIsNone(intro.exposure(dict(event, manual_switch=False)))
        self.assertIsNone(intro.exposure(dict(event, halfskip=True)))
        self.assertIsNone(intro.exposure(dict(event, played=[[25, 26]])))
        self.assertIsNone(intro.exposure(dict(event, videoId="tt:excerpt")))
        intro.observe(self.db, event)
        intro.observe(self.db, event)
        self.assertEqual(self.db.execute("select heard_ms from intro_exposure").fetchall(), [(637,)])

    def test_similar_heard_prefix_is_rewarded_without_using_unheard_sound(self):
        intro.cache(self.db, "heard", "heard-audio", self.opening)
        same = self.opening.copy()
        same[intro.PREFIXES.index(2.):] = 1
        intro.cache(self.db, "same-a", "same-audio-a", same)
        intro.cache(self.db, "same-b", "same-audio-b", self.opening)
        intro.cache(self.db, "different", "different-audio", np.ones_like(self.opening))
        intro.observe(self.db, dict(videoId="heard", queue_id=8, kind="like", played=[[0, 1.2]]))
        scores = intro.scores(self.db, ["same-a", "same-b", "different"])
        self.assertGreater(scores["same-a"][0], 0)
        self.assertEqual(scores["same-a"], scores["same-b"])
        self.assertNotIn("different", scores)

    def test_subsecond_exploration_hold_is_a_small_positive_signal(self):
        intro.cache(self.db, 'probe', 'p', self.opening)
        intro.cache(self.db, 'similar', 's', self.opening)
        for occurrence in range(4):
            intro.observe(self.db, dict(videoId='probe', queue_id=100+occurrence, kind='early',
                                        manual_switch=True, exploratory=False, played=[[0,.12]]))
        intro.observe(self.db, dict(videoId='probe', queue_id=-1, kind='early', manual_switch=True, played=[[0,.273]]))
        self.assertEqual(self.db.execute('select heard_ms from intro_exposure where queue_id=-1').fetchone(), (273,))
        signal = intro.scores(self.db, ['similar'])['similar'][0]
        self.assertGreater(signal, 0.)
        self.assertLess(signal, .02)

    def test_clock_fragmentation_does_not_reduce_a_long_listen_to_its_first_chunk(self):
        event = dict(videoId='song', queue_id=1, kind='early', manual_switch=True,
                     played=[[0,.716],[.718,4],[4.003,8]])
        self.assertEqual(intro.exposure(event), (0,7995))
        self.assertEqual(intro.exposure(dict(event, played=[[0,.716],[.718,76.497]])), (0,60000))

    def test_clock_gap_is_not_added_and_a_real_seek_stops_opening_evidence(self):
        event = dict(videoId='song', kind='like', played=[[0,.5],[.506,1],[2,8]])
        self.assertEqual(intro.exposure(event), (0,994))
        self.assertEqual(intro.exposure(dict(event, played=[[0,.716],[.82,8]])), (0,716))
        self.assertIsNone(intro.exposure(dict(event, halfskip=True)))

    def test_observed_native_clock_split_keeps_coverage_without_padding_the_gap(self):
        event = dict(videoId='native-fixture', kind='end',
                     played=[[0,.7223599999992549],[.738227,1]])
        self.assertEqual(intro.exposure(event), (0,984))

    def test_overlapping_or_invalid_later_ranges_cannot_inflate_opening_coverage(self):
        event = dict(videoId='song', kind='like', played=[[0,.5],[.4,.8],[.802,1]])
        self.assertEqual(intro.exposure(event), (0,998))
        self.assertEqual(intro.exposure(dict(event, played=[[0,.5],['bad',1],[1,8]])), (0,500))

    def test_fragmented_hold_compares_the_actual_heard_prefix(self):
        intro.cache(self.db, 'heard', 'heard-audio', self.opening)
        intro.cache(self.db, 'match', 'match-audio', self.opening)
        differs_later = self.opening.copy()
        differs_later[intro.PREFIXES.index(1.):] = 1
        intro.cache(self.db, 'different', 'different-audio', differs_later)
        intro.observe(self.db, dict(videoId='heard', queue_id=3, kind='like',
                                    played=[[0,.716],[.718,8.002]]))
        scores = intro.scores(self.db, ['match','different'])
        self.assertGreater(scores['match'][0],scores.get('different',(0,))[0])

    def test_an_ordinary_exploratory_skip_does_not_reward_its_sound(self):
        intro.cache(self.db, 'probe', 'p', self.opening)
        intro.cache(self.db, 'similar', 's', self.opening)
        for occurrence in range(4):
            intro.observe(self.db, dict(videoId='probe', queue_id=100+occurrence, kind='early',
                                        manual_switch=True, exploratory=False, played=[[0,2]]))
        intro.observe(self.db, dict(videoId='probe', queue_id=-1, kind='early', manual_switch=True,
                                    played=[[0,2]]))
        self.assertLessEqual(intro.scores(self.db,['similar']).get('similar',(0,))[0],0)

    def test_fast_exploration_without_a_baseline_is_not_automatically_a_like(self):
        intro.cache(self.db, 'probe', 'p', self.opening)
        intro.cache(self.db, 'similar', 's', self.opening)
        intro.observe(self.db, dict(videoId='probe', queue_id=-1, kind='early', manual_switch=True,
                                    played=[[0,.273]]))
        self.assertLess(intro.scores(self.db,['similar'])['similar'][0],0)

    def test_trusted_reserve_has_normal_feedback_even_with_a_negative_id(self):
        intro.cache(self.db, 'probe', 'p', self.opening)
        intro.cache(self.db, 'similar', 's', self.opening)
        intro.observe(self.db, dict(videoId='probe', queue_id=-2, kind='early', manual_switch=True,
                                    exploratory=False, played=[[0,.273]]))
        self.assertLess(intro.scores(self.db, ['similar'])['similar'][0], 0.)

    def test_sustained_transition_has_an_offset_and_its_own_signature(self):
        times = np.arange(44 * intro.RATE) / intro.RATE
        quiet = (.12 * np.sin(2 * np.pi * 110 * times)).astype(np.float32)
        louder = (.3 * np.sin(2 * np.pi * 330 * times)).astype(np.float32)
        mixed = np.where(times < 20, quiet, louder)
        self.assertEqual(intro.moments(quiet), [])
        candidates = intro.moments(mixed)
        self.assertTrue(candidates)
        offset, strength, vector = candidates[0]
        self.assertLess(abs(offset - 20000), 1600)
        self.assertGreater(strength, .38)
        opening = intro.signature(mixed)
        self.assertGreater(np.mean(abs(opening - vector)), .05)
        intro.cache(self.db, "song", "recording", opening, candidates)
        self.assertEqual(intro.scores(self.db, ["song"]), {})
        self.assertEqual(intro.scores(self.db, ["song"], probe=True)["song"][2], offset / 1000)
        event = dict(videoId="song", queue_id=9, kind="early", manual_switch=True)
        with_start = dict(event, played=[[offset / 1000, offset / 1000 + 1.2]])
        intro.observe(self.db, with_start)
        intro.observe(self.db, dict(with_start, start_moment=offset / 1000))
        self.assertEqual(self.db.execute("select offset_ms,heard_ms from intro_exposure").fetchall(), [(offset, 1200)])

    def test_seed_upgrade_preserves_previous_exposures(self):
        self.db.execute("""create table intro_exposure(id integer primary key, queue_id integer unique,
                           videoId text, audio_key text, heard_ms integer, outcome text)""")
        self.db.execute("insert into intro_exposure values(1,5,'song',null,500,'early')")
        intro.ensure(self.db)
        intro.ensure(self.db)
        self.assertEqual(self.db.execute("select heard_ms,offset_ms from intro_exposure").fetchall(), [(500, 0)])


if __name__ == "__main__":
    unittest.main()
