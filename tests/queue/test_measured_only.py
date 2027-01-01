"""#567 (the owner, 2027-01-01): the picks offer only tracks whose sound is measured, so the sound-based picks work on
every option. Nothing is deleted, and while too few measured tracks are playable every track is offered, as before,
because playback never breaks."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import music
import player
import retention
from tests.paths import CACHE


def blob(seed):
    return np.random.default_rng(seed).normal(size=8).astype('<f2').tobytes()


class MeasuredOnlyTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='measured-', dir=CACHE)))
        self.enterContext(patch.object(music, 'DB', str(root / 'music.sqlite')))
        self.enterContext(patch.object(retention, 'SOUND_ASYNC', False))
        self.con = music.db()
        self.addCleanup(self.con.close)
        self.con.execute('create table if not exists audio_features(videoId text primary key, recipe text, '
                         'clap_whole blob)')
        self.con.commit()

    def measure(self, *ids):
        for vid in ids:
            self.con.execute('insert into audio_features(videoId,recipe,clap_whole) values(?,?,?)',
                             (vid, retention.SOUND_RECIPE, blob(hash(vid) % 1000)))
        self.con.commit()

    @staticmethod
    def tracks(prefix, count):
        return [{'videoId': f'{prefix}{i:03d}'} for i in range(count)]

    def only(self, options, favourites=(), reserve=4, asks=()):
        options, favourites, self.asks = player._measured_only(self.con, list(options), list(favourites), reserve,
                                                               list(asks))
        return [t['videoId'] for t in options], [t['videoId'] for t in favourites]

    def test_unmeasured_tracks_are_left_out_while_enough_measured_ones_are_playable(self):
        measured, unmeasured = self.tracks('meas', 12), self.tracks('unms', 20)
        kept_measured, kept_unmeasured = self.tracks('keptM', 1), self.tracks('keptU', 1)
        self.measure(*(t['videoId'] for t in measured + kept_measured))
        options, favourites = self.only(unmeasured[:10] + measured + unmeasured[10:], kept_measured + kept_unmeasured)
        self.assertEqual(options, [t['videoId'] for t in measured], 'in their order')
        self.assertEqual(favourites, ['keptM000'])

    def test_with_too_few_measured_tracks_every_track_is_offered_as_before(self):
        # Playback never breaks: one answer needs its reserve and its spares.
        measured, unmeasured = self.tracks('meas', player.SPARE_OPTIONS + 4 - 1), self.tracks('unms', 20)
        self.measure(*(t['videoId'] for t in measured))
        every = [t['videoId'] for t in unmeasured + measured]
        self.assertEqual(self.only(unmeasured + measured), (every, []))

    def test_only_new_options_count_toward_enough(self):
        # Review of #567: the backfill measures played tracks first, so measured kept tracks alone would pass and
        # leave an answer of replays, undoing the share of new tracks (#490, #553).
        measured, kept = self.tracks('meas', player.SPARE_OPTIONS + 4 - 1), self.tracks('keptM', 12)
        self.measure(*(t['videoId'] for t in measured + kept))
        options, favourites = self.only(measured + self.tracks('unms', 3), kept)
        self.assertEqual((len(options), len(favourites)), (len(measured) + 3, 12), 'nothing left out')
        options, favourites = self.only(self.tracks('unms', 60), kept)
        self.assertEqual((len(options), len(favourites)), (60, 12))

    def test_drive_asks_for_unmeasured_recordings_are_dropped_with_them(self):
        # A download does not measure a track: an unmeasured one would only take a place in the cache.
        measured = self.tracks('meas', 12)
        self.measure(*(t['videoId'] for t in measured), 'askMeas1')
        self.only(measured, asks=['askUnms1', 'askMeas1'])
        self.assertEqual(self.asks, ['askMeas1'])
        self.only(measured[:5], asks=['askUnms1', 'askMeas1'])
        self.assertEqual(self.asks, ['askUnms1', 'askMeas1'], 'too few measured: asks as before')

    def test_without_the_sound_table_or_with_a_broken_record_nothing_changes(self):
        every = self.tracks('unms', 30)
        self.con.execute('drop table audio_features')
        self.assertEqual(self.only(every)[0], [t['videoId'] for t in every])
        with patch.object(retention, 'sound_known', side_effect=ValueError('broken')), \
             patch.object(retention, '_log_once') as logged:
            self.assertEqual(self.only(every)[0], [t['videoId'] for t in every])
        logged.assert_called_once()

    def test_the_setting_off_offers_every_track(self):
        measured, unmeasured = self.tracks('meas', 20), self.tracks('unms', 5)
        self.measure(*(t['videoId'] for t in measured))
        with patch.object(player, 'MEASURED_ONLY', False):
            self.assertEqual(len(self.only(measured + unmeasured)[0]), 25)

    def test_the_selection_offers_only_measured_tracks(self):
        # The whole walk: 20 measured and 20 unmeasured held tracks; every option and spare is measured.
        player._tables(self.con)
        player.local_audio.table(self.con)
        music.plays_table(self.con)
        music.pool_table(self.con)
        for i in range(40):
            vid = f'{"meas" if i % 2 else "unms"}{i:03d}'
            self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,1)",
                             (vid, 'Title ' + vid, 'Artist ' + vid))
            if i % 2:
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
        self.assertTrue(all(vid.startswith('meas') for vid in offered), offered)


if __name__ == '__main__':
    unittest.main()
