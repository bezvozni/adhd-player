"""M49: the cost of a skip or dislike falls steeply after 30% heard; late dislikes stay off YouTube Music."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import music
import player
import retention

ROOT = Path(__file__).resolve().parent


class PenaltyDecayTests(unittest.TestCase):
    def test_early_skips_keep_full_negative_weight(self):
        for frac in (0, .1, .2, .3):
            with self.subTest(frac=frac):
                self.assertEqual(retention.penalty_scale(frac * 300, 300), 1.0)
        self.assertEqual(retention.reward('alt_x', 3, 300), retention.reward('alt_x', 3, 0))
        self.assertLessEqual(retention.reward('alt_x', 90, 300), -0.6)   # 30% heard: unchanged second Alt+X cap
        self.assertLessEqual(retention.reward('alt_x', 5, 300, halfskip=True), -0.8)

    def test_penalty_falls_steeply_between_30_and_75_percent(self):
        scales = [retention.penalty_scale(f * 300, 300) for f in (.35, .5, .6, .75)]
        self.assertEqual(scales, sorted(scales, reverse=True))
        self.assertLess(scales[1], .4)    # halfway through: less than 40% of the early cost
        self.assertLess(scales[3], .05)   # three quarters: almost nothing
        rewards = [retention.reward('alt_x', f * 300, 300) for f in (.3, .5, .75)]
        self.assertLessEqual(rewards[0], -0.6)
        self.assertGreater(rewards[1], -0.25)
        self.assertGreater(rewards[2], -0.03)
        self.assertEqual(rewards, sorted(rewards))

    def test_listening_most_of_a_song_never_strongly_penalises_it(self):
        for frac in (.7, .75, .79):
            with self.subTest(frac=frac):
                self.assertGreater(retention.reward('alt_x', frac * 240, 240, halfskip=True), -0.1)

    def test_positive_rewards_and_unknown_duration_are_unchanged(self):
        self.assertEqual(retention.reward('end', 10, 240), 1.0)
        self.assertGreater(retention.reward('early', 150, 600), 0)
        self.assertEqual(retention.penalty_scale(500, 0), 1.0)
        self.assertLessEqual(retention.reward('alt_x', 500, 0), -0.6)

    def test_late_dislike_boundary(self):
        self.assertFalse(retention.late_dislike(0.69 * 200, 200))
        self.assertTrue(retention.late_dislike(0.70 * 200, 200))
        self.assertTrue(retention.late_dislike(199, 200))
        self.assertFalse(retention.late_dislike(None, None))


class LateYouTubeDislikeTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'cache').mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix='test-', dir=ROOT / 'cache')
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / 'cache').mkdir()
        for name, value in {'DB': str(home / 'cache' / 'music.sqlite'), 'HERE': str(home)}.items():
            p = patch.object(music, name, value)
            p.start(); self.addCleanup(p.stop)
        real_db = music.db
        def tracked_db():
            con = real_db()
            self.addCleanup(con.close)
            return con
        p = patch.object(music, 'db', side_effect=tracked_db)
        p.start(); self.addCleanup(p.stop)
        self.api = patch.object(music, 'api').start()
        self.addCleanup(patch.stopall)
        patch.object(music, 'log').start()

    def rate(self, **extra):
        player.on_rate(dict(videoId='abcdefghijk', title='Momentum', artists='Fixture', rating='DISLIKE', **extra))

    def disliked(self):
        return [r[0] for r in music.db().execute('select videoId from disliked')]

    def test_early_dislike_reaches_youtube_music(self):
        self.rate(dwell=20, dur=200)
        self.api.return_value.rate_song.assert_called_once_with('abcdefghijk', 'DISLIKE')

    def test_near_end_dislike_is_kept_local_only(self):
        for heard in (dict(dwell=150, dur=200), dict(pos=195, dur=200)):
            with self.subTest(**heard):
                self.api.reset_mock()
                self.rate(**heard)
                self.api.return_value.rate_song.assert_not_called()
        self.assertEqual(self.disliked(), ['abcdefghijk'])

    def test_dislike_without_position_keeps_old_behaviour(self):
        self.rate()
        self.api.return_value.rate_song.assert_called_once_with('abcdefghijk', 'DISLIKE')

    def test_late_like_is_still_sent(self):
        player.on_rate(dict(videoId='abcdefghijk', title='Momentum', artists='Fixture', rating='LIKE', dwell=190, dur=200))
        self.api.return_value.rate_song.assert_called_once_with('abcdefghijk', 'LIKE')


if __name__ == '__main__':
    unittest.main()
