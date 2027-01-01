"""The moments that tell which track it is (#542): moments.find and its sources, on synthetic songs."""
import unittest

import numpy as np

import moments
from moments import beats, eval as moments_eval, repeats


class FindTest(unittest.TestCase):
    def test_head_starts_where_sound_begins(self):
        x, _ = moments_eval.song('ACBC', silence_s=2.5)
        head = moments.find(x)[0]
        self.assertEqual(head['kind'], 'head')
        self.assertAlmostEqual(head['start_s'], 2.5, delta=.3)

    def test_first_moment_is_the_chorus_near_its_start(self):
        for shape in moments_eval.SHAPES:
            with self.subTest(shape=shape):
                x, where = moments_eval.song(shape, seed=3)
                found = [m for m in moments.find(x) if m['kind'] == 'moment']
                choruses = [start for s, start in where if s == 'C']
                self.assertTrue(found)
                self.assertTrue(any(abs(found[0]['start_s'] - c) <= 2.0 for c in choruses),
                                (found[0], choruses))
                self.assertIn('repeats', found[0]['sources'])

    def test_second_moment_sounds_unlike_the_first_and_apart(self):
        x, where = moments_eval.song('ACBCAC', seed=5)
        found = [m for m in moments.find(x) if m['kind'] == 'moment']
        self.assertEqual(len(found), 2)
        self.assertGreaterEqual(abs(found[0]['start_s'] - found[1]['start_s']), moments.APART_S)
        section = lambda t: max((s for s in where if s[1] <= t + 1.0), key=lambda s: s[1])[0]
        self.assertNotEqual(section(found[0]['start_s']), section(found[1]['start_s']))

    def test_moments_stay_inside_the_recording(self):
        x, _ = moments_eval.song('ACBC', seed=1)
        duration = len(x) / moments.RATE
        for m in moments.find(x)[1:]:
            self.assertGreaterEqual(m['start_s'], moments.find(x)[0]['start_s'] + moments.APART_S / 2)
            self.assertLessEqual(m['start_s'] + moments.LENGTH_S, duration - moments.EDGE_S + 1e-6)

    def test_a_short_recording_keeps_only_its_head(self):
        x, _ = moments_eval.song('C')
        x = x[:int(8 * moments.RATE)]
        self.assertEqual([m['kind'] for m in moments.find(x)], ['head'])

    def test_silence_gives_a_head_and_nothing_else(self):
        found = moments.find(np.zeros(int(60 * moments.RATE), np.float32))
        self.assertEqual([m['kind'] for m in found], ['head'])

    def test_synthetic_eval_finds_every_chorus(self):
        result = moments_eval.synthetic(5)
        self.assertEqual((result['hit'], result['near']), (1.0, 1.0), result)


class HeatmapTest(unittest.TestCase):
    def curve(self, duration, hot):
        step = duration / 100
        return [dict(start_time=i * step, end_time=(i + 1) * step,
                     value=1.0 if i == 0 or hot <= i * step < hot + 10 else .2) for i in range(100)]

    def test_first_bucket_is_not_taken_for_interest(self):
        heat = moments.heat_at(self.curve(200, 120), [0.0, 122.0, 60.0])
        self.assertLess(heat[0], .5)
        self.assertGreater(heat[1], .9)
        self.assertLess(heat[2], .5)

    def test_too_short_a_curve_is_no_curve(self):
        self.assertIsNone(moments.heat_at([dict(start_time=0, end_time=1, value=1)], [0.0]))
        self.assertIsNone(moments.heat_at(None, [0.0]))

    def test_the_listeners_curve_can_pick_among_equal_choruses(self):
        x, where = moments_eval.song('ACBCBC', seed=2)
        duration = len(x) / moments.RATE
        choruses = [start for s, start in where if s == 'C']
        last = choruses[-1]
        found = moments.find(x, evidence={'heatmap': self.curve(duration, last)})
        self.assertAlmostEqual(found[1]['start_s'], last, delta=2.0)
        self.assertIn('heatmap', found[1]['sources'])


class BeatsTest(unittest.TestCase):
    def test_tempo_and_strong_beats_of_a_click_track(self):
        x = moments_eval._kick(40, 120, amp=.8).astype(np.float32)
        beat_s, down_s = beats.grid(x)
        self.assertAlmostEqual(float(np.median(np.diff(beat_s))), .5, delta=.03)
        # The accented click comes every 2 s from 0: the strong beats fall on it.
        offsets = (down_s + .25) % 2.0 - .25
        self.assertLess(float(np.median(np.abs(offsets))), .08, down_s[:6])

    def test_snap_prefers_a_strong_beat_then_a_beat(self):
        down, beat = np.array([10.0, 12.0]), np.array([10.0, 10.5, 11.0, 11.5, 12.0])
        self.assertEqual(beats.snap(11.3, down, beat), 12.0)
        self.assertEqual(beats.snap(20.0, down, beat), 20.0)
        self.assertEqual(beats.snap(11.3, np.zeros(0), beat), 11.5)

    def test_noise_has_no_grid_or_a_harmless_one(self):
        x = np.random.default_rng(0).normal(0, .1, int(20 * moments.RATE)).astype(np.float32)
        beat_s, down_s = beats.grid(x)
        self.assertTrue(len(beat_s) == 0 or np.all(np.diff(beat_s) > 0))


class RepeatsTest(unittest.TestCase):
    def test_onset_ignores_leading_silence(self):
        loud = np.array([-90.] * 8 + [-12.] * 40)
        self.assertEqual(repeats.onset_s(loud), 8 * repeats.HOP)

    def test_features_of_a_long_mix_stay_bounded(self):
        x = np.zeros(int(700 * moments.RATE), np.float32)
        f, loud = repeats.features(x)
        self.assertEqual(f.shape[1], 28)
        self.assertEqual(len(f), len(loud))


if __name__ == '__main__':
    unittest.main()
