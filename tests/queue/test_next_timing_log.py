"""A slow or failed /api/next says in worker.log what it waited for (issue #288): the selection lock, music._lock,
the queue policy write, the selection itself, how many tracks it offered and the Drive sign-in state.

The real Handler serves the real next_tracks on a free port, over a synthetic database of three ready recordings.
"""
import http.client
import json
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import music
import player
import server
from tests.paths import CACHE

HOLD = .3        # seconds another selection keeps the selection lock, or the policy write waits, once asked
PATIENCE = 120   # for steps the tests do not time: a loaded machine can take seconds to open a file
NEXT = '/api/next?view=1&explore=1'   # what the page asks first, before it plays anything
STEPS = re.compile(r'server: (slow|failed) GET /api/next (\d+) ms(, \w+)?: (.*)$')


class Watched:
    """The selection lock, held by another selection that lets it go HOLD seconds after next_tracks asks for it."""

    def __init__(self):
        self.lock, self.asked, self.taken = threading.Lock(), threading.Event(), threading.Event()

    def hold(self):
        with self.lock:
            self.taken.set()
            self.asked.wait(PATIENCE)
            time.sleep(HOLD)

    def locked(self):
        return self.lock.locked()

    def acquire(self):
        self.asked.set()
        self.lock.acquire()

    def release(self):
        self.lock.release()

    __enter__ = acquire

    def __exit__(self, *failure):
        self.release()


