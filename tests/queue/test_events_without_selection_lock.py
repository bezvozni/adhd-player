"""The page's events are recorded at once while a selection is in flight, and that selection still leaves a
started track out of what it offers or admits."""
import concurrent.futures
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import music
import play_queue
import player
import sources  # noqa: F401  on_event imports it at the first skip; a first import is not what the tests time
from tests.paths import CACHE

HOLD = 5        # seconds a busy selection goes on after an event is sent to it; a real one can go on for minutes
PROMPT = 1      # an event has to be recorded within this many seconds, whatever the selection is doing
PATIENCE = 120  # for steps the tests do not time: a loaded machine can take seconds to open a file


class Paused:
    """Stops the first call of one step of a selection until the test lets it go."""

    def __init__(self, step):
        self.step, self.reached, self.resume = step, threading.Event(), threading.Event()

    def __call__(self, *args, **kwargs):
        if not self.reached.is_set():
            self.reached.set()
            self.resume.wait(PATIENCE)
        return self.step(*args, **kwargs)

    def __enter__(self):
        return self

    def __exit__(self, *failure):
        self.resume.set()   # a failed test must not leave the selection waiting


def ids(tracks):
    if isinstance(tracks, dict):
        tracks = tracks['tracks'] + tracks['exploration']
    return [t['videoId'] for t in tracks]


class EventsWithoutSelectionLockTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='events-', dir=CACHE)))
        for name, value in (('HERE', str(self.root)), ('DB', str(self.root / 'music.sqlite')),
                            ('_dis_cache', dict(at=0.0, ids=set(), titles=set(), pairs=set()))):
            self.enterContext(patch.object(music, name, value))
        self.enterContext(patch.object(music, 'log'))
        self.enterContext(patch.object(player.local_audio, 'finish'))
        self.enterContext(patch.object(player.feedback, 'submit'))
        # These tests time a full selection; a page's first ask is answered from the options offered last (#396).
        self.enterContext(patch.object(player, '_remembered_options', return_value=None))
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        self.tracks = [self.ready_track(number) for number in range(3)]
        self.con.commit()

    def ready_track(self, number):
        """A synthetic recording with a complete local file, as the selection offers it."""
        track = dict(videoId='sc:' + str(number), title=str(number), artists='Fixture')
        path = self.root / 'cache' / 'audio' / str(number) / 'audio.m4a'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'x' * 2048)
        self.con.execute("insert into local_audio(videoId,state,path,title,artists,updated) values(?,'ready',?,?,?,?)",
                         (track['videoId'], str(path), track['title'], track['artists'], number))
        return track

    def queued(self, tracks):
        play_queue.append(self.con, tracks, len(tracks))
        self.con.commit()
        return play_queue.snapshot(self.con)

    def rows(self, sql):
        return self.con.execute(sql).fetchall()

    def busy_selection(self):
        """Stand in for a selection in flight: a thread holds the selection lock until the returned event is set."""
        taken, release = threading.Event(), threading.Event()

        def hold():
            with player._selection_lock:
                taken.set()
                release.wait(PATIENCE)

        holder = threading.Thread(target=hold)
        holder.start()
        self.addCleanup(holder.join)
        self.addCleanup(release.set)
        self.assertTrue(taken.wait(PATIENCE))
        return release

    def record(self, event, selection, trace=None):
        """Seconds on_event takes for this event while a selection is in flight. The selection goes on for HOLD
        seconds after the event is sent, unless the event has returned by then: an event that waits for the
        selection takes that long. The event's database connection is opened before the clock starts and does not
        wait for the disk, so the time is the event's own work and its waiting for locks, not this machine's disk."""
        con, connect, caller = music.db(), music.db, threading.get_ident()
        con.execute('pragma synchronous=off')
        con.set_trace_callback(trace)
        gives_up = threading.Timer(HOLD, selection.set)
        with patch.object(music, 'db', side_effect=lambda: con if threading.get_ident() == caller else connect()):
            gives_up.start()
            began = time.monotonic()
            try:
                player.on_event(event)
                return time.monotonic() - began
            finally:
                gives_up.cancel()

    # ---- an event does not wait for the selection lock, and writes what it always wrote ----

    def test_start_is_recorded_while_a_selection_holds_its_lock(self):
        first, second = self.queued(self.tracks[:2])
        selection = self.busy_selection()
        waited = self.record(dict(first, kind='start', bet_score=.4), selection)
        self.assertEqual(self.rows('select videoId from served'), [(first['videoId'],)])
        self.assertEqual(self.rows('select queue_id,videoId,bet,reward from bet_forecast'),
                         [(first['queue_id'], first['videoId'], .4, None)])
        self.assertEqual(self.rows('select seq,videoId,passed from play_queue'),
                         [(second['queue_id'], second['videoId'], 1)])
        self.assertEqual(self.rows('select target,next_low from queue_policy'), [(2, 1)])
        self.assertLess(waited, PROMPT, 'the start waited for the selection lock')

    def test_start_of_an_offered_option_checks_one_recording_by_key(self):
        player.drive_audio.table(self.con)
        option = dict(self.tracks[0], queue_id=-7, exploratory=True)
        statements = []
        waited = self.record(dict(option, kind='start'), self.busy_selection(), trace=statements.append)
        self.assertEqual(self.rows('select videoId from served'), [(option['videoId'],)])
        self.assertEqual(self.rows('select id,videoId from exploratory_starts'), [(-7, option['videoId'])])
        whole_tables = [sql for sql in statements
                        if ('from local_audio' in sql or 'from drive_audio' in sql)
                        and 'videoId=' not in sql and 'videoId in (' not in sql]
        self.assertEqual(whole_tables, [], 'the start read every recording to check one')
        self.assertLess(waited, PROMPT, 'the start waited for the selection lock')

    def test_start_of_an_option_without_audio_is_still_ignored(self):
        missing = dict(videoId='sc:missing', title='9', artists='Fixture', queue_id=-9, exploratory=True)
        player.on_event(dict(missing, kind='start'))
        self.assertEqual(self.rows('select count(*) from served'), [(0,)])
        self.assertEqual(self.rows('select count(*) from exploratory_starts'), [(0,)])

    def test_skip_is_recorded_while_a_selection_holds_its_lock(self):
        first = self.queued(self.tracks[:2])[0]
        player.on_event(dict(first, kind='start'))
        waited = self.record(dict(first, kind='early', manual_switch=True, dwell=4, pos=4, dur=100,
                                  played=[[0, 4]]), self.busy_selection())
        self.assertEqual(self.rows('select videoId,outcome,dwell_s,heard_s,length_s,queue_id from plays'),
                         [(first['videoId'], 'early', 4, 4, 100, first['queue_id'])])
        reward, = self.rows('select reward from plays')[0]
        self.assertEqual(reward, player.retention.reward('early', 4, 100))
        self.assertEqual(self.rows('select reward from bet_forecast'), [(reward,)])
        self.assertEqual(self.rows('select token,kind,dwell_s from queue_transitions'),
                         [('q:%d' % first['queue_id'], 'early', 4)])
        self.assertEqual(self.rows('select target,auto_streak,last_additions from queue_policy'), [(3, 0, 2)])
        self.assertLess(waited, PROMPT, 'the skip waited for the selection lock')

    def test_skip_before_sound_is_recorded_while_a_selection_holds_its_lock(self):
        first, second = self.queued(self.tracks[:2])
        waited = self.record(dict(first, kind='early', manual_switch=True, dwell=0, pos=0, dur=100, played=[]),
                             self.busy_selection())
        self.assertEqual(self.rows('select videoId,outcome,reward,dwell_s,queue_id from plays'),
                         [(first['videoId'], 'unheard', None, 0, first['queue_id'])])
        self.assertEqual(self.rows('select seq,videoId,passed from play_queue'),
                         [(second['queue_id'], second['videoId'], 1)])
        self.assertEqual(self.rows('select token,kind from queue_transitions'),
                         [('q:%d' % first['queue_id'], 'early')])
        self.assertEqual(self.rows('select count(*) from served'), [(0,)])
        self.assertLess(waited, PROMPT, 'the skip waited for the selection lock')

    def test_end_is_recorded_while_a_selection_holds_its_lock(self):
        first = self.queued(self.tracks[:1])[0]
        player.on_event(dict(first, kind='start'))
        waited = self.record(dict(first, kind='end', dwell=100, pos=100, dur=100, played=[[0, 100]]),
                             self.busy_selection())
        self.assertEqual(self.rows('select videoId,outcome,reward,dwell_s,queue_id from plays'),
                         [(first['videoId'], 'done', 1.0, 100, first['queue_id'])])
        self.assertEqual(self.rows('select token,kind from queue_transitions'),
                         [('q:%d' % first['queue_id'], 'end')])
        self.assertEqual(self.rows('select target,auto_streak,last_additions from queue_policy'), [(1, 1, 0)])
        self.assertEqual(self.rows("select n,sum_r from arm where key='art:fixture'"), [(1, 1.0)])
        self.assertLess(waited, PROMPT, 'the end waited for the selection lock')

    def test_playback_failure_is_recorded_while_a_selection_holds_its_lock(self):
        first, second = self.queued(self.tracks[:2])
        waited = self.record(dict(first, kind='unplayable:101'), self.busy_selection())
        self.assertEqual(self.rows('select videoId from unplayable'), [(first['videoId'],)])
        self.assertEqual(self.rows('select seq,videoId from play_queue'), [(second['queue_id'], second['videoId'])])
        self.assertEqual(self.rows('select count(*) from served'), [(0,)])
        self.assertLess(waited, PROMPT, 'the failure waited for the selection lock')

    # ---- a selection that was already running learns about the start ----

    def test_selection_in_flight_does_not_offer_the_track_that_started_meanwhile(self):
        everything = {t['videoId'] for t in self.tracks}
        offered = player.next_tracks(view=True, explore=True)['exploration']
        self.assertEqual(set(ids(offered)), everything)
        started = offered[0]
        # The selection has read what is excluded and now does its slow part, still holding its lock.
        with patch.object(player.local_audio, 'status', side_effect=Paused(player.local_audio.status)) as status, \
             concurrent.futures.ThreadPoolExecutor(1) as selection, status.side_effect as slow:
            running = selection.submit(player.next_tracks, view=True, explore=True)
            self.assertTrue(slow.reached.wait(PATIENCE))
            waited = self.record(dict(started, kind='start'), slow.resume)
            slow.resume.set()
            view = running.result(PATIENCE)
        self.assertEqual(self.rows('select videoId from served'), [(started['videoId'],)])
        self.assertEqual(set(ids(view)), everything - {started['videoId']})
        self.assertLess(waited, PROMPT, 'the start waited for the selection lock')

    def test_tracks_the_page_played_last_are_not_offered_before_their_starts_are_recorded(self):
        # The page sends what it played with its request: a busy worker records each start seconds later (#392).
        played = self.tracks[0]['videoId']
        offered = player.next_tracks(view=True, explore=True, recent=[played])
        self.assertEqual(set(ids(offered)), {t['videoId'] for t in self.tracks} - {played})
        self.assertEqual(set(ids(player.next_tracks(view=True, explore=True))), {t['videoId'] for t in self.tracks},
                         'what one request sent does not stay for the next')

    def test_spares_the_page_holds_are_not_offered(self):
        # The page names the spares it holds beyond its options (#478): an answer a skim waits for brings new tracks.
        held = [t['videoId'] for t in self.tracks[:2]]
        offered = player.next_tracks(view=True, explore=True, held=held)
        self.assertEqual(set(ids(offered)), {t['videoId'] for t in self.tracks} - set(held))
        self.assertEqual(player._recent.order, (), 'no play: the session sound never reads a held spare')
        self.assertEqual(set(ids(player.next_tracks(view=True, explore=True))), {t['videoId'] for t in self.tracks},
                         'what one request held does not stay for the next')

    def test_the_spares_held_do_not_count_as_plays_for_the_session_sound(self):
        seen = []
        real = player._sound_near
        def near(con, options, current):
            seen.append(tuple(getattr(player._recent, 'order', ())))
            return real(con, options, current)
        with patch.object(player, '_sound_near', side_effect=near):
            player.next_tracks(view=True, explore=True, recent=['p1'], held=[self.tracks[0]['videoId']])
        self.assertTrue(seen and all(order == ('p1',) for order in seen), seen)

    def test_tracks_the_page_played_last_are_not_admitted(self):
        played, other = self.tracks[:2]
        with patch.object(music, 'pool_ready', return_value=[dict(played), dict(other)]), \
             patch.object(player.retention, 'pick', side_effect=lambda con, tracks, n, **kw: tracks[:n]), \
             patch.object(player.local_audio, 'prepare'):
            admitted = player.next_tracks(1, recent=[played['videoId']])
        self.assertEqual(ids(admitted), [other['videoId']])

    def test_selection_in_flight_does_not_admit_the_track_that_started_meanwhile(self):
        started, other = self.tracks[:2]
        with patch.object(music, 'pool_ready', side_effect=Paused(lambda con: [dict(started), dict(other)])) as pool, \
             patch.object(player.retention, 'pick', side_effect=lambda con, tracks, n, **kw: tracks[:n]), \
             patch.object(player.local_audio, 'prepare'), \
             concurrent.futures.ThreadPoolExecutor(1) as selection, pool.side_effect as slow:
            running = selection.submit(player.next_tracks, 1)
            self.assertTrue(slow.reached.wait(PATIENCE))
            # The page plays an option it was offered earlier while the selection ranks its candidates.
            waited = self.record(dict(started, kind='start', queue_id=-7, exploratory=True), slow.resume)
            slow.resume.set()
            admitted = running.result(PATIENCE)
        self.assertEqual(ids(admitted), [other['videoId']])
        self.assertEqual(ids(play_queue.snapshot(self.con)), [other['videoId']])
        self.assertLess(waited, PROMPT, 'the start waited for the selection lock')

    def test_event_and_selection_in_flight_both_keep_their_queue_policy_changes(self):
        first, second = self.queued(self.tracks[:2])
        player.on_event(dict(first, kind='start'))
        with patch.object(player.retention, 'pick',
                          side_effect=Paused(lambda con, tracks, n, **kw: tracks[:n])) as pick, \
             patch.object(player.local_audio, 'prepare'), \
             concurrent.futures.ThreadPoolExecutor(1) as selection, pick.side_effect as slow:
            running = selection.submit(player.next_tracks, 24)
            self.assertTrue(slow.reached.wait(PATIENCE))   # it has read the policy and is pricing the queue
            waited = self.record(dict(first, kind='early', manual_switch=True, dwell=4, pos=4, dur=100,
                                      played=[[0, 4]]), slow.resume)
            slow.resume.set()
            self.assertEqual(ids(running.result(PATIENCE)), [second['videoId']])
        target, streak, additions, priced = self.rows(
            'select target,auto_streak,last_additions,pricing_key from queue_policy')[0]
        self.assertEqual((target, streak, additions), (3, 0, 2))   # written by the event
        self.assertTrue(priced)                                    # written to the same row by the selection, later
        self.assertEqual(self.rows('select token,kind from queue_transitions'),
                         [('q:%d' % first['queue_id'], 'early')])
        self.assertEqual(self.rows('select outcome from plays'), [('early',)])
        self.assertLess(waited, PROMPT, 'the skip waited for the selection lock')

    def test_queue_view_in_flight_does_not_offer_the_track_that_started_meanwhile(self):
        first, second = self.queued(self.tracks[:2])
        play_queue.policy(self.con)
        self.con.commit()
        with patch.object(player, '_blocked', side_effect=Paused(player._blocked)) as blocked, \
             concurrent.futures.ThreadPoolExecutor(1) as viewer, blocked.side_effect as slow:
            # The view reads one snapshot of the database and takes no lock.
            running = viewer.submit(player.next_tracks, view=True, explore=True)
            self.assertTrue(slow.reached.wait(PATIENCE))
            player.on_event(dict(first, kind='start'))
            # A selection that begins after the start reads it from the database...
            self.assertEqual(ids(player.next_tracks(24)), [second['videoId']])
            slow.resume.set()
            view = running.result(PATIENCE)
        # ...and the view, whose snapshot is older than the start, still does not offer the track.
        self.assertEqual(ids(view), [second['videoId']])

    def test_started_track_is_left_to_the_database_once_a_selection_has_read_it(self):
        started = player.next_tracks(view=True, explore=True)['exploration'][0]
        player.on_event(dict(started, kind='start'))
        self.assertNotIn(started['videoId'], ids(player.next_tracks(view=True, explore=True)))
        # `served` keeps a track away for three days. Nothing remembered outside the database may outlast that rule.
        self.con.execute("update served set at=datetime('now','-4 day')")
        self.con.commit()
        self.assertIn(started['videoId'], ids(player.next_tracks(view=True, explore=True)))


if __name__ == '__main__':
    unittest.main()
