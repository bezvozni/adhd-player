"""#616 (the owner, 2027-01-02): the downloaded archive felt like junk. Three quarters of it sounded unlike anything the
listener kept, and its farthest quarter was kept on a first play about half as often as the nearest, so the options
leave out the new recordings as far from the listener's record as the farthest half of the measured archive. Nothing
is deleted, kept tracks stay, and while too few near tracks are playable every option stays."""
import unittest
from unittest.mock import patch

import numpy as np

import player
import retention
from tests.queue import test_measured_only

DIM = 16


def unit(v):
    return v / np.linalg.norm(v)


def around(axis, n, prefix, seed):
    rng = np.random.default_rng(seed)
    base = np.zeros(DIM)
    base[axis] = 1.0
    return {f'{prefix}{i:04d}': unit(base + 0.3 * rng.random(DIM)) for i in range(n)}


class NearOnlyTests(unittest.TestCase):
    def setUp(self):
        self.kept = around(0, 40, 'kept', 1)
        self.skipped = around(1, 40, 'skip', 2)
        self.near = around(0, 400, 'near', 3)      # sounds like what the listener kept
        self.far = around(1, 400, 'far', 4)        # sounds like what they skipped
        self.vectors = {**self.kept, **self.skipped, **self.near, **self.far}
        self.archive = {**self.near, **self.far}
        retention._taste_cut_memo.clear()
        self.addCleanup(retention._taste_cut_memo.clear)
        self.enterContext(patch.object(retention, 'taste_record', side_effect=lambda con: (list(self.kept), list(self.skipped))))
        self.enterContext(patch.object(retention, 'sound_known', side_effect=lambda con, ids: (
            {vid: self.vectors[vid] for vid in ids if vid in self.vectors}, None)))
        self.enterContext(patch.object(retention, 'sound_archive', side_effect=lambda con: dict(self.archive)))
        self.enterContext(patch.object(retention, '_database', return_value='test.sqlite'))
        self.enterContext(patch.object(retention, 'TASTE_FAR_MIN', 300))

    def far_of(self, ids, now=None):
        return retention.taste_far(retention.taste_far_inputs(None, ids), ids, now=now)

    def test_the_cut_leaves_out_the_farthest_half_of_the_archive(self):
        raw = retention.taste_raw(list(self.kept), list(self.skipped), self.vectors, list(self.archive))
        for sample in (4000, 100):   # every vector, and an even slice of every 8th
            with patch.object(retention, 'TASTE_FAR_SAMPLE', sample):
                cut = retention.taste_cut(list(self.kept), list(self.skipped), self.archive, sides=self.vectors)
            below = sum(value < cut for value in raw.values()) / len(raw)
            self.assertAlmostEqual(below, retention.TASTE_FAR_SHARE, delta=0.06, msg=sample)

    def test_far_tracks_are_named_and_near_ones_are_not(self):
        ids = list(self.near)[:20] + list(self.far)[:20] + ['unmeasured']
        far = self.far_of(ids)
        self.assertTrue(far)
        self.assertTrue(far <= set(self.far), 'only tracks that sound like the skips')
        self.assertFalse(far & set(self.near))
        self.assertNotIn('unmeasured', far)

    def test_too_small_an_archive_or_record_names_nothing(self):
        # Right after a worker start memory holds mostly the record's own tracks: they do not count as archive.
        self.archive = {**dict(list(self.archive.items())[:retention.TASTE_FAR_MIN - 1]), **self.kept, **self.skipped}
        self.assertEqual(self.far_of(list(self.far)[:20]), set())
        self.archive = {**self.near, **self.far}
        self.kept = dict(list(self.kept.items())[:retention.TASTE_MIN_KEPT - 1])
        self.assertEqual(self.far_of(list(self.far)[:20]), set())

    def test_the_cut_is_measured_again_after_a_while_or_a_larger_archive(self):
        # Not on every verdict: a skim rates a track every few seconds, and the cut is math on 4000 vectors.
        with patch.object(retention, 'taste_cut', wraps=retention.taste_cut) as cut:
            self.far_of(list(self.far)[:5], now=1000)
            self.kept = {**self.kept, 'keptNew': unit(np.ones(DIM))}
            self.vectors['keptNew'] = self.kept['keptNew']
            self.far_of(list(self.far)[:5], now=1000 + retention.TASTE_CUT_S - 1)
            self.assertEqual(cut.call_count, 1, 'memoised')
            self.far_of(list(self.far)[:5], now=1000 + retention.TASTE_CUT_S + 1)
            self.assertEqual(cut.call_count, 2, 'measured again after TASTE_CUT_S')
            self.archive.update(around(2, 1000, 'more', 5))
            self.far_of(list(self.far)[:5], now=1000 + retention.TASTE_CUT_S + 2)
            self.assertEqual(cut.call_count, 3, 'measured again on a larger archive')

    def only(self, options, reserve=4):
        return [t['videoId'] for t in player._near_only(None, [{'videoId': vid} for vid in options], reserve)]

    def test_the_options_leave_out_far_tracks_while_enough_near_ones_stay(self):
        near, far = list(self.near)[:20], list(self.far)[:20]
        mixed = [vid for pair in zip(near, far) for vid in pair]
        kept_out = self.far_of(mixed)
        self.assertEqual(self.only(mixed), [vid for vid in mixed if vid not in kept_out], 'in their order')
        self.assertLess(len(self.only(mixed)), len(mixed))

    def test_with_too_few_near_tracks_every_option_stays(self):
        # Playback never breaks: one answer needs its reserve and its spares.
        options = list(self.near)[:player.MEASURED_ENOUGH + 4 - 1] + list(self.far)[:20]
        far = self.far_of(options)
        self.assertLess(len([vid for vid in options if vid not in far]), player.MEASURED_ENOUGH + 4)
        self.assertEqual(self.only(options), options)

    def test_a_broken_record_or_the_setting_off_offers_every_track(self):
        options = list(self.near)[:20] + list(self.far)[:20]
        with patch.object(retention, 'taste_far', side_effect=ValueError('broken')), \
             patch.object(retention, '_log_once') as logged:
            self.assertEqual(self.only(options), options)
        logged.assert_called_once()
        with patch.object(player, 'NEAR_ONLY', False):
            self.assertEqual(self.only(options), options)



