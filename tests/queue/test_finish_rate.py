"""#566 (the owner, 2027-01-01): the player's main job is that tracks are heard through. The worker counts the finish
rate over the listening session, the last day and the last week, and the algorithm panel shows it first."""
import sqlite3
import time
import unittest
import unittest.mock

import retention

NOW = 1_800_000_000


def at(seconds_ago):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(NOW - seconds_ago))


class FinishRateTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        self.addCleanup(self.con.close)
        self.con.execute('create table plays(id integer primary key autoincrement, videoId text, outcome text, at text)')

    def play(self, outcome, seconds_ago):
        self.con.execute('insert into plays(videoId,outcome,at) values(?,?,?)', ('v', outcome, at(seconds_ago)))

    def rate(self):
        return retention.finish_rate(self.con, now=NOW)

    def test_the_session_day_and_week(self):
        for ago, outcome in ((8 * 86400, 'done'),                        # older than a week: not counted
                             (3 * 86400, 'done'), (3 * 86400 - 60, 'early'),   # this week
                             (5 * 3600, 'done'), (5 * 3600 - 60, 'alt_x'),     # today, before a pause
                             (600, 'early'), (300, 'done'), (120, 'early'), (60, 'early')):   # this session
            self.play(outcome, ago)
        self.assertEqual(self.rate(), {'session': {'done': 1, 'plays': 4}, 'day': {'done': 2, 'plays': 6},
                                       'week': {'done': 3, 'plays': 8}})

    def test_a_session_longer_than_the_pause_holds_while_no_gap_is(self):
        # The pause is between two plays, not from now: plays 50..1 minutes ago, 10 minutes apart, are one session.
        for minutes in (50, 40, 30, 20, 10, 1):
            self.play('early', minutes * 60)
        self.assertEqual(self.rate()['session']['plays'], 6)

    def test_the_day_and_week_edges(self):
        self.play('done', int(1.5 * 86400))   # in the week, not in the day
        self.play('done', 7 * 86400 + 3600)   # in neither
        rate = self.rate()
        self.assertEqual((rate['day']['plays'], rate['week']['plays']), (0, 1))

    def test_only_the_weeks_rows_are_parsed(self):
        # Review of #591: the panel collects every 5 s; parsing every row of the window took 0.27 s each time.
        for n in range(1000):
            self.play('early', 8 * 86400 + n)
        for n in range(10):
            self.play('done', 100 + n)
        real, calls = retention._played_at, []
        with unittest.mock.patch.object(retention, '_played_at', side_effect=lambda t: calls.append(t) or real(t)):
            self.assertEqual(self.rate()['week'], {'done': 10, 'plays': 10})
        self.assertLessEqual(len(calls), 10)

    def test_the_bench_counts_the_same_plays(self):
        from selection import bench
        self.assertEqual(bench.FINISH_PLAYS, retention.FINISH_PLAYS)

    def test_unheard_skips_and_likes_are_no_plays(self):
        for outcome in ('early', 'unheard', 'like', 'done', 'unheard'):
            self.play(outcome, 100)
        self.assertEqual(self.rate()['session'], {'done': 1, 'plays': 2})

    def test_a_pause_of_half_an_hour_before_now_leaves_no_session(self):
        self.play('done', retention.SOUND_GAP_S + 60)
        rate = self.rate()
        self.assertEqual(rate['session'], {'done': 0, 'plays': 0})
        self.assertEqual(rate['day'], {'done': 1, 'plays': 1})

    def test_without_the_plays_table_every_window_is_empty(self):
        self.con.execute('drop table plays')
        self.assertEqual(self.rate(), {w: {'done': 0, 'plays': 0} for w in ('session', 'day', 'week')})

    def test_the_read_is_keyed_by_id(self):
        # #83: the plays table is never walked whole.
        for n in range(30):
            self.play('early', 100 + n)
        with unittest.mock.patch.object(retention, 'FINISH_WINDOW', 10):
            self.assertEqual(self.rate()['session']['plays'], 10)


if __name__ == '__main__':
    unittest.main()
