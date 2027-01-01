"""Issue #570: the picks and the Drive asks follow the listener's whole record of kept and skipped sound, not only this
session. While the listener skims, the session is nearly all skips and taught the picks only what to avoid; tracks
whose nearest kept tracks sound closer than their nearest skipped ones were kept about four times as often. A raise
of the volume while a track plays is a like."""
import time
import unittest

import numpy as np

import retention
from tests.queue import test_sound_selection as sound
from tests.queue.test_sound_selection import DIM, blob, vec


def unit(v):
    return v / np.linalg.norm(v)


class TasteTests(unittest.TestCase):
    """The pure part: nearer to the kept record than to the skipped one scores higher."""

    def record(self, n=retention.TASTE_MIN_KEPT):
        rng = np.random.default_rng(5)
        kept = {f'kept{i:03d}': unit(vec(0) + 0.1 * rng.random(DIM)) for i in range(n)}
        skipped = {f'skip{i:03d}': unit(vec(1) + 0.1 * rng.random(DIM)) for i in range(n)}
        return kept, skipped

    def test_a_track_like_the_kept_record_scores_above_one_like_the_skipped_record(self):
        kept, skipped = self.record()
        vectors = {**kept, **skipped, 'likeKept': unit(vec(0, 2)), 'likeSkip': unit(vec(1, 2)),
                   'other': unit(vec(3))}
        score = retention.taste(list(kept), list(skipped), vectors, ['likeKept', 'likeSkip', 'other', 'unmeasured'])
        self.assertEqual(set(score), {'likeKept', 'likeSkip', 'other'}, 'only measured tracks')
        self.assertGreater(score['likeKept'], 0.5)
        self.assertLess(score['likeSkip'], -0.5)
        self.assertGreater(score['likeKept'], score['other'])
        self.assertGreater(score['other'], score['likeSkip'])
        self.assertTrue(all(-1.0 <= v <= 1.0 for v in score.values()))

    def test_a_kept_track_is_not_compared_with_itself(self):
        # A kept track offered again (#490) would else find itself at likeness 1 and always score high.
        kept, skipped = self.record()
        lone = unit(vec(5))
        vectors = {**kept, **skipped, 'loneKept': lone}
        score = retention.taste([*kept, 'loneKept'], list(skipped), vectors, ['loneKept'])
        self.assertLess(score['loneKept'], 0.5)

    def test_measured_tracks_are_not_held_back_or_favoured_for_being_measured(self):
        # Review of #570: the nearest few of a larger side sit closer by chance, so 500 kept against 1000 skipped from
        # one and the same sound gave every measured track -0.16, which unmeasured tracks (0) never get.
        rng = np.random.default_rng(9)

        def sounds(prefix, n):
            return {f'{prefix}{i:04d}': unit(0.5 + rng.normal(size=DIM)) for i in range(n)}

        kept, skipped, cands = sounds('kept', 500), sounds('skip', 1000), sounds('cand', 400)
        score = retention.taste(list(kept), list(skipped), {**kept, **skipped, **cands}, list(cands))
        self.assertLess(abs(float(np.mean(list(score.values())))), 0.05)
        self.assertLess(abs(float(np.median(list(score.values())))), 0.01)

    def test_the_archive_at_large_is_not_held_back_by_the_wide_spread_of_skips(self):
        # On the live record the archive at large sat nearer the skips, which spread wider than the kept tracks
        # (median -0.011 against 0.002 for played tracks): measured tracks as such would go behind unmeasured ones.
        rng = np.random.default_rng(13)
        kept = {f'kept{i:03d}': unit(vec(0) + 0.2 * rng.random(DIM)) for i in range(50)}
        skipped = {f'skip{i:03d}': unit(rng.random(DIM)) for i in range(50)}
        archive = {f'arch{i:03d}': unit(rng.random(DIM)) for i in range(200)}
        score = retention.taste(list(kept), list(skipped), {**kept, **skipped, **archive}, list(archive))
        self.assertLess(abs(float(np.median(list(score.values())))), 0.01)

    def test_too_small_a_record_gives_no_taste(self):
        kept, skipped = self.record(retention.TASTE_MIN_KEPT - 1)
        vectors = {**kept, **skipped, 'likeKept': unit(vec(0, 2))}
        self.assertEqual(retention.taste(list(kept), list(skipped), vectors, ['likeKept']), {})


