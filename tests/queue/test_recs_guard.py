"""The recommendations guard (#439). The owner's standing rule (2026-12-31, #434): playback must never break, and the
next thing that must never break is the recommendations. The playback guard watches the first; this test watches the
second on every PR, inside the required Python suite.

A synthetic listener in a synthetic archive: three sounds, A, B and C, a hundred held tracks each, spread evenly over
three sources so that only the sound tells them apart. The listener's record kept tracks that sound like A and skipped
tracks that sound like B. Round after round the real selection (player.next_tracks, as the window asks it) offers
options; the listener takes the first, keeps it when it sounds like A and skips it otherwise. The guard fails when the
share of A among the options, or among the tracks kept, falls under the pinned floor: a change that makes the picks
follow the listener less is caught at the PR, not by the listener days later. Seeded: the same code gives the same
numbers. A change that makes the picks better may raise the floor in the same PR."""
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
# Floors, pinned under what main gave when the guard was added (2027-01-02): options that sound like A 0.77-0.86 of the
# time (it varies with Python's hash seed) and kept plays 0.83. Without the sound pull and the taste both, the picks
# are blind to sound: 0.31 and 0.33, a third being no steering at all. Either one alone still steers (0.70-0.76).
FLOOR_OPTIONS = 0.60
FLOOR_KEPT = 0.60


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
        for s in SOUNDS:
            for i in range(PER_SOUND):
                vid = f'cand{s}{i:03d}'
                self.sound[vid] = s
                self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,1)",
                                 (vid, f'Title {vid}', f'Artist {s}{i % 25}'))
                self.con.execute('insert into tracks(videoId,title,artists,lyrics_chars) values(?,?,?,0)',
                                 (vid, f'Title {vid}', f'Artist {s}{i % 25}'))
                source_graph.link(self.con, vid, sources[i % 3])
                self.con.execute('insert into audio_features(videoId,recipe,clap_whole) values(?,?,?)',
                                 (vid, retention.SOUND_RECIPE, blob(sound_of(s))))
        # The record: kept A, skipped B, days ago (outside the session), tracks that are not offered any more.
        for i in range(40):
            for s, reward, outcome in (('A', 1.0, 'done'), ('B', -0.8, 'early')):
                vid = f'hist{s}{i:03d}'
                self.con.execute('insert into audio_features(videoId,recipe,clap_whole) values(?,?,?)',
                                 (vid, retention.SOUND_RECIPE, blob(sound_of(s))))
                self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) "
                                 "values(?,?,?,?,datetime('now','-5 day',?),?)",
                                 (vid, vid, 'Artist ' + s, outcome, f'+{i} minute', reward))
                self.con.execute("insert into unplayable(videoId) values(?)", (vid,))
        self.con.commit()

    def listen(self):
        profile = {'selection_trust': 30, 'selection_depth': 1, 'selection_metrics': {}}
        offered_a = offered = kept = kept_a = 0
        played, current = [], ''
        with patch.object(play_queue, 'trust_profile', return_value=profile), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: list(tracks)), \
             patch.object(player.local_audio, 'prefetch'), patch.object(player, '_moments', return_value={}), \
             patch.object(player, '_remember_options'):
            for round_ in range(ROUNDS):
                answer = player.next_tracks(view=True, explore=True, current=current or 'nothing', recent=played)
                options = [t for t in answer['tracks'] + answer['exploration'] if t['videoId'] in self.sound]
                self.assertTrue(options, f'round {round_}: no options')
                offered += len(options)
                offered_a += sum(self.sound[t['videoId']] == 'A' for t in options)
                track = options[0]['videoId']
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


if __name__ == '__main__':
    unittest.main()
