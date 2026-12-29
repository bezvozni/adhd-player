"""The worker's release-type lookup (worker.fill_vtypes): one request per id and pass, a day's wait after a failed
request, so ids that keep failing do not hold back the pool tracks after them, and no requests for ids of other
services. A pool track with no release type is never offered (music.pool_ready)."""
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import music
import worker
import ytm

DAY = 24 * 3600


class ReleaseTypeLookupTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        self.addCleanup(self.con.close)
        music.pool_table(self.con)
        self.con.execute('create table tracks(videoId text primary key, vtype text)')
        self.clock = [1000.0]
        self.sleeps = []
        self.asked = []
        self.answer = self.no_answer
        yt = Mock()
        yt.get_watch_playlist.side_effect = lambda videoId, limit: (self.asked.append(videoId), self.answer(videoId))[1]
        for patcher in (patch.object(worker, '_vtype_waiting', {}),
                        patch.object(worker, 'time', SimpleNamespace(monotonic=lambda: self.clock[0])),
                        patch.object(ytm, 'time', SimpleNamespace(sleep=self.sleeps.append)),  # retry's waits
                        patch.object(music, 'anon', return_value=yt),
                        patch.object(music, 'preparation_allowed', return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def no_answer(vid):
        raise RuntimeError('YouTube did not answer')

    @staticmethod
    def official(vid):
        return {'tracks': [{'videoType': 'MUSIC_VIDEO_TYPE_ATV'}]}

    def add(self, *ids):
        self.con.executemany("insert into pool(videoId, added_at) values(?, datetime('now'))", [(v,) for v in ids])

    def vtype(self, vid):
        row = self.con.execute('select vtype from tracks where videoId=?', (vid,)).fetchone()
        return row and row[0]

    def test_a_failing_id_is_asked_once_a_day_not_on_every_pass(self):
        self.add('broken')
        for _ in range(3):
            self.assertEqual(worker.fill_vtypes(self.con), 0)
        self.assertEqual(self.asked, ['broken'])
        self.assertEqual(self.sleeps, [], 'the upkeep pass waited between tries')
        self.clock[0] += DAY - 60
        worker.fill_vtypes(self.con)
        self.assertEqual(self.asked, ['broken'])
        self.clock[0] += 120
        self.answer = self.official
        self.assertEqual(worker.fill_vtypes(self.con), 1)
        self.assertEqual(self.asked, ['broken', 'broken'])
        self.assertEqual(self.vtype('broken'), 'MUSIC_VIDEO_TYPE_ATV')

    def test_tracks_past_the_first_150_get_their_turn(self):
        ids = [f'id{i:03d}' for i in range(160)]
        self.add(*ids)
        self.assertEqual(worker.fill_vtypes(self.con), 0)
        first = set(self.asked)
        self.assertEqual(len(first), 150)
        self.asked.clear()
        self.answer = self.official
        self.assertEqual(worker.fill_vtypes(self.con), 10)
        self.assertEqual(sorted(self.asked), sorted(set(ids) - first))

    def test_ids_of_other_services_are_not_sent_to_youtube(self):
        self.add('sp:fixture', 'sc:123', 'tt:123456789', 'yt_id')
        self.answer = self.official
        self.assertEqual(worker.fill_vtypes(self.con), 1)
        self.assertEqual(self.asked, ['yt_id'])

    def test_a_pass_that_yields_to_the_page_does_not_make_an_id_wait(self):
        self.add('later')
        with patch.object(music, 'preparation_allowed', return_value=False):
            self.assertEqual(worker.fill_vtypes(self.con), 0)
        self.assertEqual(self.asked, [])
        self.answer = self.official
        self.assertEqual(worker.fill_vtypes(self.con), 1)
        self.assertEqual(self.asked, ['later'])


if __name__ == '__main__':
    unittest.main()
