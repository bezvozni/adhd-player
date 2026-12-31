"""A page's first ask for tracks answers at once from the options the worker offered last (#396): in single-track
mode nothing is committed, and a full selection on a worker that had just started took 13-31 s of silence."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import music
import player
import sources  # noqa: F401  on_event imports it at the first start; a first import is not what the tests time
from tests.paths import CACHE


def ids(answer):
    return [t['videoId'] for t in answer['tracks'] + answer['exploration']]


class FirstAskRememberedTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='first-ask-', dir=CACHE)))
        for name, value in (('HERE', str(self.root)), ('DB', str(self.root / 'music.sqlite')),
                            ('_dis_cache', dict(at=0.0, ids=set(), titles=set(), pairs=set()))):
            self.enterContext(patch.object(music, name, value))
        self.enterContext(patch.object(music, 'log'))
        self.enterContext(patch.object(player.local_audio, 'finish'))
        self.enterContext(patch.object(player.feedback, 'submit'))
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        self.paths = {}
        for number in range(4):
            vid = 'sc:' + str(number)
            path = self.root / 'cache' / 'audio' / str(number) / 'audio.m4a'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'x' * 2048)
            self.paths[vid] = path
            self.con.execute("insert into local_audio(videoId,state,path,title,artists,updated) values(?,'ready',?,?,?,?)",
                             (vid, str(path), str(number), 'Fixture', number))
        self.con.commit()

    def offered(self):
        """A selection with a current track: it runs in full and its options are kept."""
        answer = self.last = player.next_tracks(view=True, explore=True, current='elsewhere')
        self.assertTrue(player._options_file().exists())
        return ids(answer)

    def first_ask(self):
        """A page's first ask: no current track. A full selection would fail the test."""
        with patch.object(player, '_exploration_options', side_effect=AssertionError('a full selection ran')):
            return player.next_tracks(view=True, explore=True)

    def test_first_ask_is_answered_from_the_options_offered_last(self):
        offered = self.offered()
        self.assertEqual(len(offered), 4)
        answer = self.first_ask()
        self.assertEqual(ids(answer), offered)
        self.assertTrue(answer['single_next'])
        self.assertEqual(len(answer['tracks']), len(self.last['tracks']), 'the named next track stays named')
        self.assertTrue(all(t['audio_url'] for t in answer['tracks'] + answer['exploration']))

    def test_what_played_since_or_lost_its_audio_is_left_out(self):
        offered = self.offered()
        served, lost, started = offered[0], offered[1], offered[2]
        self.con.execute("insert into served(videoId,at) values(?,datetime('now'))", (served,))
        self.con.commit()
        self.paths[lost].unlink()
        with patch.object(player, '_started', {(music.DB, started)}):
            answer = self.first_ask()
        self.assertEqual(ids(answer), [offered[3]])

    def test_nothing_left_or_nothing_kept_runs_the_selection(self):
        with patch.object(player, '_exploration_options', return_value=[]) as selection:
            player.next_tracks(view=True, explore=True)
        selection.assert_called_once()   # no file yet
        self.offered()
        for vid in self.paths:
            self.con.execute("insert into served(videoId,at) values(?,datetime('now'))", (vid,))
        self.con.commit()
        with patch.object(player, '_exploration_options', return_value=[]) as selection:
            player.next_tracks(view=True, explore=True)
        selection.assert_called_once()

    def test_a_broken_file_runs_the_selection(self):
        self.offered()
        player._options_file().write_text('{not json', encoding='utf-8')
        with patch.object(player, '_exploration_options', return_value=[]) as selection:
            player.next_tracks(view=True, explore=True)
        selection.assert_called_once()

    def test_an_ask_with_a_current_track_still_runs_a_fresh_selection(self):
        self.offered()
        with patch.object(player, '_exploration_options', return_value=[]) as selection:
            player.next_tracks(view=True, explore=True, current='sc:0')
        selection.assert_called_once()


if __name__ == '__main__':
    unittest.main()
