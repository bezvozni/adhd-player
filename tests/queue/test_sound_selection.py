"""Issue #174: the live picks (retention.pick_by_source) move toward tracks that sound like what the listener just kept
and away from tracks that sound like what they just skipped, from the whole-track CLAP vectors audio_features.py
stores. Without measured sound, or once the session has paused, the picks are what the sources alone give."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import audio_features
import drive_audio
import music
import player
import retention
import source_graph
from tests.paths import ROOT

DIM = 8


def vec(*hot):
    v = np.full(DIM, 0.05, dtype=np.float32)
    for i in hot:
        v[i] = 1.0
    return v


def blob(v):
    return np.asarray(v, dtype='<f2').tobytes()


REFERENCE = np.full(DIM, 0.05, dtype=np.float32)   # the archive's usual sound: nothing in particular


class SoundPullTests(unittest.TestCase):
    """The pure part: likeness to kept plays pulls, likeness to skipped plays pushes."""

    def unit(self, v):
        return v / np.linalg.norm(v)

    def test_the_recipe_is_the_one_audio_features_stores(self):
        self.assertEqual(retention.SOUND_RECIPE, audio_features.RECIPE)

    def test_a_lone_candidate_that_sounds_like_the_kept_plays_is_pulled(self):
        # Review of #174: centred on the candidates and plays, a single candidate always pointed away from them.
        vectors = {k: self.unit(v) for k, v in dict(kept1=vec(0), kept2=vec(0, 5), like=vec(0, 2)).items()}
        pull = retention.sound_pull([('kept1', 1.0), ('kept2', 1.0)], vectors, ['like'], REFERENCE)
        self.assertGreater(pull['like'], 0.3)

    def test_a_kept_sound_pulls_and_a_skipped_sound_pushes(self):
        vectors = {k: self.unit(v) for k, v in dict(kept=vec(0), skipped=vec(1), likeKept=vec(0, 2),
                                                     likeSkipped=vec(1, 2), other=vec(3)).items()}
        pull = retention.sound_pull([('kept', 1.0), ('skipped', -1.0)], vectors, ['likeKept', 'likeSkipped', 'other'],
                                     REFERENCE)
        self.assertGreater(pull['likeKept'], 0.1)
        self.assertLess(pull['likeSkipped'], -0.1)
        self.assertGreater(pull['likeKept'], pull['other'])
        self.assertGreater(pull['other'], pull['likeSkipped'])

    def test_the_newest_play_counts_most(self):
        vectors = {k: self.unit(v) for k, v in dict(a=vec(0), b=vec(1), likeA=vec(0, 2), likeB=vec(1, 2),
                                                     other=vec(3)).items()}
        # newest first: a was kept just now, b was kept before it
        pull = retention.sound_pull([('a', 1.0), ('b', 1.0)], vectors, ['likeA', 'likeB', 'other'], REFERENCE)
        self.assertGreater(pull['likeA'], pull['likeB'])

    def test_no_measured_sound_gives_no_pull(self):
        vectors = {'kept': self.unit(vec(0))}
        self.assertEqual(retention.sound_pull([('kept', 1.0)], vectors, ['unmeasured'], REFERENCE), {})
        self.assertEqual(retention.sound_pull([('unmeasured', 1.0)], vectors, ['kept'], REFERENCE), {})
        self.assertEqual(retention.sound_pull([], vectors, ['kept'], REFERENCE), {})
        self.assertEqual(retention.sound_pull([('kept', 1.0)], vectors, ['kept'], None), {}, 'no usual sound yet')


    def test_sound_near_says_how_alike_each_option_sounds_to_the_session_and_the_others(self):
        # #507: the page's immediate choice weighs these likenesses by how long each track held the listener.
        vectors = {k: self.unit(v) for k, v in dict(kept=vec(0), skipped=vec(1), likeKept=vec(0, 2),
                                                     likeSkipped=vec(1, 2)).items()}
        near = retention.sound_near(vectors, ['likeKept', 'likeSkipped', 'unmeasured'],
                                    ['kept', 'skipped', 'likeKept', 'likeSkipped', 'unmeasured'], REFERENCE)
        self.assertEqual(set(near), {'likeKept', 'likeSkipped'}, 'only measured tracks')
        self.assertGreater(near['likeKept']['kept'], near['likeKept']['skipped'])
        self.assertGreater(near['likeSkipped']['skipped'], near['likeSkipped']['kept'])
        self.assertNotIn('likeKept', near['likeKept'], 'not against itself')
        self.assertIn('likeSkipped', near['likeKept'], 'against the other options too')
        self.assertTrue(all(-1 <= v <= 1 and round(v, 3) == v for row in near.values() for v in row.values()))
        self.assertEqual(retention.sound_near(vectors, ['likeKept'], ['kept'], None), {}, 'no usual sound yet')


class SoundPickTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / 'cache'
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix='test-sound-sel-', dir=cache)
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(music, 'DB', str(Path(tmp.name) / 'music.sqlite')))
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        music.plays_table(self.con)
        music.pool_table(self.con)
        self.con.execute('create table if not exists audio_features(videoId text primary key, recipe text, '
                         'panns_whole blob, panns_first30 blob, panns_emb blob, clap_whole blob, clap_first30 blob, '
                         'duration_s real, device text, created real)')
        sid = source_graph.register(self.con, 'youtube', 'radio', 'RD_SAME', 'Same Radio')
        sounds = dict(keptTrack01=vec(0), skipTrack01=vec(1), likeKept001=vec(0, 2), likeSkip001=vec(1, 2),
                      otherSound1=vec(3), otherSound2=vec(4))
        for vid, v in sounds.items():
            self.con.execute('insert into tracks(videoId,title,artists,lyrics_chars) values(?,?,?,0)',
                             (vid, vid, 'Artist ' + vid))
            source_graph.link(self.con, vid, sid)
            self.con.execute('insert into audio_features(videoId,recipe,clap_whole) values(?,?,?)',
                             (vid, retention.SOUND_RECIPE, blob(v)))
        # the rest of the archive: no sound in particular, around the usual one
        rng = np.random.default_rng(7)
        for i in range(120):
            self.con.execute('insert into audio_features(videoId,recipe,clap_whole) values(?,?,?)',
                             (f'{i:02d}archive{i:03d}', retention.SOUND_RECIPE, blob(0.5 + 0.1 * rng.normal(size=DIM))))
        self.con.commit()
        retention._sound_reference_memo.clear()
        self.addCleanup(retention._sound_reference_memo.clear)
        self.enterContext(patch.object(retention, 'SOUND_ASYNC', False))   # read at once; one test below waits instead
        self.on_drive(*sounds, *(f'freshTrack{i}' for i in range(10)))

    def on_drive(self, *ids, size=4_000_000):
        drive_audio.table(self.con)
        for vid in ids:
            self.con.execute('insert or replace into drive_audio values(?,?,?,?,?,?,?)',
                             (vid, 'file-' + vid, vid + '.webm', size, 'ab' * 32, 200.0, 1.0))
        self.con.commit()

    def play(self, vid, reward, minutes_ago):
        at = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(time.time() - 60 * minutes_ago))
        self.con.execute('insert into plays(videoId,title,artists,at,reward,outcome) values(?,?,?,?,?,?)',
                         (vid, vid, 'Artist ' + vid, at, reward, 'skip' if reward < 0 else 'end'))
        self.con.commit()

    def cands(self, *ids):
        return [dict(videoId=v, title=v, artists='Artist ' + v, source='youtube_recommendations') for v in ids]

    def pick(self, *ids):
        return retention.pick(self.con, self.cands(*ids), len(ids), sampling=False, mode='source_only')

    def test_the_options_carry_their_sound_likeness_to_the_session(self):
        # #507: each option the page may choose comes with how alike it sounds to the latest plays, so the choice of
        # the track after the next one can lean toward what held the listener at once, without a new answer.
        import play_queue
        for vid in ('likeKept001', 'likeSkip001', 'otherSound1', 'otherSound2'):
            self.con.execute("insert or replace into local_audio(videoId,state,title,artists,updated) "
                             "values(?,'ready',?,?,1)", (vid, vid, 'Artist ' + vid))
        self.con.commit()
        self.play('skipTrack01', -0.8, 3)
        self.play('keptTrack01', 1.0, 1)
        profile = {'selection_trust': 30, 'selection_depth': 1, 'selection_metrics': {}}
        with patch.object(play_queue, 'trust_profile', return_value=profile), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: tracks), \
             patch.object(player.local_audio, 'prefetch'), \
             patch.object(player, '_snippet_parts', return_value={'likeKept001': [
                 {'kind': 'head', 'at_s': 0.0, 'from_s': 0.0}, {'kind': 'moment1', 'at_s': 42.0, 'from_s': 3.0}]}):
            options = {t['videoId']: t for t in player.next_tracks(current='curTrack001', view=True, explore=True)['exploration']}
        self.assertEqual(options.get('likeKept001', {}).get('moments'), [42.0], 'its signature moments too (#556)')
        self.assertNotIn('moments', options.get('likeSkip001', {}))
        self.assertEqual(options['likeKept001']['snippet'][1], {'kind': 'moment1', 'at_s': 42.0, 'from_s': 3.0},
                         'and where its snippet lies (#557)')
        self.assertIn('likeKept001', options)
        self.assertIn('likeSkip001', options)
        like_kept, like_skip = options['likeKept001']['sound_near'], options['likeSkip001']['sound_near']
        self.assertGreater(like_kept['keptTrack01'], like_kept['skipTrack01'])
        self.assertGreater(like_skip['skipTrack01'], like_skip['keptTrack01'])
        self.assertIn('likeSkip001', like_kept, 'and to the other options')

    def test_options_are_compared_with_the_pages_latest_plays_before_the_worker_records_them(self):
        # Review of #507: while the listener skims, a skip reaches the plays table after the next ask.
        options = [{'videoId': 'likeKept001'}, {'videoId': 'likeSkip001'}]
        player._recent.order = ('otherSound1', 'skipTrack01')
        self.addCleanup(setattr, player._recent, 'order', ())
        near = player._sound_near(self.con, options, 'curTrack001')
        self.assertGreater(near['likeSkip001']['skipTrack01'], near['likeKept001']['skipTrack01'])
        self.assertIn('otherSound1', near['likeKept001'])

    def drive_asks(self):
        """The recordings asked from Drive by one answer while Drive is the only store and almost nothing is cached."""
        import play_queue
        ready = ['likeKept001', 'likeSkip001', 'otherSound1', *(f'freshTrack{i}' for i in range(10)), 'cachedTrak1']
        for vid in ready:
            self.con.execute("insert or replace into local_audio(videoId,state,title,artists,updated) "
                             "values(?,'ready',?,?,1)", (vid, vid, 'Artist ' + vid))
        self.con.commit()
        profile = {'selection_trust': 30, 'selection_depth': 1, 'selection_metrics': {}}
        real = player.local_audio.availability
        with patch.object(play_queue, 'trust_profile', return_value=profile), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: tracks), \
             patch.object(player.local_audio, 'availability',
                          side_effect=lambda con: {**real(con), 'cloud_primary': True, 'cloud': {'cachedTrak1'}}), \
             patch.object(player.local_audio, 'prefetch') as prefetch:
            player.next_tracks(current='curTrack001', view=True, explore=True)
        return [vid for call in prefetch.call_args_list for vid in call.args[1]]

    def test_drive_is_asked_first_for_what_sounds_like_the_held_tracks(self):
        # #528: while Drive is the only store only cached recordings are offered, so the session's sound reached the
        # options only if the walk happened to fetch alike tracks. Now the sound decides what is fetched.
        self.play('skipTrack01', -0.8, 3)
        self.play('keptTrack01', 1.0, 1)
        asked = self.drive_asks()
        self.assertEqual(asked[0], 'likeKept001', 'the track that sounds like the held one is fetched first')
        self.assertNotEqual(asked[1], 'likeSkip001')

    def sound_first(self, cold, walkable, cached=()):
        rows = [(vid, vid, 'Artist ' + vid) for vid in dict.fromkeys([*cold, *walkable])]
        return player._sound_first(self.con, cold, rows, set(cached), 'curTrack001')

    def test_the_order_of_drive_asks(self):
        self.play('skipTrack01', -0.8, 3)
        self.play('keptTrack01', 1.0, 1)
        self.assertEqual(self.sound_first(['likeSkip001', 'freshTrack1'], ['likeKept001', 'freshTrack2']),
                         ['likeKept001', 'freshTrack1', 'likeSkip001'],
                         'alike to the held track from the whole archive first, the usual asks next, '
                         'alike to the skip last')
        self.assertEqual(self.sound_first(['freshTrack1'], ['likeKept001'], cached={'likeKept001'}), ['freshTrack1'],
                         'a cached recording is not asked')

    def test_equal_skips_leave_the_walks_order(self):
        # Review of #528: equal rewards minus their mean are 1e-16, not 0, and that rounding decided the order.
        for minutes, vid in ((5, 'keptTrack01'), (3, 'skipTrack01'), (1, 'otherSound2')):
            self.play(vid, -0.8, minutes)
        self.assertEqual(self.sound_first(['freshTrack1', 'likeSkip001', 'likeKept001'], ['otherSound1']),
                         ['freshTrack1', 'likeSkip001', 'likeKept001'])

    def test_the_walks_usual_asks_keep_two_places(self):
        rng = np.random.default_rng(3)
        alike = [f'alikeKept{i:02d}' for i in range(10)]
        for vid in alike:
            self.con.execute('insert into audio_features(videoId,recipe,clap_whole) values(?,?,?)',
                             (vid, retention.SOUND_RECIPE, blob(vec(0) + 0.05 * rng.random(DIM))))
        self.on_drive(*alike)
        self.play('skipTrack01', -0.8, 3)
        self.play('keptTrack01', 1.0, 1)
        asked = self.sound_first(['freshTrack1', 'freshTrack2', 'freshTrack3'], alike)[:player.COLD_PREFETCH]
        self.assertEqual(asked[:4], [vid for vid in asked if vid.startswith('alike')][:4])
        self.assertEqual(asked[4:], ['freshTrack1', 'freshTrack2'], 'so Drive keeps bringing new sounds too')

    def test_a_lone_skip_fetches_what_sounds_least_like_it(self):
        self.con.execute('insert into audio_features(videoId,recipe,clap_whole) values(?,?,?)',
                         ('unlikeSkip1', retention.SOUND_RECIPE, blob(vec(0, 2, 3, 4, 5, 6, 7))))
        self.on_drive('unlikeSkip1')
        self.play('skipTrack01', -0.8, 1)
        asked = self.sound_first(['freshTrack1'], ['likeSkip001', 'unlikeSkip1'])
        self.assertEqual(asked[0], 'unlikeSkip1', 'one skip already steers')
        self.assertNotIn('likeSkip001', asked)

    def test_kept_tracks_keep_pulling_when_the_session_goes_well(self):
        # Review of #528: centred on their mean, two kept plays pulled nothing at all.
        self.play('otherSound2', 1.0, 3)
        self.play('keptTrack01', 1.0, 1)
        self.assertEqual(self.sound_first(['freshTrack1'], ['likeKept001'])[0], 'likeKept001')

    def test_only_fetchable_tracks_that_may_play_are_asked_by_sound(self):
        self.play('skipTrack01', -0.8, 3)
        self.play('keptTrack01', 1.0, 1)
        self.con.execute("delete from drive_audio where videoId='likeKept001'")   # not registered: never downloads
        self.con.commit()
        self.assertNotIn('likeKept001', self.sound_first(['freshTrack1'], ['likeKept001']))
        self.on_drive('likeKept001', size=drive_audio.MAX_TRACK_BYTES + 1)         # a long mix
        self.assertNotIn('likeKept001', self.sound_first(['freshTrack1'], ['likeKept001']))
        self.on_drive('likeKept001')
        with patch.object(music, 'title_rules_fail', side_effect=lambda title, artists: title == 'likeKept001'):
            self.assertNotIn('likeKept001', self.sound_first(['freshTrack1'], ['likeKept001']), 'title rules hold')
        rows = [(vid, vid, 'Artist ' + vid) for vid in ('freshTrack1', 'likeKept001')]
        self.assertNotIn('likeKept001', player._sound_first(self.con, ['freshTrack1'], rows, set(), 'likeKept001'),
                         'nor the current track')
        self.assertNotIn('likeKept001', player._sound_first(self.con, ['freshTrack1'], rows, set(), 'cur',
                                                            exclude={'likeKept001'}), 'nor one asked already')
        self.assertEqual(self.sound_first(['freshTrack1'], ['keptTrack01', 'likeKept001'])[0], 'likeKept001',
                         "nor the session's own plays")

    def test_the_sound_weighs_a_sample_of_a_large_archive(self):
        self.play('skipTrack01', -0.8, 3)
        self.play('keptTrack01', 1.0, 1)
        with patch.object(player, 'SOUND_ARCHIVE_POOL', 1), \
             patch.object(retention, 'sound_pull', wraps=retention.sound_pull) as pull:
            self.sound_first(['freshTrack1'], ['likeKept001', 'likeSkip001', 'otherSound1'])
        self.assertEqual(len(pull.call_args.args[2]), 1)

    def test_the_live_worker_reads_the_archive_in_the_background(self):
        with patch.object(retention, 'SOUND_ASYNC', True), patch.dict(retention._sound, clear=True), \
             patch.object(retention, 'SOUND_ARCHIVE_CHUNK', 7), patch.object(retention, 'SOUND_ARCHIVE_PAUSE_S', 0):
            retention.sound_archive(self.con)
            known = retention._sound[retention._database(self.con)]
            deadline = time.time() + 30
            while known.get('archive_thread') is not None and time.time() < deadline:
                time.sleep(.02)
            archive = retention.sound_archive(self.con)
            self.assertIsNone(known.get('archive_thread'), 'read once: not again before SOUND_ARCHIVE_S')
        self.assertEqual(len(archive), 126, 'every measured track, read in chunks')
        self.assertIn('likeKept001', archive)

    def test_the_panel_counts_the_sound_the_picks_know_without_reading_it(self):
        # #538: the algorithm panel shows how many tracks' sound the picks know; asking reads nothing and starts nothing.
        with patch.object(retention, 'SOUND_ASYNC', True), patch.dict(retention._sound, clear=True), \
             patch.object(retention, 'SOUND_ARCHIVE_PAUSE_S', 0):
            self.assertIsNone(retention.sound_measured(self.con))
            self.assertEqual(retention._sound, {}, 'no memory and no thread for a count')
            retention.sound_archive(self.con)
            known = retention._sound[retention._database(self.con)]
            deadline = time.time() + 30
            while known.get('archive_thread') is not None and time.time() < deadline:
                time.sleep(.02)
            self.assertEqual(retention.sound_measured(self.con), 126)

    def test_a_longer_hold_pulls_drive_toward_its_sound(self):
        # Every second counts: two skips, the one held longer (a higher reward) decides what is fetched first.
        self.play('keptTrack01', -0.7, 3)   # left after a few seconds
        self.play('skipTrack01', -0.2, 1)   # held longer, still skipped
        self.assertEqual(self.drive_asks()[0], 'likeSkip001')

    def test_without_a_session_drive_is_asked_in_the_walks_order(self):
        without = self.drive_asks()
        with patch.object(retention, 'sound_known', side_effect=RuntimeError('broken')):
            self.play('keptTrack01', 1.0, 1)
            broken = self.drive_asks()
        self.assertEqual(broken, without, 'an unreadable sound record changes nothing')

    def test_a_broken_sound_record_gives_options_without_likeness(self):
        with patch.object(retention, 'sound_known', side_effect=RuntimeError('broken')):
            self.assertEqual(player._sound_near(self.con, [{'videoId': 'likeKept001'}], 'keptTrack01'), {})

    def test_the_usual_sound_is_found_whatever_the_sampling_second(self):
        # The sample starts at random points of the videoId order, seeded by the time. A start past the last id read
        # nothing, so with a small archive about one second in seven found too few vectors and the picks had no
        # sound (seen in CI); the window now goes on from the first id.
        for second in range(200):
            retention._sound_reference_memo.clear()
            self.assertIsNotNone(retention.sound_reference(self.con, now=1800000000 + second), second)

    def test_the_session_sound_orders_tracks_the_sources_cannot_tell_apart(self):
        self.play('skipTrack01', -1.0, minutes_ago=4)
        self.play('keptTrack01', 1.0, minutes_ago=1)
        out = self.pick('likeSkip001', 'otherSound1', 'likeKept001')
        self.assertEqual([t['videoId'] for t in out], ['likeKept001', 'otherSound1', 'likeSkip001'])
        self.assertIn('звучит как дослушанное', out[0]['why_pick'])
        self.assertIn('звучит как пропущенное', out[-1]['why_pick'])
        self.assertGreater(out[0]['bet_contributions']['sound'], 0)
        self.assertLess(out[-1]['bet_contributions']['sound'], 0)
        self.assertIn('sound', out[0]['bet_components'])

    def test_a_lone_committed_track_like_the_kept_plays_is_not_called_skipped(self):
        # player.py reprices the committed queue with one or two tracks (review of #174).
        self.play('keptTrack01', 1.0, minutes_ago=3)
        self.play('likeKept001', 1.0, minutes_ago=1)
        out = self.pick('otherSound2')
        self.assertNotIn('пропущенное', out[0]['why_pick'])
        out = self.pick('skipTrack01')
        self.assertNotIn('пропущенное', out[0]['why_pick'])

    def test_a_pause_between_two_plays_ends_the_session_there(self):
        self.play('skipTrack01', -1.0, minutes_ago=retention.SOUND_GAP_S / 60 + 10)
        self.play('keptTrack01', 1.0, minutes_ago=1)
        self.assertEqual(retention.session_plays(self.con), [('keptTrack01', 1.0)])

    def test_too_few_measured_tracks_give_no_usual_sound_and_no_pull(self):
        self.con.execute("delete from audio_features where videoId like '%archive%'")
        self.con.commit()
        self.play('keptTrack01', 1.0, minutes_ago=1)
        out = self.pick('likeSkip001', 'otherSound1', 'likeKept001')
        self.assertFalse(any('sound' in t['bet_contributions'] for t in out))

    def test_the_live_worker_reads_sound_in_the_background_and_the_next_pick_has_it(self):
        self.play('skipTrack01', -1.0, minutes_ago=4)
        self.play('keptTrack01', 1.0, minutes_ago=1)
        with patch.object(retention, 'SOUND_ASYNC', True), patch.dict(retention._sound, clear=True):
            first = self.pick('likeSkip001', 'otherSound1', 'likeKept001')
            self.assertFalse(any('sound' in t['bet_contributions'] for t in first), 'nothing read under the lock')
            self.wait_for_fill()
            out = self.pick('likeSkip001', 'otherSound1', 'likeKept001')
        self.assertEqual([t['videoId'] for t in out], ['likeKept001', 'otherSound1', 'likeSkip001'])

    def wait_for_fill(self):
        known = retention._sound[retention._database(self.con)]
        deadline = time.time() + 30
        while known['thread'] is not None and time.time() < deadline:
            time.sleep(.02)
        self.assertIsNone(known['thread'], 'the background lookup ended')

    def test_a_track_asked_for_while_the_lookup_runs_is_looked_up_too(self):
        # Review of #174: an id asked for while the fill read the usual sound stayed pending for 30 minutes.
        real = retention.sound_reference
        def slow_reference(con, now=None):
            retention.sound_known(self.con, ['likeKept001'])   # a pick asks for a new track meanwhile
            return real(con, now)
        with patch.object(retention, 'SOUND_ASYNC', True), patch.dict(retention._sound, clear=True), \
             patch.object(retention, 'sound_reference', side_effect=slow_reference):
            retention.sound_known(self.con, [])
            self.wait_for_fill()
            vectors, reference = retention.sound_known(self.con, ['likeKept001'])
        self.assertIn('likeKept001', vectors)
        self.assertIsNotNone(reference)

    def test_a_pause_ends_the_session_and_its_sound_no_longer_steers(self):
        self.play('keptTrack01', 1.0, minutes_ago=retention.SOUND_GAP_S / 60 + 5)
        out = self.pick('likeSkip001', 'otherSound1', 'likeKept001')
        self.assertEqual([t['videoId'] for t in out], ['likeSkip001', 'otherSound1', 'likeKept001'], 'pool order')
        self.assertFalse(any('sound' in t['bet_contributions'] for t in out))
        self.assertFalse(any('звучит' in t['why_pick'] for t in out))

    def test_an_unheard_skip_does_not_steer(self):
        self.play('keptTrack01', 1.0, minutes_ago=2)
        at = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(time.time() - 30))
        self.con.execute("insert into plays(videoId,at,reward,outcome) values('likeKept001',?,-1,'unheard')", (at,))
        self.con.commit()
        self.assertEqual(retention.session_plays(self.con), [('keptTrack01', 1.0)])

    def test_picks_work_without_the_sound_table(self):
        self.con.execute('drop table audio_features')
        self.con.commit()
        self.play('keptTrack01', 1.0, minutes_ago=1)
        out = self.pick('likeSkip001', 'otherSound1', 'likeKept001')
        self.assertEqual([t['videoId'] for t in out], ['likeSkip001', 'otherSound1', 'likeKept001'])

    def test_an_unreadable_sound_record_never_stops_a_pick(self):
        self.play('keptTrack01', 1.0, minutes_ago=1)
        with patch.object(retention, 'sound_vectors', side_effect=RuntimeError('broken')), \
             patch.object(retention, '_log_once'):
            out = self.pick('likeSkip001', 'otherSound1', 'likeKept001')
        self.assertEqual(len(out), 3)


if __name__ == '__main__':
    unittest.main()
