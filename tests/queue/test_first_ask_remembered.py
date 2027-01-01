"""A page's first ask for tracks answers at once from the options the worker offered last (#396): in single-track
mode nothing is committed, and a full selection on a worker that had just started took 13-99 s of silence."""
import json
import sqlite3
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
            self.add_track(number)
        self.con.commit()

    def add_track(self, number):
        vid = 'sc:' + str(number)
        path = self.root / 'cache' / 'audio' / str(number) / 'audio.m4a'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'x' * 2048)
        self.paths[vid] = path
        self.con.execute("insert into local_audio(videoId,state,path,title,artists,updated) values(?,'ready',?,?,?,?)",
                         (vid, str(path), str(number), 'Fixture', number))
        return vid

    def with_spares(self, count):
        """The kept answer as a selection with spares writes it: `count` more playable tracks under `spare`."""
        path = player._options_file()
        saved = json.loads(path.read_text(encoding='utf-8'))
        model = (saved['answer']['tracks'] + saved['answer']['exploration'])[0]
        spares = [dict(model, videoId=self.add_track(10 + n), title=str(10 + n), spare=True,
                       queue_id=-(1000 + n), audio_url='/api/audio?v=sc:' + str(10 + n)) for n in range(count)]
        self.con.commit()
        saved['answer']['spare'] = spares
        path.write_text(json.dumps(saved), encoding='utf-8')
        return [t['videoId'] for t in spares]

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
        self.assertEqual(player._options_file(), self.root / 'last-options.json', 'beside its database')
        self.assertIn('remembered', player._timing.steps, 'the slow-answer line names the step')

    def test_a_track_rejected_since_is_left_out(self):
        offered = self.offered()
        self.con.execute('insert into disliked(videoId) values(?)', (offered[0],))
        self.con.execute('insert into unplayable(videoId) values(?)', (offered[1],))
        self.con.commit()
        music._dis_cache['at'] = 0.0
        self.assertEqual(ids(self.first_ask()), offered[2:])

    def test_the_same_song_rejected_under_another_id_is_left_out(self):
        offered = self.offered()
        song = next(t for t in self.last['tracks'] + self.last['exploration'] if t['videoId'] == offered[0])
        self.con.execute('insert into disliked(videoId,title,artists) values(?,?,?)',
                         ('another-upload', song['title'], 'Fixture'))
        self.con.commit()
        music._dis_cache['at'] = 0.0
        self.assertEqual(ids(self.first_ask()), offered[1:])

    def test_a_damaged_track_in_the_file_runs_the_selection(self):
        self.offered()
        path = player._options_file()
        saved = json.loads(path.read_text(encoding='utf-8'))
        for t in saved['answer']['tracks'] + saved['answer']['exploration']:
            t['title'] = 5
        path.write_text(json.dumps(saved), encoding='utf-8')
        with patch.object(player, '_exploration_options', return_value=[]) as selection:
            player.next_tracks(view=True, explore=True)
        selection.assert_called_once()

    def test_an_answer_without_audio_leaves_no_options(self):
        self.offered()
        player._remember_options({'tracks': [], 'exploration': [{'videoId': 'x'}]})
        self.assertFalse(player._options_file().exists())

    def test_a_skip_burst_does_not_carry_over(self):
        self.offered()
        path = player._options_file()
        saved = json.loads(path.read_text(encoding='utf-8'))
        for t in saved['answer']['exploration']:
            t['start_fraction'] = .4
        saved['answer'].update(discovery_reserve=12, skip_burst=3)
        path.write_text(json.dumps(saved), encoding='utf-8')
        answer = self.first_ask()
        self.assertEqual({t['start_fraction'] for t in answer['exploration']}, {0})
        self.assertEqual((answer['skip_burst'], answer['discovery_reserve']), (0, player.play_queue.DISCOVERY_RESERVE))
        old = {t['queue_id'] for t in saved['answer']['exploration']}
        self.assertFalse(old & {t['queue_id'] for t in answer['exploration']}, 'options get fresh ids')
        self.assertTrue(all(t['queue_id'] < 0 for t in answer['exploration']))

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

    def test_the_spares_come_along_checked_as_the_options_are(self):
        # #578: a window opened twice in a row used up the options left, and its first skip waited 24 s for the worker.
        offered = self.offered()
        spares = self.with_spares(4)
        self.con.execute("insert into served(videoId,at) values(?,datetime('now'))", (spares[0],))
        self.con.commit()
        self.paths[spares[1]].unlink()
        with patch.object(player, '_started', {(music.DB, spares[2])}):
            answer = self.first_ask()
        self.assertEqual(ids(answer), offered, 'the options as before')
        self.assertEqual([t['videoId'] for t in answer['spare']], spares[3:],
                         'no spare that was served, lost its audio or started since')
        spare = answer['spare'][0]
        self.assertTrue(spare['spare'] and spare['audio_url'])
        self.assertEqual(spare['start_fraction'], 0)
        self.assertLess(spare['queue_id'], 0)
        self.assertNotEqual(spare['queue_id'], -1003, 'a fresh id, as the options get')

    def test_a_spare_already_among_the_options_is_not_offered_twice(self):
        offered = self.offered()
        self.with_spares(1)
        path = player._options_file()
        saved = json.loads(path.read_text(encoding='utf-8'))
        saved['answer']['spare'].append(dict(saved['answer']['spare'][0], videoId=offered[0]))
        path.write_text(json.dumps(saved), encoding='utf-8')
        answer = self.first_ask()
        self.assertEqual([t['videoId'] for t in answer['spare']], ['sc:10'])

    def test_when_only_spares_are_left_one_of_them_starts(self):
        offered = self.offered()
        spares = self.with_spares(3)
        for vid in offered:
            self.con.execute("insert into served(videoId,at) values(?,datetime('now'))", (vid,))
        self.con.commit()
        answer = self.first_ask()
        self.assertEqual(ids(answer), spares[:1])
        self.assertNotIn('spare', answer['exploration'][0], 'the track to start with is an option')
        self.assertEqual([t['videoId'] for t in answer['spare']], spares[1:])

    def test_a_kept_answer_without_a_spare_list_still_answers(self):
        offered = self.offered()
        path = player._options_file()
        saved = json.loads(path.read_text(encoding='utf-8'))
        saved['answer'].pop('spare', None)
        path.write_text(json.dumps(saved), encoding='utf-8')
        answer = self.first_ask()
        self.assertEqual((ids(answer), answer['spare']), (offered, []))

    def test_a_damaged_spare_list_keeps_the_options(self):
        offered = self.offered()
        path = player._options_file()
        saved = json.loads(path.read_text(encoding='utf-8'))
        saved['answer']['spare'] = 5
        path.write_text(json.dumps(saved), encoding='utf-8')
        answer = self.first_ask()
        self.assertEqual((ids(answer), answer['spare']), (offered, []))

    def test_an_answer_with_only_spares_is_kept(self):
        self.offered()
        player._remember_options({'tracks': [], 'exploration': [], 'spare': [{'videoId': 'x', 'audio_url': '/a'}]})
        self.assertTrue(player._options_file().exists())

    def keep(self, number, days_ago=5):
        """A held, playable track the listener heard through days ago (#490's kept tracks)."""
        vid = self.add_track(number)
        self.con.execute("insert into plays(videoId,title,artists,outcome,at,reward) "
                         "values(?,?,'Fixture','done',datetime('now',?),1.0)", (vid, str(number), f'-{days_ago} day'))
        self.con.commit()
        return vid

    def test_kept_tracks_fill_up_a_remembered_answer_that_runs_low(self):
        # #580: a third open in a row had used up the options and the spares; the first skip waited 21-26 s.
        offered = self.offered()
        kept = [self.keep(20 + n) for n in range(6)]
        for vid in offered[1:]:
            self.con.execute("insert into served(videoId,at) values(?,datetime('now'))", (vid,))
        self.con.commit()
        answer = self.first_ask()
        self.assertEqual(ids(answer), offered[:1], 'what is left of the remembered options comes first')
        spares = answer['spare']
        self.assertEqual(len(spares), player.REMEMBERED_FILL - 1, 'filled up to REMEMBERED_FILL in all')
        self.assertTrue(set(t['videoId'] for t in spares) <= set(kept))
        self.assertTrue(all(t['spare'] and t['favourite'] and t['audio_url'] and t['queue_id'] < 0 for t in spares))

    def test_kept_tracks_start_when_nothing_of_the_remembered_answer_is_left(self):
        offered = self.offered()
        kept = [self.keep(20 + n) for n in range(2)]
        for vid in offered:
            self.con.execute("insert into served(videoId,at) values(?,datetime('now'))", (vid,))
        self.con.commit()
        answer = self.first_ask()
        self.assertEqual(ids(answer) + [t['videoId'] for t in answer['spare']], kept, 'least recently played first')
        self.assertNotIn('spare', answer['exploration'][0])

    def test_a_kept_track_served_rejected_unheld_or_started_is_not_added(self):
        offered = self.offered()
        served, disliked, lost, started, fine = (self.keep(20 + n) for n in range(5))
        for vid in offered + [served]:
            self.con.execute("insert into served(videoId,at) values(?,datetime('now'))", (vid,))
        self.con.execute('insert into disliked(videoId) values(?)', (disliked,))
        self.con.commit()
        music._dis_cache['at'] = 0.0
        self.paths[lost].unlink()
        with patch.object(player, '_started', {(music.DB, started)}):
            answer = self.first_ask()
        self.assertEqual(ids(answer) + [t['videoId'] for t in answer['spare']], [fine])

    def use_up(self):
        for vid in self.offered():
            self.con.execute("insert into served(videoId,at) values(?,datetime('now'))", (vid,))
        self.con.commit()

    def on_drive(self, *ids):
        player.drive_audio.table(self.con)
        for vid in ids:
            self.con.execute('insert or replace into drive_audio values(?,?,?,?,?,?,?)',
                             (vid, 'file' + vid.replace(':', ''), vid + '.webm', 4_000_000, 'ab' * 32, 200.0, 1.0))
        self.con.commit()

    def filled(self):
        answer = self.first_ask()
        return [t['videoId'] for t in answer['tracks'] + answer['exploration'] + answer['spare']], answer

    def test_a_kept_drive_recording_is_added_only_once_it_is_held(self):
        # H1: a shown track plays. A Drive recording not in memory or on disk is never added.
        self.use_up()
        cold, held = self.keep(20), self.keep(21)
        self.on_drive(cold, held)
        available = lambda facts: facts['file_id'] == 'file' + held.replace(':', '')
        with patch.object(player.drive_audio, 'available', side_effect=available):
            got, answer = self.filled()
        self.assertEqual(got, [held])
        self.assertEqual(answer['exploration'][0]['audio_storage'], 'google_drive')

    def test_while_drive_is_the_only_store_a_kept_local_file_is_not_added(self):
        self.use_up()
        self.keep(20)
        self.con.execute('create table if not exists audio_storage(id integer primary key check(id=1), backend text not null)')
        self.con.execute("insert or replace into audio_storage values(1,'drive')")
        self.con.commit()
        with patch.object(player, '_exploration_options', return_value=[]) as selection:
            player.next_tracks(view=True, explore=True)
        selection.assert_called_once()   # nothing playable is left, so the selection runs

    def test_a_kept_song_disliked_under_another_id_is_not_added(self):
        self.use_up()
        liked, disliked = self.keep(20), self.keep(21)
        self.con.execute("insert into disliked(videoId,title,artists) values('another-upload','21','Fixture')")
        self.con.commit()
        music._dis_cache['at'] = 0.0
        self.assertEqual(self.filled()[0], [liked])

    def test_a_known_sung_kept_track_comes_last(self):
        self.use_up()
        sung, plain = self.keep(20, days_ago=9), self.keep(21, days_ago=5)
        with patch.object(player.vocal, 'known', return_value={sung: 1.0}):
            self.assertEqual(self.filled()[0], [plain, sung])

    def test_a_failing_fill_keeps_what_is_left_of_the_remembered_answer(self):
        offered = self.offered()
        for vid in offered[1:]:
            self.con.execute("insert into served(videoId,at) values(?,datetime('now'))", (vid,))
        self.con.commit()
        with patch.object(player, '_favourite_rows', side_effect=sqlite3.OperationalError('locked')):
            self.assertEqual(self.filled()[0], offered[:1])

    def test_a_remembered_answer_with_enough_left_gets_no_kept_tracks(self):
        offered = self.offered()
        self.keep(20)
        answer = self.first_ask()
        self.assertEqual((ids(answer), answer['spare']), (offered, []))

    def test_an_ask_with_a_current_track_still_runs_a_fresh_selection(self):
        self.offered()
        with patch.object(player, '_exploration_options', return_value=[]) as selection:
            player.next_tracks(view=True, explore=True, current='sc:0')
        selection.assert_called_once()


if __name__ == '__main__':
    unittest.main()