class Quiet(server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass   # the worker prints the traceback to worker.err; the test reads worker.log


class NextTimingLogTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='next-timing-', dir=CACHE)))
        for name, value in (('HERE', str(self.root)), ('DB', str(self.root / 'music.sqlite')),
                            ('_dis_cache', dict(at=0.0, ids=set(), titles=set(), pairs=set()))):
            self.enterContext(patch.object(music, name, value))
        self.log = self.enterContext(patch.object(music, 'log'))
        self.enterContext(patch.object(server, '_slow', {}))
        self.enterContext(patch.object(server.player, 'first_pick_answered'))
        con = music.db()
        self.addCleanup(con.close)
        player._tables(con)
        player.local_audio.table(con)
        for number in range(3):
            path = self.root / 'cache' / 'audio' / str(number) / 'audio.m4a'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'x' * 2048)
            con.execute("insert into local_audio(videoId,state,path,title,artists,updated) values(?,'ready',?,?,?,?)",
                        ('sc:' + str(number), str(path), 'Fixture ' + str(number), 'Fixture', number))
        con.commit()
        httpd = Quiet(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_address[1]

    def ask(self):
        """The answer's tracks, or None when the worker dropped the connection."""
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=PATIENCE)
        try:
            conn.request('GET', NEXT)
            answer = json.loads(conn.getresponse().read())
            return answer['tracks'] + answer['exploration']
        except (http.client.RemoteDisconnected, ConnectionResetError):
            return None
        finally:
            conn.close()

    def lines(self):
        return [call.args[0] for call in self.log.call_args_list]

    def steps(self, line):
        """The line's steps: {'selection lock': ms, ..., 'options': count, 'Drive': state}."""
        found = STEPS.match(line)
        self.assertIsNotNone(found, line)
        parts = {}
        for part in found.group(4).split(', '):
            if re.fullmatch(r'\d+ options?', part):
                parts['options'] = int(part.split()[0])
            elif part.startswith('Drive '):
                parts['Drive'] = part.split()[1]
            else:
                name, ms = re.fullmatch(r'([a-z ]+) (\d+) ms', part).groups()
                parts[name] = int(ms)
        return parts

    def test_a_slow_answer_says_how_long_it_waited_for_the_selection_lock_and_what_it_offered(self):
        held = Watched()
        holder = threading.Thread(target=held.hold)
        holder.start()
        self.addCleanup(holder.join)
        self.addCleanup(held.asked.set)
        self.assertTrue(held.taken.wait(PATIENCE))
        with patch.object(player, '_selection_lock', held), patch.object(server, 'SLOW_S', HOLD * .8):
            offered = self.ask()
        self.assertEqual(len(self.lines()), 1, self.lines())
        steps = self.steps(self.lines()[0])
        self.assertGreaterEqual(steps['selection lock'], HOLD * 1000)
        self.assertEqual(steps['options'], len(offered))
        self.assertGreater(len(offered), 0)
        self.assertEqual(steps['Drive'], 'ok')
        for step in ('view', 'music lock', 'policy', 'selection'):
            self.assertIn(step, steps)
        self.assertNotIn('Fixture', self.lines()[0])   # no titles, no track ids
        self.assertNotIn('sc:', self.lines()[0])

    def test_a_quick_answer_writes_nothing(self):
        self.assertTrue(self.ask())
        self.assertEqual(self.lines(), [])

    def test_a_failed_answer_writes_one_line_with_the_time_the_policy_write_waited(self):
        def locked_out(*args):   # the policy write waits for another writer, then SQLite gives up
            time.sleep(HOLD)
            raise sqlite3.OperationalError('database is locked')

        with patch.object(player.play_queue, 'policy', locked_out):
            self.assertIsNone(self.ask())
        self.assertEqual(len(self.lines()), 1, self.lines())
        line = self.lines()[0]
        self.assertTrue(line.startswith('server: failed GET /api/next '), line)
        self.assertIn(', OperationalError:', line)
        self.assertNotIn('database is locked', line)   # the message can carry anything; it stays in worker.err
        steps = self.steps(line)
        self.assertGreaterEqual(steps['policy'], HOLD * 1000)
        self.assertNotIn('options', steps)

    def test_a_wait_for_music_lock_inside_local_audio_counts_as_music_lock_not_as_selection(self):
        # Review of #288: local_audio takes music._lock itself (availability, ready_tracks, prefetch, library_tracks).
        # Here another thread takes it just as availability, having listed the disk cache, asks for it.
        taken = threading.Event()

        def hold():
            with music._lock:
                taken.set()
                time.sleep(HOLD)

        holders = []
        listing = player.local_audio.drive_audio.local_copies

        def local_copies():   # availability lists the disk cache, then takes music._lock
            copies = listing()
            if not holders:
                holders.append(threading.Thread(target=hold))
                holders[0].start()
                self.assertTrue(taken.wait(PATIENCE))
            return copies

        with patch.object(player.local_audio.drive_audio, 'local_copies', local_copies), \
                patch.object(server, 'SLOW_S', HOLD * .8):
            offered = self.ask()
        for holder in holders:
            holder.join(PATIENCE)
        self.assertEqual(len(holders), 1)
        self.assertGreater(len(offered), 0)
        self.assertEqual(len(self.lines()), 1, self.lines())
        steps = self.steps(self.lines()[0])
        self.assertEqual(steps['options'], len(offered))
        # The hold starts a moment before availability asks for the lock, so the count gets most of it, not all;
        # half is far above what the request spends there unhindered.
        self.assertGreaterEqual(steps['music lock'], HOLD * 1000 / 2)
        self.assertLess(steps['selection lock'], HOLD * 1000 / 2)

    def test_a_first_ask_answered_from_the_options_offered_last_names_its_step(self):
        # #396: the read is its own step, also when nothing was left and the selection ran after it.
        player._timing.steps = dict(total=.2, view=.01, remembered=.02, options=3, drive='ok')
        self.addCleanup(vars(player._timing).clear)
        self.assertEqual(player.next_timing(), 'view 10 ms, remembered 20 ms, 3 options, Drive ok')
        player._timing.steps = {'total': 1.0, 'view': .01, 'remembered': .09, 'music lock': .1, 'policy': 0.0,
                                'options': 2, 'drive': 'ok'}
        self.assertEqual(player.next_timing(),
                         'view 10 ms, remembered 90 ms, music lock 100 ms, policy 0 ms, selection 800 ms, 2 options, Drive ok')

    def test_one_option_is_written_in_the_singular(self):
        player._timing.steps = dict(total=.2, view=.01, options=1, drive='ok')
        self.addCleanup(vars(player._timing).clear)
        self.assertEqual(player.next_timing(), 'view 10 ms, 1 option, Drive ok')


if __name__ == '__main__':
    unittest.main()
