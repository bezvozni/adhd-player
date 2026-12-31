"""The volume routes of server.py with the volume owner running (#285): the page's state poll and report, the keys'
volume commands, and an older page's /api/volume, /api/volume-wait and /api/volume-event.

The real Handler runs on a free port and a real owner thread (volume/owner.py) runs on the fakes of
tests/volume/owner_fakes.py. No request thread may touch the Windows volume: only the owner's thread does.
"""
import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import server
import volume_events
from tests.volume.owner_fakes import FakeBus, FakeEndpoint, Recorder, db_of
from volume import owner as volume_owner

STATE_FIELDS = {'volume', 'token', 'lead', 'leadPid', 'lastLeadPid', 'gainDb', 'levelDb', 'levels', 'raiseTimes',
                'lastDrainAt', 'windowsDb', 'windowsPct', 'muted', 'deviceId', 'sounding', 'audible', 'routed',
                'gesture', 'pending', 'system', 'now'}


def page_report(**changes):
    body = {'pid': 'p1', 'gen': 'g1', 'protocol': 2, 'sounding': True, 'appliedGainDb': 0.0,
            'moment': {'videoId': 'track-a', 'queue_id': 3, 'pos': 10.0, 'at': 0, 'playing': True},
            'store': {'levels': {'spk': -2.0}}}
    body.update(changes)
    return body


class OwnerLegacy:
    """The old setters, which only the owner's thread may call."""

    def __init__(self, test):
        self.test, self.calls = test, []

    def _owner_thread_only(self):
        if threading.current_thread().name != 'volume-owner':
            raise AssertionError('a Windows setter ran on ' + threading.current_thread().name)

    def set_system_volume_db(self, db):
        self._owner_thread_only()
        self.calls.append(('db', db, threading.current_thread().name))
        self.test.ep.move(db=db)

    def set_system_volume(self, level):
        self._owner_thread_only()
        self.calls.append(('level', level, threading.current_thread().name))
        self.test.ep.move(pct=float(level))