class TastePickTests(unittest.TestCase):
    setUp = sound.SoundPickTests.setUp
    on_drive = sound.SoundPickTests.on_drive
    play = sound.SoundPickTests.play
    cands = sound.SoundPickTests.cands
    pick = sound.SoundPickTests.pick
    sound_first = sound.SoundPickTests.sound_first

    def old_record(self, n=retention.TASTE_MIN_KEPT + 5, days_ago=2):
        """n kept tracks that sound like keptTrack01 and n skipped ones like skipTrack01, all long before this session."""
        rng = np.random.default_rng(11)
        at = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(time.time() - 86400 * days_ago))
        for i in range(n):
            for vid, v, reward in ((f'oldKept{i:03d}', vec(0), 1.0), (f'oldSkip{i:03d}', vec(1), -0.8)):
                self.con.execute('insert into audio_features(videoId,recipe,clap_whole) values(?,?,?)',
                                 (vid, retention.SOUND_RECIPE, blob(v + 0.1 * rng.random(DIM))))
                self.con.execute('insert into plays(videoId,title,artists,at,reward,outcome) values(?,?,?,?,?,?)',
                                 (vid, vid, 'Artist ' + vid, at, reward, 'end' if reward >= 1 else 'skip'))
        self.con.commit()
        retention._taste_memo.clear()
        self.addCleanup(retention._taste_memo.clear)

    def test_without_a_session_the_picks_follow_the_whole_record(self):
        self.old_record()
        self.assertEqual(retention.session_plays(self.con), [], 'no session: only the record can steer')
        out = self.pick('likeSkip001', 'otherSound1', 'likeKept001')
        self.assertEqual([t['videoId'] for t in out], ['likeKept001', 'otherSound1', 'likeSkip001'])
        self.assertIn('похоже на то, что ты дослушивал', out[0]['why_pick'])
        self.assertIn('похоже на то, что ты пропускал', out[-1]['why_pick'])
        self.assertGreater(out[0]['bet_contributions']['taste'], 0)
        self.assertLess(out[-1]['bet_contributions']['taste'], 0)
        self.assertIn('taste', out[0]['bet_components'])
        self.assertLessEqual(max(abs(t['bet_contributions'].get('taste', 0)) for t in out), retention.TASTE_WEIGHT)

    def test_a_skimming_session_still_fetches_what_the_listener_kept_before(self):
        # The case the issue is about: every play of this session is a skip, of tracks that sound like nothing in
        # particular, so the session alone cannot say what to fetch.
        self.old_record()
        for minutes, vid in ((5, 'otherSound1'), (3, 'otherSound2'), (1, '00archive000')):
            self.play(vid, -0.8, minutes)
        asked = self.sound_first(['freshTrack1', 'likeSkip001'], ['likeKept001'])
        self.assertEqual(asked[0], 'likeKept001', 'what sounds like the kept record is fetched first')
        self.assertEqual(asked[-1], 'likeSkip001', 'what sounds like the skipped record last')

    def test_without_a_record_drive_is_asked_as_before(self):
        self.old_record(n=retention.TASTE_MIN_KEPT - 1)
        self.assertEqual(self.sound_first(['freshTrack1', 'likeSkip001', 'likeKept001'], ['otherSound1']),
                         ['freshTrack1', 'likeSkip001', 'likeKept001'])

    def test_a_raised_volume_counts_as_kept_and_never_as_skipped(self):
        self.old_record()
        import volume_events
        volume_events.volume_table(self.con)
        self.play('skipTrack01', -0.8, 60 * 24)
        self.con.execute("insert into volume_changes(videoId,at,direction) values('skipTrack01',datetime('now'),'up')")
        self.con.commit()
        kept, skipped = retention.taste_record(self.con)
        self.assertIn('skipTrack01', kept)
        self.assertNotIn('skipTrack01', skipped)

    def test_likes_outside_the_window_are_the_oldest_kept_and_a_new_like_reads_again(self):
        self.old_record()
        import volume_events
        volume_events.volume_table(self.con)
        for vid in ('likedFirst', 'likedThen'):
            self.con.execute("insert into volume_changes(videoId,at,direction) values(?,datetime('now'),'up')", (vid,))
        self.con.commit()
        kept, _ = retention.taste_record(self.con)
        self.assertEqual(kept[:2], ['likedFirst', 'likedThen'], 'oldest first, in the order they were liked')
        self.con.execute("insert into volume_changes(videoId,at,direction) values('likedLast',datetime('now'),'up')")
        self.con.commit()
        self.assertIn('likedLast', retention.taste_record(self.con)[0], 'a new like is seen without a new play')

    def test_the_latest_verdict_on_a_track_counts(self):
        self.old_record()
        self.play('keptTrack01', 1.0, 60 * 24)
        self.play('keptTrack01', -0.9, 60 * 23)
        kept, skipped = retention.taste_record(self.con)
        self.assertIn('keptTrack01', skipped)
        self.assertNotIn('keptTrack01', kept)
        self.assertEqual(skipped[-1], 'keptTrack01', 'newest last')

    def test_a_new_play_or_like_reads_the_record_again(self):
        self.old_record()
        before = retention.taste_record(self.con)
        self.play('keptTrack01', 1.0, 60 * 24)
        self.assertNotEqual(retention.taste_record(self.con), before)

    def test_an_unreadable_taste_never_stops_a_pick(self):
        self.old_record()
        from unittest.mock import patch
        with patch.object(retention, 'taste', side_effect=RuntimeError('broken')):
            out = self.pick('likeSkip001', 'otherSound1', 'likeKept001')
        self.assertEqual(len(out), 3)
        self.assertFalse(any('taste' in t['bet_contributions'] for t in out))


if __name__ == '__main__':
    unittest.main()
