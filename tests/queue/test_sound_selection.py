"""Issue #174: the live picks (retention.pick_by_source) move toward tracks that sound like what the listener just kept
and away from tracks that sound like what they just skipped, from the whole-track CLAP vectors audio_features.py
stores. Without measured sound, or once the session has paused, the picks are what the sources alone give."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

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


class SoundPullTests(unittest.TestCase):
    """The pure part: likeness to kept plays pulls, likeness to skipped plays pushes."""

    def unit(self, v):
        return v / np.linalg.norm(v)

    def test_a_kept_sound_pulls_and_a_skipped_sound_pushes(self):
        vectors = {k: self.unit(v) for k, v in dict(kept=vec(0), skipped=vec(1), likeKept=vec(0, 2),
                                                     likeSkipped=vec(1, 2), other=vec(3)).items()}
        pull = retention.sound_pull([('kept', 1.0), ('skipped', -1.0)], vectors, ['likeKept', 'likeSkipped', 'other'])
        self.assertGreater(pull['likeKept'], 0.1)
        self.assertLess(pull['likeSkipped'], -0.1)
        self.assertGreater(pull['likeKept'], pull['other'])
        self.assertGreater(pull['other'], pull['likeSkipped'])

    def test_the_newest_play_counts_most(self):
        vectors = {k: self.unit(v) for k, v in dict(a=vec(0), b=vec(1), likeA=vec(0, 2), likeB=vec(1, 2),
                                                     other=vec(3)).items()}
        # newest first: a was kept just now, b was kept before it
        pull = retention.sound_pull([('a', 1.0), ('b', 1.0)], vectors, ['likeA', 'likeB', 'other'])
        self.assertGreater(pull['likeA'], pull['likeB'])

    def test_no_measured_sound_gives_no_pull(self):
        vectors = {'kept': self.unit(vec(0))}
        self.assertEqual(retention.sound_pull([('kept', 1.0)], vectors, ['unmeasured']), {})
        self.assertEqual(retention.sound_pull([('unmeasured', 1.0)], vectors, ['kept']), {})
        self.assertEqual(retention.sound_pull([], vectors, ['kept']), {})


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
