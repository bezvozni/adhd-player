"""M33: a higher-ranked stream of arrivals cannot postpone an admitted track forever."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import music
import player
import play_queue
from tests.paths import ROOT


class BoundedWaitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fair-', dir=ROOT/'cache')
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(music, 'DB', str(Path(self.tmp.name)/'music.sqlite'))
        patcher.start(); self.addCleanup(patcher.stop)
        self.con = music.db(); self.addCleanup(self.con.close)
        player._tables(self.con)
        self.serial = 0

    def track(self, bet):
        self.serial += 1
        return dict(videoId='yt%09d' % self.serial, title=str(self.serial), bet_score=bet)

    def start_next(self):
        head = play_queue.snapshot(self.con)[0]
        self.assertTrue(play_queue.consume(self.con, dict(kind='start', queue_id=head['queue_id'], videoId=head['videoId'])))
        return head

    def test_middle_bet_is_played_after_bounded_wait_with_its_bet_unchanged(self):
        middle = self.track(50)
        play_queue.append(self.con, [middle], 99)
        played = []
        for _ in range(play_queue.MAX_PASSED + 1):
            # each round a new highest and a new lowest bet arrive, so alternation alone never reaches 50
            play_queue.append(self.con, [self.track(90), self.track(10)], 99)
            played.append(self.start_next())
        ids = [t['videoId'] for t in played]
        self.assertIn(middle['videoId'], ids)
        self.assertEqual(ids.index(middle['videoId']), play_queue.MAX_PASSED)
        promoted = played[play_queue.MAX_PASSED]
        self.assertEqual(promoted['bet_score'], 50, 'fairness never rewrites the displayed bet')
        self.assertEqual(promoted['overdue'], play_queue.MAX_PASSED)

    def test_without_fairness_the_middle_bet_would_starve(self):
        with patch.object(play_queue, 'MAX_PASSED', 10**9):
            middle = self.track(50)
            play_queue.append(self.con, [middle], 99)
            for _ in range(20):
                play_queue.append(self.con, [self.track(90), self.track(10)], 99)
                self.assertNotEqual(self.start_next()['videoId'], middle['videoId'])

    def test_only_real_starts_count_as_passing_over(self):
        play_queue.append(self.con, [self.track(50), self.track(40)], 99)
        head = play_queue.snapshot(self.con)[0]
        for kind in ('early', 'end', 'like'):
            play_queue.consume(self.con, dict(kind=kind, queue_id=head['queue_id'], videoId=head['videoId']))
        self.assertEqual([r[0] for r in self.con.execute('select passed from play_queue')], [0, 0])
        self.start_next()
        self.assertEqual([r[0] for r in self.con.execute('select passed from play_queue')], [1])

    def test_overdue_tracks_keep_admission_order_and_nothing_is_dropped(self):
        first, second = self.track(60), self.track(40)
        play_queue.append(self.con, [first, second], 99)
        self.con.execute('update play_queue set passed=?', (play_queue.MAX_PASSED,))
        play_queue.append(self.con, [self.track(99)], 99)
        order = [t['videoId'] for t in play_queue.snapshot(self.con)]
        self.assertEqual(order[:2], [first['videoId'], second['videoId']])
        self.assertEqual(len(order), 3)

    def test_old_table_without_the_column_is_still_readable(self):
        import sqlite3
        con = sqlite3.connect(':memory:')
        con.execute('create table play_queue(seq integer primary key, videoId text, payload text)')
        con.execute('create table queue_policy(id integer primary key, next_low integer, primary_since_soundcloud integer)')
        con.execute("""insert into play_queue values(1,'a','{"videoId":"a","bet_score":5}')""")
        self.assertEqual([t['videoId'] for t in play_queue.read_snapshot(con)], ['a'])


if __name__ == '__main__':
    unittest.main()
