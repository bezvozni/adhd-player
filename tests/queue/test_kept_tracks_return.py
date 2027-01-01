"""Issue #490: tracks the listener kept come back into the options. _blocked() leaves out every track ever heard
through, so nothing the listener liked played again; now a third of the options, rounded up, are kept tracks that did
not start in the last 3 days."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import music
import play_queue
import player
from tests.paths import ROOT

PROFILE = {'selection_trust': 30, 'selection_depth': 1, 'selection_metrics': {}}


class KeptTracksReturnTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='test-kept-', dir=ROOT / 'cache')
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(music, 'DB', str(Path(tmp.name) / 'music.sqlite')))
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        self.con.commit()

    def ready(self, vid, artist=None):
        self.con.execute("insert or replace into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,1)",
                         (vid, 'Title ' + vid, artist or 'Artist ' + vid))

    def played(self, vid, reward, days_ago, outcome=None):
        self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) "
                         "values(?,?,?,?,datetime('now',?),?)",
                         (vid, 'Title ' + vid, 'Artist ' + vid, outcome or ('done' if reward >= 1 else 'early'),
                          f'-{days_ago} day', reward))

    def fresh(self, count):
        for i in range(count):
            self.ready(f'newTrack{i:03d}')

    def kept(self, vid, days_ago=5, artist=None):
        self.ready(vid, artist)
        self.played(vid, 1.0, days_ago)

    def options(self, current='curTrack001', **availability):
        with patch.object(play_queue, 'trust_profile', return_value=PROFILE), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: tracks), \
             patch.object(player.local_audio, 'prefetch') as prefetch:
            if availability:
                real = player.local_audio.availability
                self.enterContext(patch.object(player.local_audio, 'availability',
                                               side_effect=lambda con: {**real(con), **availability}))
            view = player.next_tracks(current=current, view=True, explore=True)
        self.prefetched = [vid for call in prefetch.call_args_list for vid in call.args[1]]
        return view['exploration']

    def test_a_third_of_the_options_rounded_up_are_tracks_the_listener_kept(self):
        self.fresh(10)
        for i in range(5):
            self.kept(f'keptTrack{i:02d}')
        self.con.commit()
        options = self.options()
        self.assertEqual(len(options), play_queue.DISCOVERY_RESERVE)
        kept = [t for t in options if t['videoId'].startswith('kept')]
        self.assertEqual(len(kept), player._favourite_count(play_queue.DISCOVERY_RESERVE))
        self.assertEqual(len(kept), 2)
        self.assertTrue(all(t.get('favourite') and t['why_pick'].startswith('заходил раньше') for t in kept))
        self.assertFalse(any(t.get('favourite') for t in options if t not in kept))
        self.assertEqual([t['videoId'][:4] for t in options], ['newT', 'kept', 'newT', 'kept'], 'new and kept take turns')

    def test_the_least_recently_played_kept_tracks_come_first(self):
        self.fresh(10)
        for i, days in enumerate((4, 9, 6, 12)):
            self.kept(f'keptTrack{i:02d}', days_ago=days)
        self.con.commit()
        self.assertEqual({t['videoId'] for t in self.options() if t.get('favourite')}, {'keptTrack03', 'keptTrack01'})

    def test_only_tracks_the_listener_held_that_may_play_again_come_back(self):
        self.fresh(10)
        self.kept('keptStart01', days_ago=1)   # started a day ago: the served block holds it for 3 days
        self.con.execute("insert into served values('keptStart01',datetime('now','-1 day'))")
        self.kept('keptDislike')
        self.con.execute("insert into disliked(videoId) values('keptDislike')")
        self.kept('keptBroken1')
        self.con.execute("insert into unplayable values('keptBroken1',datetime('now'))")
        self.kept('keptMostlyS')   # held once, skipped twice: a mean below FAVOURITE_MEAN
        self.played('keptMostlyS', -0.6, 4)
        self.played('keptMostlyS', -0.6, 3)
        self.played('keptNoAudio', 1.0, 5)   # no ready audio
        self.kept('curTrack001')   # the current track
        self.kept('keptTrack00')
        self.con.commit()
        self.assertEqual([t['videoId'] for t in self.options() if t.get('favourite')], ['keptTrack00'])

    def test_kept_tracks_fill_the_options_when_nothing_new_is_ready(self):
        for i in range(6):
            self.kept(f'keptTrack{i:02d}')
        self.con.commit()
        options = self.options()
        self.assertEqual(len(options), play_queue.DISCOVERY_RESERVE)
        self.assertTrue(all(t.get('favourite') for t in options))

    def test_while_drive_is_the_only_store_only_cached_kept_tracks_are_offered(self):
        # H1: a shown track plays. A kept track that is not in RAM or the disk cache is asked from Drive instead.
        self.fresh(4)
        self.kept('keptCached1')
        self.kept('keptColdOne')
        self.con.commit()
        cached = {f'newTrack{i:03d}' for i in range(4)} | {'keptCached1'}
        options = self.options(cloud_primary=True, cloud=cached)
        self.assertEqual([t['videoId'] for t in options if t.get('favourite')], ['keptCached1'])
        self.assertIn('keptColdOne', self.prefetched)

    def test_no_kept_tracks_leave_the_options_as_they_were(self):
        self.fresh(10)
        self.con.commit()
        options = self.options()
        self.assertEqual(len(options), play_queue.DISCOVERY_RESERVE)
        self.assertFalse(any(t.get('favourite') for t in options))

    def test_the_read_goes_by_play_id_not_through_the_whole_table(self):
        sql = []
        self.con.set_trace_callback(sql.append)
        try:
            with music._lock:
                player._favourite_rows(self.con, set())
        finally:
            self.con.set_trace_callback(None)
        statement = next(s for s in sql if 'from plays p' in s)
        plan = ' '.join(row[3] for row in self.con.execute('explain query plan ' + statement))
        self.assertNotRegex(plan, r'SCAN (plays|p)\b', plan)


if __name__ == '__main__':
    unittest.main()
