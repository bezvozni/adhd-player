"""Issue #447: the live picks (retention.pick_by_source) put tracks whose vocals are known (rules/vocal) after all others, unless
the listener held their artist well, and the worker stores the evidence in the background (worker.label_vocals)."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import music
import play_queue
import player
import retention
import source_graph
import worker
from rules import vocal
from tests.paths import ROOT


class VocalScoreTests(unittest.TestCase):
    def test_scores_come_from_stored_evidence_only(self):
        self.assertIsNone(vocal.quick_score('Jack', None), 'nothing known: no score, no penalty')
        self.assertEqual(vocal.quick_score('Song', 1200), 0.9)
        self.assertEqual(vocal.quick_score('Track', 0), 0.1)
        self.assertEqual(vocal.quick_score('A feat. B', None), 0.8)
        self.assertEqual(vocal.quick_score('Song (Instrumental)', None), 0.0)
        self.assertEqual(vocal.quick_score('Song (Instrumental)', 1200), 0.4)
        self.assertEqual(vocal.quick_score('Track', None, verdict='vocal'), 0.8, 'heard or tagged vocal')
        self.assertEqual(vocal.quick_score('A feat. B', 0, vocal_score=0.3), 0.3, 'assess() already weighed the title')

    def test_sung_is_the_module_threshold(self):
        self.assertFalse(vocal.sung(None))
        self.assertFalse(vocal.sung(0.35))
        self.assertTrue(vocal.sung(vocal.OUT))


class VocalPickTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / 'cache'
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix='test-vocal-sel-', dir=cache)
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(music, 'DB', str(Path(tmp.name) / 'music.sqlite')))
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        music.plays_table(self.con)
        music.pool_table(self.con)
        sid = source_graph.register(self.con, 'youtube', 'radio', 'RD_SAME', 'Same Radio')
        for vid, title, lyrics in (('songTrack01', 'A Song', 1500), ('instrTrack1', 'A Tune', 0),
                                   ('unknownTrk1', 'Unknown', None)):
            self.con.execute('insert into tracks(videoId,title,artists,lyrics_chars) values(?,?,?,?)',
                             (vid, title, 'Artist ' + vid, lyrics))
            source_graph.link(self.con, vid, sid)
        self.con.commit()

    def cands(self):
        return [dict(videoId=v, title=v, artists='Artist ' + v, source='youtube_recommendations')
                for v in ('songTrack01', 'unknownTrk1', 'instrTrack1')]

    def add_plain(self, count):
        sid = source_graph.register(self.con, 'youtube', 'radio', 'RD_SAME', 'Same Radio')
        for i in range(count):
            vid = f'plainTrk{i:03d}'
            self.con.execute('insert into tracks(videoId,title,artists,lyrics_chars) values(?,?,?,0)',
                             (vid, 'Plain', 'Artist ' + vid))
            source_graph.link(self.con, vid, sid)
        self.con.commit()
        return [dict(videoId=f'plainTrk{i:03d}', title='Plain', artists=f'Artist plainTrk{i:03d}',
                     source='youtube_recommendations') for i in range(count)]

    def test_a_known_vocal_track_waits_behind_every_other_track(self):
        cands = self.cands() + self.add_plain(2)
        out = retention.pick(self.con, cands, len(cands), sampling=False, mode='source_only')
        self.assertEqual([t['videoId'] for t in out][-1], 'songTrack01')
        self.assertTrue(out[-1]['vocal_last'])
        self.assertIn('с вокалом', out[-1]['why_pick'])
        self.assertFalse(any(t.get('vocal_last') for t in out[:-1]))
        # Neither end of the queue's alternation reaches it, even as the lowest stake (#447 review: a penalty made
        # songs the low stake).
        out[-1]['bet_score'] = min(t['bet_score'] for t in out) - 1
        for low in (False, True):
            self.assertEqual(play_queue.alternating_stakes(out, low_first=low)[-1]['videoId'], 'songTrack01')

    def test_a_vocal_track_still_plays_when_nothing_else_is_ready(self):
        # #447 second review: dropping songs emptied the queue when the only ready tracks were songs.
        out = retention.pick(self.con, self.cands(), 3, sampling=False, mode='source_only')
        only_ready = [t for t in out if t['videoId'] == 'songTrack01']
        self.assertEqual([t['videoId'] for t in play_queue.alternating_stakes(only_ready)], ['songTrack01'])

    def test_an_exploration_slot_never_goes_to_a_vocal_track(self):
        def track(vid, artist, **extra):
            return dict(videoId=vid, artists=artist, bet_score=0.1, bet_components={'source_n': 0}, **extra)
        scored = [track('plainTrk001', 'X'), track('plainTrk002', 'Y'), track('plainTrk003', 'Z'),
                  track('plainTrk004', 'X'), track('songTrack01', 'W', vocal_last=True)]
        picked = player._diverse_pick(scored, 4, {}, reserve_explore=True)
        self.assertEqual([t['videoId'] for t in picked], ['plainTrk001', 'plainTrk002', 'plainTrk003', 'plainTrk004'])

    def test_exploration_options_hold_songs_only_when_nothing_else_is_left(self):
        # #447 third review: the page chooses among exploration options by itself, so a song must not fill a slot
        # ahead of a plain track that was only set aside for diversity.
        def track(vid, artist, **extra):
            return dict(videoId=vid, artists=artist, bet_score=0.1, bet_components={'source_n': 1}, **extra)
        scored = [track('plainTrk001', 'X'), track('plainTrk002', 'X'), track('songTrack01', 'W', vocal_last=True)]
        self.assertEqual([t['videoId'] for t in player._diverse_pick(scored, 2, {})], ['plainTrk001', 'plainTrk002'])
        self.assertEqual([t['videoId'] for t in player._diverse_pick(scored, 3, {})],
                         ['plainTrk001', 'plainTrk002', 'songTrack01'])

    def test_repricing_keeps_the_vocal_mark_current(self):
        play_queue.ensure(self.con)
        song = dict(videoId='songTrack01', title='Song', artists='A', bet_score=0.5, vocal_last=True)
        self.assertTrue(play_queue.append(self.con, [song], 1))
        queued = play_queue.snapshot(self.con)[0]
        self.assertTrue(queued['vocal_last'])
        cleared = dict(queued)
        cleared.pop('vocal_last')
        play_queue.reprice(self.con, [cleared], 'k2')
        self.assertNotIn('vocal_last', play_queue.snapshot(self.con)[0])

    def test_an_artist_the_listener_held_keeps_their_vocal_tracks(self):
        self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) "
                         "values('oldSong0001','Old','Artist songTrack01','done',datetime('now'),1.0)")
        self.con.commit()
        cands = self.cands() + self.add_plain(2)
        out = retention.pick(self.con, cands, len(cands), sampling=False, mode='source_only')
        self.assertIn('songTrack01', [t['videoId'] for t in out])

    def test_a_broken_vocal_record_never_stops_a_pick(self):
        with patch.object(vocal, 'known', side_effect=TypeError('broken')):
            out = retention.pick(self.con, self.cands(), 3, sampling=False, mode='source_only')
        self.assertEqual(len(out), 3)

    def test_the_pick_never_asks_the_network(self):
        with patch.object(vocal.evidence, 'lyrics_chars', side_effect=AssertionError('no network in a pick')):
            retention.pick(self.con, self.cands(), 3, sampling=False, mode='source_only')


class VocalLabelTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / 'cache'
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix='test-vocal-label-', dir=cache)
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(music, 'DB', str(Path(tmp.name) / 'music.sqlite')))
        self.enterContext(patch.object(music, 'log'))
        self.con = music.db()
        self.addCleanup(self.con.close)
        music.plays_table(self.con)
        self.con.execute("insert into tracks(videoId,title,lyrics_chars) values('doneTrack01','Done',0)")
        self.enterContext(patch.object(worker, '_vocal_waiting', {}))
        self.enterContext(patch.object(worker, '_vocal_archive_after', [0]))
        for vid, title in (('olderPlay01', 'Older'), ('doneTrack01', 'Done'), ('latestPlay1', 'Latest')):
            self.con.execute("insert into plays(videoId,title,outcome,at) values(?,?,'done',datetime('now'))", (vid, title))
        self.con.commit()

    def test_played_tracks_are_labelled_first_then_the_recordings_held_locally(self):
        asked = []
        def lyrics(vid):
            asked.append(vid)
            return 800 if vid == 'latestPlay1' else 0
        with patch('drive_audio.cached_recordings', return_value={'heldTrack01': {}, 'olderPlay01': {}}):
            done = worker.label_vocals(self.con, sleep=lambda s: None, lyrics=lyrics)
        self.assertEqual(self.con.execute("select title from tracks where videoId='latestPlay1'").fetchone()[0],
                         'Latest', 'a new row keeps the title the player knows')
        self.assertEqual(asked, ['latestPlay1', 'olderPlay01', 'heldTrack01'], 'newest play first, nothing twice')
        self.assertEqual(done, (3, 1, False))
        self.assertEqual(vocal.known(self.con, ['latestPlay1', 'heldTrack01']), {'latestPlay1': 0.9, 'heldTrack01': 0.1})
        with patch('drive_audio.cached_recordings', return_value={}):
            self.assertEqual(worker.label_vocals(self.con, sleep=lambda s: None, lyrics=lyrics), (0, 0, False))

    def test_a_track_whose_lookup_fails_waits_and_the_others_go_on(self):
        def lyrics(vid):
            if vid == 'latestPlay1':
                raise OSError('video unavailable')
            return 0
        with patch('drive_audio.cached_recordings', return_value={}):
            self.assertEqual(worker.label_vocals(self.con, sleep=lambda s: None, lyrics=lyrics), (1, 0, False))
            self.assertEqual(worker.label_vocals(self.con, sleep=lambda s: None, lyrics=lyrics), (0, 0, False),
                             'the failed one waits a day instead of heading every round')
        self.assertEqual(vocal.unlabelled(self.con, ['latestPlay1', 'olderPlay01']), ['latestPlay1'])

    def test_failures_in_a_row_pause_the_round(self):
        def lyrics(vid):
            raise OSError('YouTube Music refused')
        held = {f'heldTrack{i:02d}': {} for i in range(5)}
        with patch('drive_audio.cached_recordings', return_value=held):
            self.assertEqual(worker.label_vocals(self.con, sleep=lambda s: None, lyrics=lyrics), (0, 0, True))
        self.assertEqual(len(vocal.unlabelled(self.con, list(held))), 5, 'nothing stored')

    def test_after_plays_and_downloads_the_labeller_walks_the_whole_archive(self):
        # #474: the rest of the playable archive comes next, a chunk at a time, and the walk starts over at its end.
        player.local_audio.table(self.con)
        archive = [f'archTrack{i:02d}' for i in range(7)]
        self.con.executemany("insert into local_audio(videoId,state) values(?,?)",
                             [(vid, 'error' if vid == 'archTrack03' else 'ready') for vid in archive])
        self.con.execute("update tracks set lyrics_chars=null where videoId='doneTrack01'")
        self.con.execute("insert into tracks(videoId,title,lyrics_chars) values('archTrack01','Done',0)")
        self.con.commit()
        worker._vocal_waiting['archTrack05'] = time.monotonic() + 60   # failed a moment ago: waits
        asked = []
        def lyrics(vid):
            asked.append(vid)
            return 0
        with patch.object(worker, 'VOCAL_ARCHIVE_CHUNK', 2), patch.object(worker, 'VOCAL_ARCHIVE_STEPS', 3), \
                patch('drive_audio.cached_recordings', return_value={'heldTrack01': {}}):
            self.assertEqual(worker.label_vocals(self.con, sleep=lambda s: None, lyrics=lyrics, limit=6), (6, 0, False))
            self.assertEqual(asked, ['latestPlay1', 'doneTrack01', 'olderPlay01', 'heldTrack01', 'archTrack00',
                                     'archTrack02'], 'plays, downloads, then the archive; labelled and broken rows skipped')
            worker.label_vocals(self.con, sleep=lambda s: None, lyrics=lyrics, limit=6)
            self.assertEqual(asked[6:], ['archTrack04', 'archTrack06'], 'the walk goes on where it stopped, past a waiting one')
            self.assertEqual(worker._vocal_archive_after, [0], 'at the end it starts over')
        self.assertEqual(vocal.unlabelled(self.con, archive), ['archTrack03', 'archTrack05'])

    def test_only_youtube_ids_are_looked_up(self):
        self.assertEqual(vocal.unlabelled(self.con, ['sp:abc', 'sc:1', 'tt:2', 'latestPlay1', 'latestPlay1']),
                         ['latestPlay1'])


if __name__ == '__main__':
    unittest.main()
