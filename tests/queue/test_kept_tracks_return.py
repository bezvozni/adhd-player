"""Issue #490: tracks the listener kept come back into the options. _blocked() leaves out every track ever heard
through, so nothing the listener liked played again; now a third of the options, rounded up, are kept tracks that did
not start in the last 3 days."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import drive_audio
import music
import play_queue
import player
import source_graph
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

    def track(self, vid, artist=None):
        self.con.execute('insert or ignore into tracks(videoId,title,artists) values(?,?,?)',
                         (vid, 'Title ' + vid, artist or 'Artist ' + vid))

    def ready(self, vid, artist=None):
        self.track(vid, artist)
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
        self.spares = view['spare']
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

    def test_the_spares_keep_the_share_of_kept_tracks(self):
        # #553: kept tracks score high, and spares drawn from all scores were mostly replays, so a skim past the
        # options heard what the listener already knew instead of new sound.
        self.fresh(20)
        for i in range(12):
            self.kept(f'keptTrack{i:02d}')
        self.con.commit()
        with patch.object(player.retention, 'pick', side_effect=lambda con, tracks, n, **kw: sorted(
                [dict(t, bet_score=0.9 if t['videoId'].startswith('kept') else 0.5) for t in tracks],
                key=lambda t: -t['bet_score'])[:n]):
            self.options()
        kept = [t for t in self.spares if t.get('favourite')]
        self.assertEqual(len(self.spares), player.SPARE_OPTIONS)
        self.assertEqual(len(kept), player._favourite_count(player.SPARE_OPTIONS))
        self.assertEqual(self.spares[0]['videoId'][:4], 'newT', 'a new track is the first spare')

    def test_kept_tracks_fill_the_spares_that_no_new_track_is_left_for(self):
        self.fresh(5)
        for i in range(12):
            self.kept(f'keptTrack{i:02d}')
        self.con.commit()
        options = self.options()
        new_left = 5 - sum(not t.get('favourite') for t in options)
        self.assertEqual(len(self.spares), player.SPARE_OPTIONS, 'the spares are as many as before')
        self.assertEqual(sum(not t.get('favourite') for t in self.spares), new_left)

    def test_a_sung_new_spare_waits_behind_the_kept_ones(self):
        # #447 inside the spares: the page never chooses a song while another spare exists.
        self.fresh(12)
        for i in range(12):
            self.kept(f'keptTrack{i:02d}')
        self.con.commit()
        sung = {f'newTrack{i:03d}' for i in range(2, 12)}
        with patch.object(player.retention, 'pick', side_effect=lambda con, tracks, n, **kw: sorted(
                [dict(t, bet_score=0.9 if t['videoId'].startswith('new') else 0.5,
                      **({'vocal_last': True} if t['videoId'] in sung else {})) for t in tracks],
                key=lambda t: (bool(t.get('vocal_last')), -t['bet_score']))[:n]):
            self.options()
        kinds = ['song' if t.get('vocal_last') else 'other' for t in self.spares]
        self.assertEqual(len(self.spares), player.SPARE_OPTIONS)
        self.assertEqual(kinds, sorted(kinds, key=lambda k: k == 'song'), 'songs come after every other spare')
        self.assertFalse(any(t.get('vocal_last') for t in self.spares), 'enough unsung kept tracks to fill the spares')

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

    def test_while_drive_is_the_only_store_kept_tracks_are_asked_before_other_recordings(self):
        # #518: the walk names two cold recordings per chunk, a hundred or more while few are cached, and the prefetch
        # queue holds 8; kept tracks asked after them were dropped, so only 16 of 411 ever became playable.
        self.fresh(600)
        self.kept('keptColdOne', days_ago=9)
        self.kept('keptColdTwo', days_ago=8)
        self.kept('keptColdThr', days_ago=7)
        self.on_drive('keptColdOne', 'keptColdTwo', 'keptColdThr')
        self.con.commit()
        cached = {f'newTrack{i:03d}' for i in range(0, 600, 50)}
        self.options(cloud_primary=True, cloud=cached)
        self.assertEqual(self.prefetched[:2], ['keptColdOne', 'keptColdTwo'], 'the least recently played kept tracks first')
        self.assertNotIn('keptColdThr', self.prefetched, 'two kept tracks per answer')
        self.assertEqual(len(self.prefetched), player.FAVOURITE_PREFETCH + player.COLD_PREFETCH,
                         'a few other cold recordings after them, so the queue of 8 keeps room for the next answer')

    def on_drive(self, *ids, size=4_000_000):
        drive_audio.table(self.con)
        for vid in ids:
            self.con.execute('insert or replace into drive_audio values(?,?,?,?,?,?,?)',
                             (vid, 'file-' + vid, vid + '.webm', size, 'ab' * 32, 200.0, 1.0))

    def test_a_kept_track_that_cannot_download_does_not_hold_the_kept_places(self):
        # Review of #518: the least recently played kept tracks come first, so one that never downloads (no Drive
        # registration, longer than a RAM buffer takes, barred after a failure) would hold its place forever.
        self.fresh(20)
        for i, days in enumerate((12, 11, 10, 9, 8)):
            self.kept(f'keptCold{i:03d}', days_ago=days)
        self.on_drive('keptCold001', size=drive_audio.MAX_TRACK_BYTES + 1)   # a long mix
        self.on_drive('keptCold002', 'keptCold003', 'keptCold004')          # keptCold000 has no registration
        with drive_audio._prefetch_lock:
            drive_audio._failed_until['file-keptCold002'] = time.monotonic() + 60
        self.addCleanup(drive_audio._failed_until.pop, 'file-keptCold002', None)
        self.con.commit()
        self.options(cloud_primary=True, cloud={f'newTrack{i:03d}' for i in range(20)})
        self.assertEqual(self.prefetched[:2], ['keptCold003', 'keptCold004'])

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
        self.on_drive('keptCached1', 'keptColdOne')
        self.con.commit()
        cached = {f'newTrack{i:03d}' for i in range(4)} | {'keptCached1'}
        options = self.options(cloud_primary=True, cloud=cached)
        self.assertEqual([t['videoId'] for t in options if t.get('favourite')], ['keptCached1'])
        self.assertIn('keptColdOne', self.prefetched)

    def test_the_untried_source_keeps_its_slot_beside_the_kept_tracks(self):
        # Review of #490: with two slots left for new options the untried-source slot (M69) was lost.
        bad = source_graph.register(self.con, 'youtube', 'playlist', 'PL_BAD', 'Bad Playlist')
        for j in range(8):
            vid = f'histBad00{j:02d}'
            self.track(vid)
            source_graph.link(self.con, vid, bad)
            self.played(vid, -0.9, 10)
        for r in range(3):
            proven = source_graph.register(self.con, 'youtube', 'radio', f'RD_WIN_{r}', f'Winning Radio {r}')
            for j in range(5):
                vid = f'histWin{r}0{j:02d}'
                self.track(vid)
                source_graph.link(self.con, vid, proven)
                self.played(vid, 1.0, 10)
            for j in range(2):
                vid = f'winReady{r}{j:02d}'
                self.ready(vid)
                source_graph.link(self.con, vid, proven)
        untried = source_graph.register(self.con, 'youtube', 'mix', 'MX_FRESH', 'Fresh Mix')
        for j in range(2):
            vid = f'freshMix{j:03d}'
            self.ready(vid)
            source_graph.link(self.con, vid, untried)
        for i in range(3):
            self.kept(f'keptTrack{i:02d}')
        self.con.commit()
        ids = [t['videoId'] for t in self.options()]
        self.assertEqual(sum(v.startswith('kept') for v in ids), 2, ids)
        self.assertEqual(sum(v.startswith('freshMix') for v in ids), 1, ids)
        self.assertEqual(sum(v.startswith('winReady') for v in ids), 1, ids)

    def test_a_sung_kept_track_takes_no_kept_slot(self):
        # #447: songs fill only what the others leave. A kept song of an artist the listener mostly skips is sung.
        self.fresh(10)
        self.kept('keptSong001', artist='Singer')
        self.con.execute("update tracks set lyrics_chars=1500 where videoId='keptSong001'")
        for j in range(3):
            self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) "
                             "values(?,'Other','Singer','early',datetime('now','-4 day'),-0.6)", (f'singerOld{j:02d}',))
        self.con.commit()
        options = self.options()
        self.assertEqual(len(options), play_queue.DISCOVERY_RESERVE)
        self.assertNotIn('keptSong001', [t['videoId'] for t in options])

    def test_a_kept_track_just_left_unheard_does_not_come_straight_back(self):
        self.fresh(10)
        self.kept('keptTrack00')
        self.played('keptTrack00', -0.2, 0, outcome='unheard')
        self.played('keptTrack00', 1.0, 0)   # keeps the mean high; the started-check is the served table
        self.kept('keptTrack01')
        self.con.commit()
        self.assertEqual([t['videoId'] for t in self.options() if t.get('favourite')], ['keptTrack01'])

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
