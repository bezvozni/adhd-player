import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import music
import player
import play_queue


class BetForecastTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(dir=Path(music.HERE) / 'cache'))
        self.enterContext(patch.object(music, 'DB', str(Path(directory) / 'music.sqlite')))
        self.enterContext(patch.object(music, 'log'))
        self.enterContext(patch.object(player.local_audio, 'finish'))
        self.enterContext(patch.object(player.feedback, 'submit'))
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        self.song = dict(videoId='fixture-song', artists='Fixture artist', title='Techno')

    def start(self, bet):
        play_queue.append(self.con, [dict(self.song, bet_score=bet)], 1)
        self.con.commit()
        track, = play_queue.snapshot(self.con)
        player.on_event(dict(track, kind='start'))
        return track

    def bias(self):
        return dict(self.con.execute('select arm,bias from bet_correction'))

    def test_four_forecasts_learn_the_signed_error_once_from_the_start_bet(self):
        for bet, outcome, step in [(-1, 'early', 0), (1, 'end', 0), (1, 'early', -.25), (-1, 'end', .25)]:
            with self.subTest(bet=bet, outcome=outcome):
                track = self.start(bet)
                before = self.bias()
                player.on_event(dict(track, kind='start', bet_score=-bet))
                event = dict(track, kind=outcome, manual_switch=outcome=='early',
                             dwell=0 if outcome=='early' else 120, dur=120, bet_score=-bet)
                player.on_event(event)
                player.on_event(event)
                actual = self.bias()
                for arm in player.retention.arms(track):
                    self.assertEqual(actual.get(arm, 0), before.get(arm, 0) + step)
                self.assertEqual(self.con.execute('select bet_score from plays where queue_id=?',
                                                  (track['queue_id'],)).fetchall(), [(bet,)])

    def test_only_a_confirmed_terminal_event_with_a_known_start_teaches(self):
        track = self.start(.8)
        player.on_event(dict(track, kind='like', dwell=2, dur=100))
        player.on_event(dict(track, kind='early', dwell=2, dur=100))  # closing the tab
        player.on_event(dict(track, kind='early', manual_switch=True, dwell=0, dur=100, queue_id=999))
        player.on_event(dict(track, kind='early', manual_switch=True, dwell=0, dur=100, videoId='wrong'))
        self.assertFalse(self.bias())
        player.on_event(dict(track, kind='end', dwell=100, dur=100))
        self.assertAlmostEqual(self.bias()['art:fixture artist'], .025)
        self.assertEqual(self.con.execute('select count(*) from bet_forecast where reward is not null').fetchone(), (1,))

    def test_next_tracks_uses_a_confirmed_negative_error_on_a_ready_candidate(self):
        self.start(1.)
        occurrence, = self.con.execute('select queue_id from bet_forecast').fetchone()
        player.on_event(dict(self.song, kind='early', manual_switch=True, queue_id=occurrence, dwell=0, dur=100))
        candidate = dict(self.song, videoId='newfixture1', bet_prior=0)
        with patch.dict('os.environ', {'MUSIC_SELECTION_MODE': 'full'}), \
             patch.object(music, 'pool_ready', return_value=[candidate]), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda con, tracks: tracks), \
             patch.object(player.local_audio, 'prepare'), \
             patch.object(player.retention.random, 'gauss', side_effect=lambda mean, deviation: mean):
            result, = player.next_tracks(1)
        self.assertEqual(result['videoId'], candidate['videoId'])
        self.assertEqual(result['bet_contributions']['calibration'], -.25)
        self.assertAlmostEqual(result['bet_score'], sum(result['bet_contributions'].values()), places=5)

    def test_exploratory_replay_has_its_own_forecast(self):
        for queue_id, bet in [(-501, .8), (-502, -.4)]:
            track = dict(self.song, queue_id=queue_id, bet_score=bet, exploratory=True)
            with patch.object(player.local_audio, 'ready_tracks', return_value=[track]):
                player.on_event(dict(track, kind='start'))
            player.on_event(dict(track, kind='early', manual_switch=True, dwell=0, dur=100))
        self.assertEqual(self.con.execute('select bet,reward from bet_forecast order by queue_id').fetchall(),
                         [(-.4, -1), (.8, -1)])

    def test_missing_start_bet_cannot_be_supplied_after_playback(self):
        track = self.start(None)
        player.on_event(dict(track, kind='end', bet_score=1., dwell=100, dur=100))
        self.assertFalse(self.bias())
        self.assertEqual(self.con.execute('select bet_score from plays').fetchone(), (None,))

    def test_interrupted_result_can_retry_without_double_learning(self):
        track = self.start(-1.)
        event = dict(track, kind='end', dwell=120, dur=120)
        with patch.object(player.intro, 'observe', side_effect=RuntimeError('interrupted')), self.assertRaises(RuntimeError):
            player.on_event(event)
        self.assertFalse(self.bias())
        self.assertEqual(self.con.execute('select reward from bet_forecast').fetchone(), (None,))
        self.assertEqual(self.con.execute('select count(*) from arm').fetchone(), (0,))
        player.on_event(event)
        self.assertEqual(self.bias()['art:fixture artist'], .25)
        self.assertEqual(self.con.execute('select count(*) from plays').fetchone(), (1,))