class VolumeRoutes(unittest.TestCase):
    def setUp(self):
        self.httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bus, self.recorder, self.legacy = FakeBus('p1'), Recorder(), OwnerLegacy(self)
        self.ep = None

        def build(events):
            self.ep = FakeEndpoint(events)
            return self.ep
        self.owner = volume_owner.start(Path(folder.name), endpoint_factory=build, bus=self.bus,
                                        record=self.recorder, legacy=self.legacy)
        self.addCleanup(self.owner.stop)
        self.until(lambda: self.owner.snapshot()['windowsPct'] is not None)

    def until(self, check, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return True
            time.sleep(0.01)
        self.fail('the owner did not get there in time')

    def ask(self, method, path, body=None, raw=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        try:
            data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
            conn.request(method, path, body=data, headers={'Content-Type': 'application/json'} if data else {})
            response = conn.getresponse()
            return response.status, json.loads(response.read() or b'null')
        finally:
            conn.close()

    def lead(self):
        self.assertEqual(self.ask('POST', '/api/volume/page', page_report()), (200, {'ok': True}))
        self.until(lambda: self.owner.snapshot()['lead'])

    def test_an_empty_token_answers_at_once(self):
        started = time.monotonic()
        status, state = self.ask('GET', '/api/volume/state?token=')
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(status, 200)
        self.assertEqual(set(state), STATE_FIELDS)
        self.assertEqual((state['volume'], state['lead'], state['windowsPct'], state['system']),
                         ('owner', False, 50.0, True))
        self.assertEqual(self.ask('GET', '/api/volume/state')[1]['token'], state['token'], 'no token at all')

    def test_the_current_token_waits_for_the_next_publish(self):
        token = self.ask('GET', '/api/volume/state?token=')[1]['token']
        got = {}

        def wait():
            started = time.monotonic()
            got['answer'] = self.ask('GET', '/api/volume/state?token=' + token)
            got['after'] = time.monotonic() - started
        waiter = threading.Thread(target=wait)
        waiter.start()
        time.sleep(0.3)
        self.assertTrue(waiter.is_alive(), 'the current token answered at once')
        self.ep.move(pct=60.0)
        self.ep.push_volume()
        waiter.join(5)
        status, state = got['answer']
        self.assertEqual(status, 200)
        self.assertNotEqual(state['token'], token)
        self.assertEqual(state['windowsPct'], 60.0)
        self.assertLess(got['after'], 1.3)

    def test_state_and_page_routes_answer_404_without_an_owner(self):
        self.owner.stop()
        self.assertEqual(self.ask('GET', '/api/volume/state?token='), (404, {'error': 'no volume owner'}))
        self.assertEqual(self.ask('POST', '/api/volume/page', page_report()), (404, {'error': 'no volume owner'}))

    def test_a_page_report_is_answered_at_once_and_bad_ones_get_400(self):
        started = time.monotonic()
        self.assertEqual(self.ask('POST', '/api/volume/page', page_report()), (200, {'ok': True}))
        self.assertLess(time.monotonic() - started, 0.5)
        bad = [{'pid': 'a b'}, {'pid': None}, {'gen': ''}, {'protocol': True}, {'protocol': '2'}, {'sounding': 'yes'},
               {'leaving': 1}, {'appliedGainDb': True}, {'appliedGainDb': 'x'}, {'moment': 'now'},
               {'moment': {'videoId': 3}}, {'moment': {'videoId': 'a', 'pos': -2}}]
        for change in bad:
            with self.subTest(change=change):
                status, answer = self.ask('POST', '/api/volume/page', page_report(**change))
                self.assertEqual(status, 400)
                self.assertIn('error', answer)
        status, answer = self.ask('POST', '/api/volume/page', raw=b'{"pid": "p1", "gen": "g1", "protocol": 2, '
                                  b'"sounding": true, "appliedGainDb": NaN}')
        self.assertEqual(status, 400)
        self.assertEqual(self.ask('POST', '/api/volume/page', page_report(store={'levels': 'junk', 'gainDb': 'x'})),
                         (200, {'ok': True}), 'a store is cleaned, never refused')

    def test_volume_commands_carry_volume_owner_and_said(self):
        self.assertEqual(self.ask('POST', '/api/cmd', {'cmd': 'volup'}),
                         (200, {'ok': True, 'volume': 'owner', 'said': 'forward'}))
        self.assertEqual(self.bus.sent, ['volup'])
        self.assertEqual(self.ask('POST', '/api/cmd', {'cmd': 'voldown', 'hold': 11, 'n': 0}),
                         (200, {'ok': True, 'volume': 'owner', 'said': 'lowering'}))
        self.assertEqual(self.ask('POST', '/api/cmd', {'cmd': 'volcancel', 'hold': 11}),     # with its steps (#340)
                         (200, {'ok': True, 'volume': 'owner', 'steps': 1}))
        self.assertEqual(self.ask('POST', '/api/cmd', {'cmd': 'voldown', 'hold': 11, 'n': 1}),
                         (200, {'ok': True, 'volume': 'owner', 'said': 'ended'}))
        for body in ({'cmd': 'voldown'}, {'cmd': 'voldown', 'hold': True}, {'cmd': 'volcancel', 'hold': -4},
                     {'cmd': 'voldown', 'hold': 1, 'n': 'x'}):
            with self.subTest(body=body):
                status, answer = self.ask('POST', '/api/cmd', body)
                self.assertEqual(status, 400)
                self.assertEqual(answer['volume'], 'owner')
        self.lead()
        self.assertEqual(self.ask('POST', '/api/cmd', {'cmd': 'volup'}),
                         (200, {'ok': True, 'volume': 'owner', 'said': 'raised'}))
        self.bus.active = None
        self.until(lambda: not self.owner.snapshot()['lead'])
        self.assertEqual(self.ask('POST', '/api/cmd', {'cmd': 'volup'}),
                         (409, {'error': 'no player page open', 'volume': 'owner'}))
        # Any other command still goes to the page as before.
        with patch.object(server.page_bus, 'send', return_value=True) as send:
            self.assertEqual(self.ask('POST', '/api/cmd', {'cmd': 'next'}), (200, {'ok': True}))
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0], 'next')   # with the worker's receipt time (issue #445)

    def test_a_busy_owner_answers_503_with_volume_owner(self):
        release = threading.Event()
        real_read = self.ep.read
        self.ep.read = lambda: (release.wait(5), real_read())[1]
        self.owner.cmd_wait_s = 0.3
        self.owner.events.put(('read', volume_owner._Box(0)))      # the owner thread now hangs in a read
        started = time.monotonic()
        status, answer = self.ask('POST', '/api/cmd', {'cmd': 'volup'})
        self.assertEqual((status, answer), (503, {'error': 'volume owner busy', 'volume': 'owner'}))
        self.assertLess(time.monotonic() - started, 2)
        release.set()
        self.until(lambda: '"stale_cmd"' in self.owner.log_path.read_text(encoding='utf-8'))
        self.assertEqual(self.bus.sent, [], 'a command answered 503 was carried out later')

    def test_get_volume_reads_on_the_owner_thread(self):
        self.ep.move(pct=63.0)                          # another program set Windows; no event has come yet
        self.assertEqual(self.ask('GET', '/api/volume'), (200, {'volume': 63, 'db': db_of(63.0)}))

    def test_volume_wait_wakes_on_a_change(self):
        db = self.ask('GET', '/api/volume')[1]['db']
        got = {}

        def wait():
            started = time.monotonic()
            got['answer'] = self.ask('GET', f'/api/volume-wait?db={db}')
            got['after'] = time.monotonic() - started
        waiter = threading.Thread(target=wait)
        waiter.start()
        time.sleep(0.3)
        self.assertTrue(waiter.is_alive())
        self.ep.move(pct=45.0)
        self.ep.push_volume()
        waiter.join(5)
        self.assertEqual(got['answer'], (200, {'volume': 45, 'db': db_of(45.0)}))
        self.assertLess(got['after'], 1.3)
        started = time.monotonic()
        self.assertEqual(self.ask('GET', '/api/volume-wait?db=nan')[1]['volume'], 45)
        self.assertLess(time.monotonic() - started, 0.5, 'a seen dB that is not a number answers at once')

    def test_an_older_pages_volume_wait_ends_the_wait_for_a_swaps_hello(self):
        # A page swaps in place to code from before the owner, which never says hello: its wait on the Windows volume
        # tells the owner, which follows at once rather than lead the older page's music for a second.
        self.lead()
        self.assertEqual(self.ask('POST', '/api/volume/page', page_report(leaving=True))[0], 200)
        self.until(lambda: '"to": "wait"' in self.owner.log_path.read_text(encoding='utf-8'))
        started = time.monotonic()
        self.assertEqual(self.ask('GET', '/api/volume-wait?db=')[0], 200)
        self.until(lambda: not self.owner.snapshot()['lead'])
        self.assertLess(time.monotonic() - started, volume_owner.SWAP_PARK_MS / 2000)
        self.assertIn('"why": "older page (wait)"', self.owner.log_path.read_text(encoding='utf-8'))

    def test_no_request_thread_touches_the_system_volume(self):
        def refuse(*args, **kwargs):
            raise AssertionError('a request thread touched the Windows volume')
        names = ('system_volume', 'system_volume_db', 'set_system_volume', 'set_system_volume_db', 'wait_volume_event')
        patches = [patch.object(volume_events.desktop, name, side_effect=refuse) for name in names]
        for one in patches:
            one.start()
            self.addCleanup(one.stop)
        with patch.object(volume_events, 'record_volume_change'):
            self.assertEqual(self.ask('GET', '/api/volume')[0], 200)
            self.assertEqual(self.ask('GET', '/api/volume-wait?db=')[0], 200)
            self.assertEqual(self.ask('POST', '/api/volume', {'db': -20.0, 'silent': True})[0], 200)
            self.assertEqual(self.ask('POST', '/api/volume', {'level': 30, 'videoId': 'a'})[0], 200)
            self.assertEqual(self.ask('POST', '/api/volume-event', {'level': 30, 'videoId': 'a', 'direction': 'up'})[0],
                             200)
            self.assertEqual(self.ask('GET', '/api/volume/state?token=')[0], 200)
            self.assertEqual(self.ask('POST', '/api/volume/page', page_report())[0], 200)
            self.assertEqual(self.ask('POST', '/api/cmd', {'cmd': 'voldown', 'hold': 1})[0], 200)
            self.assertEqual(self.ask('POST', '/api/cmd', {'cmd': 'volup'})[0], 200)
        self.assertEqual([call[2] for call in self.legacy.calls], ['volume-owner', 'volume-owner'])

    def test_post_volume_while_leading_sets_nothing(self):
        self.lead()
        before = self.ep.now()
        with patch.object(volume_events, 'record_volume_change') as record:
            status, answer = self.ask('POST', '/api/volume', {'level': 90, 'videoId': 'track-a'})
        self.assertEqual(status, 200)
        self.assertEqual(self.legacy.calls, [])
        self.assertEqual(self.ep.now(), before)
        self.assertEqual(answer, {'volume': round(before[1]), 'db': before[0]})
        record.assert_not_called()

    def test_post_volume_while_following_sets_on_the_owner_thread(self):
        status, answer = self.ask('POST', '/api/volume', {'db': -12.5, 'silent': True})
        self.assertEqual((status, answer), (200, {'volume': round(self.ep.pct), 'db': -12.5}))
        self.assertEqual(self.legacy.calls, [('db', -12.5, 'volume-owner')])
        with patch.object(volume_events, 'record_volume_change') as record:
            status, answer = self.ask('POST', '/api/volume', {'level': 40, 'videoId': 'track-a'})
            self.ask('POST', '/api/volume', {'level': 41, 'videoId': 'track-a', 'silent': True})
        self.assertEqual(answer['volume'], 40)
        record.assert_called_once_with('track-a', 40)
        self.assertEqual(self.owner.snapshot()['windowsPct'], 41.0)
        for body in ({'db': True}, {'db': 'x'}, {'level': '50'}, {'level': False}):
            with self.subTest(body=body):
                self.assertEqual(self.ask('POST', '/api/volume', body)[0], 400)
        self.assertEqual(self.ask('POST', '/api/volume', raw=b'{"db": Infinity}')[0], 400)
        self.assertEqual(len(self.legacy.calls), 3)

    def test_volume_event_is_dropped_while_leading_and_recorded_while_following(self):
        recorded = threading.Event()
        with patch.object(volume_events, 'record_volume_change', side_effect=lambda *a: recorded.set()) as record:
            event = {'level': 33, 'videoId': 'track-a', 'direction': 'up', 'pos': 4.5, 'queue_id': 9}
            self.assertEqual(self.ask('POST', '/api/volume-event', event), (200, {'ok': True}))
            self.assertTrue(recorded.wait(2))
            record.assert_called_once_with('track-a', 33.0, 'up', 4.5, 9)
            self.assertEqual(self.ask('POST', '/api/volume-event', dict(event, level=None)), (200, {'ok': True}))
            for change in ({'level': True}, {'pos': 'x'}, {'queue_id': True}, {'videoId': 5}, {'direction': 1}):
                with self.subTest(change=change):
                    self.assertEqual(self.ask('POST', '/api/volume-event', dict(event, **change))[0], 400)
            self.lead()
            self.assertEqual(self.ask('POST', '/api/volume-event', event), (200, {'ok': True, 'recorded': False}))
            time.sleep(0.1)
            self.assertEqual(record.call_count, 1)

    def test_old_routes_without_an_owner_behave_as_before(self):
        self.owner.stop()
        with patch.object(volume_events, 'current', return_value={'volume': 20, 'db': -30.0}) as current, \
                patch.object(volume_events, 'wait_volume_change', return_value={'volume': 21, 'db': -29.0}) as wait, \
                patch.object(volume_events, 'set_volume', return_value={'volume': 22, 'db': -28.0}) as set_volume, \
                patch.object(volume_events, 'record_volume_change') as record, \
                patch.object(server.page_bus, 'send', return_value=False):
            self.assertEqual(self.ask('GET', '/api/volume')[1], {'volume': 20, 'db': -30.0})
            self.assertEqual(self.ask('GET', '/api/volume-wait?db=-30')[1], {'volume': 21, 'db': -29.0})
            self.assertEqual(self.ask('POST', '/api/volume', {'db': -28.0})[1], {'volume': 22, 'db': -28.0})
            self.assertEqual(self.ask('POST', '/api/volume', {'db': True})[0], 400)
            self.assertEqual(self.ask('POST', '/api/cmd', {'cmd': 'volup'}),
                             (409, {'error': 'no player page open'}))
            self.ask('POST', '/api/volume-event', {'level': 30, 'videoId': 'a'})
            for _ in range(100):
                if record.called:
                    break
                time.sleep(0.01)
        current.assert_called_once_with()
        wait.assert_called_once_with(-30.0)
        set_volume.assert_called_once_with({'db': -28.0})
        record.assert_called_once_with('a', 30.0, None, None, None)


if __name__ == '__main__':
    unittest.main()
