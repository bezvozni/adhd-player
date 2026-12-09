import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import intro
import music
import player
import retention
import session_mood


class SessionMoodTests(unittest.TestCase):
    def profile(self):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        music.plays_table(con)
        retention.table(con)
        return con

    @staticmethod
    def play(con, vid, title, kind, ms=None, reward=None, queue_id=None):
        con.execute("""insert into plays(videoId,title,artists,outcome,reaction_ms,queue_id,at,reward)
            values(?,?,'',?,?,?,datetime('now'),?)""", (vid, title, kind, ms, queue_id, reward))

    def test_new_listener_changes_direction_without_inheriting_owner_session(self):
        owner, guest = self.profile(), self.profile()
        candidates = [dict(videoId='a', title='Techno'), dict(videoId='b', title='Synthwave')]
        self.play(owner, 'heard', 'Techno', 'like', reward=1)
        owner_score = session_mood.adjustments(owner, candidates)['a']['score']
        self.assertGreater(owner_score, 0)
        self.assertEqual(session_mood.adjustments(guest, candidates), {})
        self.play(guest, 'heard-b', 'Synthwave', 'early', 490)
        score = session_mood.adjustments(guest, candidates)
        self.assertLess(score['b']['score'], score['a']['score'])
        self.assertEqual(session_mood.adjustments(owner, candidates)['a']['score'], owner_score)

        # A change within this very session can outweigh a recent explicit like.
        self.play(owner, 'heard-2', 'Techno', 'early', 330)
        self.play(owner, 'heard-3', 'Techno', 'early', 290)
        score = session_mood.adjustments(owner, candidates)
        self.assertLess(score['a']['score'], score['b']['score'])
        self.assertEqual(score['a']['revision'], 3)
        owner.execute("update plays set at=datetime('now','-21 minutes')")
        self.assertEqual(session_mood.adjustments(owner, candidates), {})

    def test_repeated_quick_skips_supply_baseline_for_a_real_hesitation(self):
        con = self.profile()
        for i, ms in enumerate((300, 310, 325)):
            self.play(con, str(i), 'Ambient', 'early', ms)
        self.assertLess(session_mood.recent(con)[-1][1], 0)
        self.play(con, 'linger', 'Techno', 'early', 930)
        self.assertGreater(session_mood.recent(con)[-1][1], 0)
        self.play(con, 'unheard', 'Other', 'early')
        self.play(con, 'too-short', 'Other', 'early', 25)
        self.assertEqual(session_mood.recent(con)[-1][0]['videoId'], 'linger')

    def test_only_audible_prefix_changes_the_acoustic_session_vote(self):
        con = self.profile()
        shape = (len(intro.PREFIXES), len(intro.TRAITS), 4)
        feature = np.zeros(shape, dtype=np.float32)
        intro.cache(con, 'heard', 'h', feature)
        similar = feature.copy()
        similar[intro.PREFIXES.index(.5):] = 1.
        intro.cache(con, 'same', 's', similar)
        intro.cache(con, 'other', 'o', np.ones_like(feature))
        self.play(con, 'heard', 'Unknown', 'early', 330, queue_id=9)
        intro.observe(con, dict(kind='early', videoId='heard', queue_id=9,
                                manual_switch=True, played=[[0, 1.9]]))
        score = session_mood.adjustments(con, [dict(videoId='same'), dict(videoId='other')])
        self.assertLess(score['same']['score'], score['other']['score'])
        con.execute("update intro_exposure set observed_at=datetime('now','-1 day')")
        self.assertEqual(intro.scores(con, ['same', 'other']), {})

    def test_confirmed_skip_keeps_explicit_like_and_durable_weights(self):
        with tempfile.TemporaryDirectory(dir=Path(music.HERE) / 'cache') as folder, patch.object(
            music, 'DB', str(Path(folder) / 'music.sqlite')
        ), patch.object(player.feedback, 'submit') as submit, patch.object(player.local_audio, 'finish'):
            con = music.db()
            try:
                player._tables(con)
                track = dict(videoId='liked-artist', title='Techno', artists='Fixture')
                con.execute("insert into liked(videoId,title,artists) values('liked-artist','Techno','Fixture')")
                con.commit()
                retention.record(con, threading.Lock(), track, 'like', 1, 100)
                weights = con.execute('select key,n,sum_r from arm order by key').fetchall()
                player.on_event(dict(track, kind='early', manual_switch=True, reaction_ms=291, dwell=.291, dur=100,
                                     played=[[0, .291]]))
                self.assertEqual(con.execute('select reaction_ms from plays').fetchone()[0], 291)
                self.assertEqual(con.execute('select played_json from plays').fetchone()[0], '[[0.0, 0.291]]',
                                 'What really sounded is kept, not only its sum')
                self.assertEqual(con.execute('select key,n,sum_r from arm order by key').fetchall(), weights)
                self.assertEqual(con.execute('select count(*) from liked').fetchone()[0], 1)
                self.assertEqual(con.execute('select count(*) from disliked').fetchone()[0], 0)
                submit.assert_not_called()
            finally:
                con.close()
