"""A deliberate skip before sound is navigation, not a judgment of the music."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import music
import player
import play_queue


class UnheardSkipTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory(dir=Path(music.HERE) / 'cache'))
        self.enterContext(patch.object(music, 'DB', str(Path(home) / 'music.sqlite')))
        self.enterContext(patch.object(music, 'log'))
        self.finish = self.enterContext(patch.object(player.local_audio, 'finish'))
        self.feedback = self.enterContext(patch.object(player.feedback, 'submit'))
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        self.tracks = [dict(videoId='unheard-'+str(i), artists='Fixture', title='Techno', bet_score=.8)
                       for i in range(6)]
        play_queue.append(self.con, self.tracks, 6)
        self.con.commit()
        self.queued = play_queue.snapshot(self.con)

    def skip(self, track):
        return dict(track, kind='early', manual_switch=True, dwell=0, played=[], pos=0, dur=100)

    def assert_no_musical_judgment(self):
        self.assertEqual(self.con.execute('select count(*) from arm').fetchone()[0], 0)
        self.assertEqual(self.con.execute('select count(*) from bet_correction').fetchone()[0], 0)
        self.feedback.assert_not_called()

    def test_zero_coverage_after_playing_is_not_a_negative_forecast_outcome(self):
        first = self.queued[0]
        player.on_event(dict(first, kind='start'))
        self.finish.reset_mock()
        player.on_event(self.skip(first))
        self.assertEqual(self.con.execute('select outcome,reward,dwell_s from plays').fetchall(),
                         [('unheard', None, 0)])
        self.assertEqual(self.con.execute('select reward from bet_forecast').fetchone(), (None,))
        self.assert_no_musical_judgment()
        self.finish.assert_not_called()

    def test_skip_before_playing_consumes_only_the_skipped_occurrence(self):
        first = self.queued[0]
        player.on_event(self.skip(first))
        self.assertEqual(play_queue.snapshot(self.con), self.queued[1:])
        self.assertEqual(self.con.execute('select outcome,reward from plays').fetchall(), [('unheard', None)])
        self.assertEqual(self.con.execute('select count(*) from served').fetchone()[0], 0)
        self.assertEqual(self.con.execute('select count(*) from unplayable').fetchone()[0], 0)
        self.assertIn(first['videoId'], player._blocked(self.con))
        self.assert_no_musical_judgment()
        self.finish.assert_not_called()

    def test_duplicate_skip_and_late_start_or_end_cannot_teach_or_consume_next(self):
        for started in (False, True):
            with self.subTest(started=started):
                track = play_queue.snapshot(self.con)[0]
                if started:
                    player.on_event(dict(track, kind='start'))
                event = self.skip(track)
                player.on_event(event)
                self.assertFalse(player.bet_forecast.settle(self.con, event, 1))
                remaining = play_queue.snapshot(self.con)
                player.on_event(event)
                player.on_event(dict(track, kind='start'))
                player.on_event(dict(track, kind='end', dwell=100, played=[[0, 100]], dur=100))
                self.assertEqual(play_queue.snapshot(self.con), remaining)
                self.assertEqual(self.con.execute('select outcome,reward from plays where queue_id=?',
                                                  (track['queue_id'],)).fetchall(), [('unheard', None)])
                self.assert_no_musical_judgment()

    def test_unheard_burst_expands_reserve_without_contact_evidence(self):
        for track in self.queued[:3]:
            player.on_event(self.skip(track))
            player.on_event(self.skip(track))
        plan = play_queue.policy(self.con)
        self.assertEqual(plan['skip_burst'], 3)
        self.assertEqual(plan['discovery_reserve'], play_queue.WARM_RESERVE)
        self.assertEqual(play_queue.discovery_workload(self.con)['manual_switches_per_minute'], 3)
        contact = play_queue.trust_profile(self.con, player.time.time(), 1, 10, 10000)
        self.assertEqual(contact['selection_metrics']['listen_count'], 0)
        self.assertEqual(contact['selection_metrics']['bet_count'], 0)
        self.assertEqual(contact['selection_trust'], 0)
        self.assert_no_musical_judgment()

    def test_unheard_exclusion_expires_without_a_durable_dislike(self):
        first = self.queued[0]
        player.on_event(self.skip(first))
        self.con.execute("update plays set at=datetime('now','-31 minutes')")
        self.con.commit()
        self.assertNotIn(first['videoId'], player._blocked(self.con))
        self.assertEqual(self.con.execute('select count(*) from disliked').fetchone()[0], 0)

    def test_interrupted_navigation_can_retry_without_consuming_another_entry(self):
        event = self.skip(self.queued[0])
        with patch.object(player.bet_forecast, 'placed', side_effect=RuntimeError('interrupted')):
            with self.assertRaises(RuntimeError):
                player.on_event(event)
        self.assertEqual(play_queue.snapshot(self.con), self.queued)
        player.on_event(event)
        self.assertEqual(play_queue.snapshot(self.con), self.queued[1:])
        self.assertEqual(self.con.execute('select count(*) from plays').fetchone()[0], 1)
        self.assertEqual(self.con.execute('select count(*) from queue_transitions').fetchone()[0], 1)

    def test_concurrent_deliveries_record_and_consume_the_occurrence_once(self):
        event = self.skip(self.queued[0])
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(player.on_event, [event] * 8))
        self.assertEqual(play_queue.snapshot(self.con), self.queued[1:])
        self.assertEqual(self.con.execute('select outcome,reward from plays').fetchall(), [('unheard', None)])
        self.assertEqual(self.con.execute('select count(*) from queue_transitions').fetchone()[0], 1)
        self.assert_no_musical_judgment()

    def test_a_stalled_start_is_neither_a_skip_nor_a_failure(self):
        # The page gave up waiting for the head's audio and played a buffered track first (issue #98).
        first = self.queued[0]
        player.on_event(dict(first, kind='stalled', manual_switch=False, dwell=0, played=[], pos=0, dur=100))
        self.assertEqual(play_queue.snapshot(self.con), self.queued, 'The track stays queued (H1)')
        for table in ('plays', 'unplayable', 'served', 'queue_transitions'):
            self.assertEqual(self.con.execute(f'select count(*) from {table}').fetchone()[0], 0, table)
        self.assertNotIn(first['videoId'], player._blocked(self.con))
        self.assert_no_musical_judgment()
        self.finish.assert_not_called()
        player.on_event(dict(first, kind='start'))
        self.assertEqual(play_queue.snapshot(self.con), self.queued[1:], 'It starts later as any queued track')

    def test_a_measured_fragment_still_counts_even_when_displayed_dwell_rounds_to_zero(self):
        for seconds, dwell in ((.273, .273), (.0001, 0)):
            with self.subTest(seconds=seconds):
                first = play_queue.snapshot(self.con)[0]
                player.on_event(dict(first, kind='start'))
                player.on_event(dict(self.skip(first), played=[[0, seconds]], dwell=dwell))
                outcome, reward = self.con.execute('select outcome,reward from plays where queue_id=?',
                                                  (first['queue_id'],)).fetchone()
                self.assertEqual(outcome, 'early')
                self.assertLess(reward, 0)
        self.assertTrue(self.con.execute('select 1 from bet_correction').fetchone())
