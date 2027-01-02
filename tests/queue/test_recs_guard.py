"""The recommendations guard (#439). The owner's standing rule (2026-12-31, #434): playback must never break, and the
next thing that must never break is the recommendations. The playback guard watches the first; this test watches the
second on every PR, inside the required Python suite.

A synthetic listener in a synthetic archive: three sounds, A, B and C, a hundred held tracks each, spread evenly over
three sources so that only the sound tells them apart. The listener's record kept tracks that sound like A and skipped
tracks that sound like B. Round after round the real selection (player.next_tracks, as the window asks it) offers
options; the listener takes the first, keeps it when it sounds like A and skips it otherwise. The guard fails when the
share of A among the options, or among the tracks kept, falls under the pinned floor: a change that makes the picks
follow the listener less is caught at the PR, not by the listener days later. Twenty of the kept tracks are still held,
so every answer brings kept tracks back (#490), and sixty held tracks have no measured sound, so none of them may be
offered (#567). The kept share (the first option) is the fairer floor; the options share also counts deliberate
probes of new sound. The test writes its starts and plays itself rather than through the page's events: it guards the
selection. Seeded: the same code gives the same numbers. A change that makes the picks better may raise the floor in
the same PR; one that needs a lower floor asks the owner first."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import music
import player
import play_queue
import retention
import source_graph
from tests.paths import CACHE

DIM = 16
SOUNDS = 'ABC'
PER_SOUND = 100
ROUNDS = 24
# Floors, pinned under what main gave when the guard was added (2027-01-01): new options that sound like A 0.85 of the
# time and kept plays 0.88, on every hash seed tried. Without the sound pull and the taste both, the picks are blind to
# sound and follow only what the sources and artists learn in the session: 0.48 and 0.67. Either one alone still
# steers (0.75-0.88 and 0.79-0.83).
FLOOR_OPTIONS = 0.70
FLOOR_KEPT = 0.75
# Not caught here: a reversed pull of the session's sound alone (0.77-0.83 / 0.75-0.83), because this listener's
# session agrees with their record and the taste covers for it; a session that departs from the record is #594.


def blob(v):
    return np.asarray(v, dtype='<f2').tobytes()


class RecommendationsGuard(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='recs-guard-', dir=CACHE)))
        self.enterContext(patch.object(music, 'DB', str(root / 'music.sqlite')))
        self.enterContext(patch.object(music, 'log'))
        self.enterContext(patch.object(retention, 'SOUND_ASYNC', False))
        retention._sound_reference_memo.clear()
        self.addCleanup(retention._sound_reference_memo.clear)
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        music.plays_table(self.con)
        music.pool_table(self.con)
        self.con.execute('create table if not exists audio_features(videoId text primary key, recipe text, '
                         'clap_whole blob)')
        rng = np.random.default_rng(439)
        centre = {s: np.eye(DIM, dtype=np.float32)[i] for i, s in enumerate(SOUNDS)}
        sound_of = lambda s: centre[s] + 0.35 * rng.normal(size=DIM).astype(np.float32)
        sources = [source_graph.register(self.con, 'youtube', 'radio', f'RD_{k}', f'Radio {k}') for k in range(3)]
        self.sound = {}
        for i in range(PER_SOUND):   # interleaved: no sound gains from the order of the rows
            for s in SOUNDS:
                vid = f'cand{s}{i:03d}'
                self.sound[vid] = s
                self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,1)",
                                 (vid, f'Title {vid}', f'Artist {s}{i % 25}'))
                self.con.execute('insert into tracks(videoId,title,artists,lyrics_chars) values(?,?,?,0)',
                                 (vid, f'Title {vid}', f'Artist {s}{i % 25}'))
                source_graph.link(self.con, vid, sources[i % 3])
                self.con.execute('insert into audio_features(videoId,recipe,clap_whole) values(?,?,?)',
                                 (vid, retention.SOUND_RECIPE, blob(sound_of(s))))
        # The record: kept A, skipped B, days ago (outside the session). The first 20 kept ones are still held, so
        # they come back (#490); the rest are not offered any more.
        self.kept = set()
        for i in range(40):
            for s, reward, outcome in (('A', 1.0, 'done'), ('B', -0.8, 'early')):
                vid = f'hist{s}{i:03d}'
                self.con.execute('insert into audio_features(videoId,recipe,clap_whole) values(?,?,?)',
                                 (vid, retention.SOUND_RECIPE, blob(sound_of(s))))
                self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) "
                                 "values(?,?,?,?,datetime('now','-5 day',?),?)",
                                 (vid, vid, 'Artist ' + s, outcome, f'+{i} minute', reward))
                if s == 'A' and i < 20:
                    self.sound[vid] = 'A'
                    self.kept.add(vid)
                    self.con.execute("insert into local_audio(videoId,state,title,artists,updated) "
                                     "values(?,'ready',?,?,1)", (vid, f'Title {vid}', f'Artist K{i}'))
                    self.con.execute('insert into tracks(videoId,title,artists,lyrics_chars) values(?,?,?,0)',
                                     (vid, f'Title {vid}', f'Artist K{i}'))   # no source: no source gains from them
                else:
                    self.con.execute("insert into unplayable(videoId) values(?)", (vid,))
        # Held tracks whose sound is not measured yet: never offered while enough measured ones are (#567). By an artist
        # the record kept, so that without the rule they would be offered (review of #592: 46 of them were).
        for i in range(60):
            vid = f'unms{i:03d}'
            self.sound[vid] = 'U'
            self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,1)",
                             (vid, f'Title {vid}', 'Artist A'))
            self.con.execute('insert into tracks(videoId,title,artists,lyrics_chars) values(?,?,?,0)',
                             (vid, f'Title {vid}', 'Artist A'))
            source_graph.link(self.con, vid, sources[i % 3])
        self.con.commit()

    def listen(self):
        profile = {'selection_trust': 30, 'selection_depth': 1, 'selection_metrics': {}}
        offered_a = offered = kept = 0
        self.favourites = self.unmeasured = 0
        played, current = [], ''
        with patch.object(play_queue, 'trust_profile', return_value=profile), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: list(tracks)), \
             patch.object(player.local_audio, 'prefetch'), patch.object(player, '_moments', return_value={}), \
             patch.object(player, '_remember_options'):
            for round_ in range(ROUNDS):
                answer = player.next_tracks(view=True, explore=True, current=current or 'nothing', recent=played)
                options = [t for t in answer['tracks'] + answer['exploration'] if t['videoId'] in self.sound]
                self.assertTrue(options, f'round {round_}: no options')
                new = [t for t in options if not t.get('favourite')]   # kept tracks are A by design: not counted
                offered += len(new)
                offered_a += sum(self.sound[t['videoId']] == 'A' for t in new)
                self.favourites += any(t.get('favourite') for t in options)
                self.unmeasured += sum(self.sound[t['videoId']] == 'U' for t in options)
                track = (new or options)[0]['videoId']   # the first new option: what the picks chose by sound
                liked = self.sound[track] == 'A'
                kept += liked
                self.con.execute("insert into served(videoId,at) values(?,datetime('now'))", (track,))
                self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) "
                                 "values(?,?,?,?,datetime('now',?),?)",
                                 (track, track, 'x', 'done' if liked else 'early', f'-{ROUNDS - round_} second',
                                  1.0 if liked else -0.8))
                self.con.commit()
                played.append(track)
                current = track
        return offered_a / offered, kept / ROUNDS

    def test_the_picks_follow_the_listeners_sound(self):
        options_share, kept_share = self.listen()
        self.assertGreaterEqual(options_share, FLOOR_OPTIONS,
                                f'the picks follow the listener\'s sound less than before (#439): {options_share:.2f}')
        self.assertGreaterEqual(kept_share, FLOOR_KEPT, f'fewer tracks kept than before (#439): {kept_share:.2f}')
        self.assertGreaterEqual(self.favourites, ROUNDS // 2, 'kept tracks come back (#490)')
        self.assertEqual(self.unmeasured, 0, 'no track without a measured sound is offered (#567)')


if __name__ == '__main__':
    unittest.main()