class NearOnlyWalkTests(unittest.TestCase):
    """The whole walk: far tracks never reach the options or the spares."""
    setUp = test_measured_only.MeasuredOnlyTests.setUp
    measure = test_measured_only.MeasuredOnlyTests.measure

    def test_the_selection_offers_only_near_tracks(self):
        far = {f'meas{i:03d}' for i in range(1, 40, 4)}
        with patch.object(retention, 'taste_far', side_effect=lambda inputs, ids: far & set(ids)):
            player._tables(self.con)
            player.local_audio.table(self.con)
            player.music.plays_table(self.con)
            player.music.pool_table(self.con)
            for i in range(60):
                vid = f'meas{i:03d}'
                self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,1)",
                                 (vid, 'Title ' + vid, 'Artist ' + vid))
                self.measure(vid)
            self.con.commit()
            profile = {'selection_trust': 30, 'selection_depth': 1, 'selection_metrics': {}}
            with patch.object(player.play_queue, 'trust_profile', return_value=profile), \
                 patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: tracks), \
                 patch.object(player.local_audio, 'prefetch'), patch.object(player, '_moments', return_value={}), \
                 patch.object(player, '_remember_options'):
                answer = player.next_tracks(current='elsewhere', view=True, explore=True)
        offered = [t['videoId'] for t in answer['tracks'] + answer['exploration'] + answer['spare']]
        self.assertTrue(offered)
        self.assertFalse(far & set(offered), offered)


if __name__ == '__main__':
    unittest.main()
