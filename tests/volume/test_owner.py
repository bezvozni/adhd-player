"""The volume owner (volume/owner.py, #285): it alone reads and sets the Windows volume and carries out the flow.

Each test pins one duty of the flow's contract (volume/flow.py) or of the #285 checklist, and fails without it. The
owner runs on fakes (tests/volume/owner_fakes.py) with no thread: the test pumps its queue on a fake clock. The tests
near the end start the real thread.
"""

import json
import math
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.volume.owner_fakes import (MOMENT, T0, FakeBus, FakeEndpoint, FakeLegacy, FlowSpy, Recorder, Rig, db_of,
                                      pct_of, report)
from volume import flow as F
from volume import owner as O


class StubFlow:
    """A flow that returns scripted action lists, for the order the owner performs them in."""

    def __init__(self, order, scripts):
        self.order, self.scripts = order, scripts
        self.lead, self.sounding, self.routed, self.windows_pct = True, False, True, 50.0
        self.tap_said = 'raised'          # what the owner answers a tap with once key_up's actions are done

    def state(self):
        return {'lead': True, 'gainDb': 0.0, 'levelDb': -2.0, 'levels': {}, 'raiseTimes': [], 'lastDrainAt': T0,
                'windowsDb': -10.0, 'windowsPct': 50.0, 'muted': False, 'deviceId': 'spk', 'sounding': False,
                'audible': False, 'routed': True, 'gesture': False, 'pending': None}

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.order.append(name)
            result = self.scripts.get(name, [])
            return (result, 'raised') if name == 'key_up' else result
        return call


class ActionOrder(unittest.TestCase):
    def test_actions_are_performed_in_order_and_after_the_set_comes_set_result(self):
        rig = Rig(self)
        order = []
        tap = F.SetWindows(-8.0, -10.331, 'tap')
        second = F.SetWindows(-7.0, -8.0, 'tap')
        rig.owner.flow = StubFlow(order, {'key_up': [F.Publish(), tap, F.Like('key', dict(MOMENT), 2.0, -8.0, 0.0, -8.0),
                                                     F.Log('like', {}), second]})
        rig.owner._publish = lambda: order.append('publish')
        rig.owner._like = lambda action, prior: order.append('like')
        real_set = rig.ep.compare_and_set
        rig.ep.compare_and_set = lambda basis, target: (order.append('endpoint set'), real_set(basis, target))[1]
        logged = rig.owner._log
        rig.owner._log = lambda kind, **f: (order.append('log:' + f['event']) if kind == 'flow' else None,
                                            logged(kind, **f))
        rig.command({'cmd': 'volup'}, pump=False)
        rig.send_report()                               # in the same batch, after the command
        rig.pump()
        first = order.index('key_up')
        self.assertEqual(order[first:first + 6], ['key_up', 'publish', 'endpoint set', 'set_result', 'like', 'log:like'])
        self.assertLess(order.index('set_result'), order.index('adopt'), 'set_result came after another input')
        self.assertEqual(order.count('endpoint set'), 1, 'a second set in one list was performed')
        errors = [row for row in rig.log('error') if row.get('where') == 'perform']
        self.assertEqual(len(errors), 1)
        self.assertIn('second Windows set', errors[0]['repr'])


class UnknownSets(unittest.TestCase):
    def tap_comes_back_unknown(self, rig):
        rig.lead()
        rig.mark()
        rig.ep.sets = [('unknown', 'reading the volume back after a set failed')]
        rig.command({'cmd': 'volup'}, pump=False)
        rig.send_report(applied=0.0)                    # waits in the queue behind the command
        rig.pump()
        return rig.since()

    def test_an_unknown_set_reads_windows_at_once_and_passes_the_reading_as_its_read_back(self):
        rig = Rig(self)
        after = db_of(50.0) + 1.0
        rig.ep.reacquires = [(after, pct_of(after), False)]
        calls = self.tap_comes_back_unknown(rig)
        names = rig.names(calls)
        at = names.index('set_result')
        self.assertEqual(calls[at][1][1:4], ('unknown', None, None))
        self.assertEqual(names[at + 1], 'reading', 'the read-back did not come next')
        self.assertEqual(calls[at + 1][1][:3], (after, pct_of(after), False))
        self.assertEqual(names[at + 2], 'page', 'the queued report came before the read-back')
        self.assertIn('reacquire', rig.ep.names())
        self.assertIsNone(rig.flow.readback)

    def test_an_unknown_set_after_which_the_device_changed_goes_to_device_not_reading(self):
        rig = Rig(self, inc=0.5)
        rig.ep.default = 'hdmi'                         # the switch's device event was lost
        calls = self.tap_comes_back_unknown(rig)
        names = rig.names(calls)
        at = names.index('set_result')
        self.assertEqual(names[at + 1], 'device')
        self.assertEqual(calls[at + 1][1], ('hdmi', rig.ep.db, rig.ep.pct, False, 0.5, rig.clock()))
        self.assertNotIn('reading', names[at:at + 2])

    def test_an_unknown_set_with_no_device_left_sends_device_none(self):
        rig = Rig(self)
        rig.ep.default = None
        calls = self.tap_comes_back_unknown(rig)
        at = rig.names(calls).index('set_result')
        self.assertEqual(calls[at + 1][:2], ('device', (None, None, None, False, 0.0, rig.clock())))

    def test_a_failed_reread_sends_reading_none(self):
        rig = Rig(self)
        rig.ep.reacquires = [None]
        calls = self.tap_comes_back_unknown(rig)
        at = rig.names(calls).index('set_result')
        self.assertEqual(calls[at + 1][:2], ('reading', (None, None, False, rig.clock())))


class DeviceRule(unittest.TestCase):
    def test_every_reacquire_compares_the_device_id(self):
        rig = Rig(self)
        # 1. A failed sanity read: the back-off reacquire finds another device.
        rig.mark()
        rig.ep.reads = [None]
        rig.ep.default = 'usb'
        rig.run_for(5_000 + 500)
        devices = [c for c in rig.since() if c[0] == 'device']
        self.assertEqual([c[1][0] for c in devices], ['usb'], 'a reacquire after a failed read missed the switch')
        # 2. A device event, and the device did change.
        rig.mark()
        rig.ep.push_device('hdmi')
        rig.run_for(400)
        self.assertEqual([c[1][0] for c in rig.since() if c[0] == 'device'], ['hdmi'])
        # 3. A device event for the same device: the reading goes to reading(), not device().
        rig.mark()
        rig.ep.push_device('hdmi')
        rig.run_for(400)
        self.assertNotIn('device', rig.names())
        self.assertIn('reading', rig.names())
        # Every reacquire was followed by a look at the device id.
        names = rig.ep.names()
        for i, name in enumerate(names):
            if name == 'reacquire':
                self.assertEqual(names[i + 1], 'device_id')

    def test_with_no_device_the_owner_looks_for_one(self):
        rig = Rig(self, device=None)
        self.assertEqual(rig.calls[0][:2], ('device', (None, None, None, False, 0.0, rig.clock())))
        rig.ep.default = 'spk'                          # plugged in; the event that says so was lost
        rig.run_for(5_000)
        self.assertEqual([c[1][0] for c in rig.calls if c[0] == 'device'], [None, 'spk'])
        self.assertEqual(rig.owner.snapshot()['deviceId'], 'spk')

    def test_a_device_event_reacquires_after_300_ms_of_quiet(self):
        rig = Rig(self)
        rig.mark()
        start = rig.clock()
        for offset in (0, 200, 400):
            rig.clock.now = start + offset
            rig.ep.push_device('spk')
            rig.pump()
        rig.clock.now = start + 699
        rig.pump()
        self.assertNotIn('reacquire', [c[0] for c in rig.ep_since()])
        rig.clock.now = start + 700
        rig.pump()
        self.assertEqual([c[0] for c in rig.ep_since()].count('reacquire'), 1)

    def test_a_failed_set_schedules_a_reacquire_with_back_off(self):
        rig = Rig(self, active=None)

        def refused(endpoint, basis, target):
            endpoint.needs_reacquire = True
            return 'failed', 'SetMasterVolumeLevelScalar failed: scripted'
        rig.ep.sets = [refused]
        rig.ep.reacquires = [None, None, rig.ep.now()]
        times = []
        real = rig.ep.reacquire
        rig.ep.reacquire = lambda: (times.append(rig.clock()), real())[1]
        failed_at = rig.clock()
        rig.command({'cmd': 'voldown', 'hold': 1})
        rig.run_for(5_000)
        self.assertEqual([t - failed_at for t in times], [500, 1500, 3500])
        # A success resets the back-off: the next failure retries after 500 ms again.
        times.clear()
        rig.ep.reads = [None]
        failed_at = rig.owner._sanity_at
        rig.run_for(failed_at - rig.clock() + 1_000)
        self.assertEqual(times[0] - failed_at, 500)

    def test_a_sanity_read_every_5_s(self):
        rig = Rig(self, active=None)                    # following: no page
        rig.mark()
        rig.run_for(15_000, step=250)
        self.assertEqual([c[0] for c in rig.ep_since()].count('read'), 3)
        rig.bus.active = 'p1'
        rig.lead()
        rig.mark()
        rig.run_for(15_000, step=250)
        reads = [c[0] for c in rig.ep_since()].count('read')
        self.assertGreaterEqual(reads, 3)


class Events(unittest.TestCase):
    def test_a_volume_event_is_answered_by_a_read_never_by_its_scalar(self):
        rig = Rig(self)
        rig.lead()
        rig.mark()
        rig.ep.move(pct=30.0)
        for _ in range(3):
            rig.ep.push_volume(scalar=0.9)                # the events say 90%; Windows says 30%
        rig.pump()
        self.assertEqual([c[0] for c in rig.ep_since()].count('read'), 1, 'three events in one batch, one read')
        readings = [c for c in rig.since() if c[0] == 'reading']
        self.assertEqual(readings[0][1][:2], (db_of(30.0), 30.0))
        self.assertEqual(rig.flow.windows_pct, 30.0)

    def test_own_volume_events_are_read_too_and_change_nothing(self):
        rig = Rig(self)
        rig.lead()
        self.assertEqual(rig.answer({'cmd': 'volup'})[1]['said'], 'raised')
        self.assertEqual(rig.ep.names().count('compare_and_set'), 1)
        before = rig.flow.state()
        rig.mark()
        rig.ep.push_volume(own=True)
        rig.pump()
        self.assertEqual([c[0] for c in rig.ep_since()], ['read'])
        self.assertEqual(rig.flow.state(), before)
        self.assertIsNone(rig.flow.gesture)

    def test_changed_passes_the_results_mute(self):
        rig = Rig(self)
        rig.lead()
        moved = db_of(55.0)
        rig.ep.sets = [('changed', moved, 55.0, True)]
        rig.mark()
        rig.answer({'cmd': 'volup'})
        results = [c for c in rig.since() if c[0] == 'set_result']
        self.assertEqual(results[0][1][1:4], ('changed', moved, 55.0))
        self.assertEqual(results[0][2], {'muted': True})


class Routed(unittest.TestCase):
    def test_routed_follows_each_answer_and_reaches_the_flow_at_once(self):
        rig = Rig(self)
        rig.lead(applied=-6.0, level=-16.0)             # the first check, before the first tick, says True
        self.assertEqual(rig.ep.names().count('browser'), 1)
        self.assertTrue(rig.flow.routed)
        rig.ep.browser = [False, None, True]
        rig.mark()
        rig.run_for(5_000)
        # One False is enough, and the flow hears it at once: the lead page's last report again, with routed False.
        feeds = [c for c in rig.since() if c[0] == 'page']
        self.assertEqual(len(feeds), 1)
        self.assertFalse(feeds[0][1][3])
        self.assertFalse(rig.flow.routed)
        self.assertEqual(rig.log('routed')[-1]['routed'], False)
        # While it plays elsewhere the owner asks again after 1 s; an unreadable answer keeps what was known.
        rig.run_for(1_000)
        self.assertFalse(rig.flow.routed)
        rig.run_for(1_000)
        self.assertTrue(rig.flow.routed)
        self.assertEqual(rig.ep.names().count('browser'), 4)
        # No check while the music is silent.
        rig.send_report(applied=rig.flow.gain_db, sounding=False)
        rig.pump()
        rig.mark()
        rig.run_for(15_000)
        self.assertNotIn('browser', [c[0] for c in rig.ep_since()])

    def test_music_on_another_output_never_gets_a_return_step(self):
        # The listener sent the browser to the headphones in Windows' mixer; the owner controls the speakers at 80%.
        rig = Rig(self, pct=80.0, browser=False)
        rig.lead(applied=-10.0, level=db_of(80.0) - 10.0)
        rig.run_for(15_000)
        self.assertEqual([c for c in rig.ep.calls if c[0] == 'compare_and_set'], [], 'a return step moved Windows')
        self.assertLessEqual(rig.flow.gain_db, -10.0, 'the gain the music uses rose')
        self.assertFalse(rig.flow.routed)

    def test_a_device_switch_asks_again_before_any_return_step(self):
        # The listener makes the headphones (at 80%) the default output, and the page's audio stays on the speakers
        # (pinned in Windows' mixer). The answer from before the switch was the speakers': kept for up to 5 s, return
        # steps would lower the headphones and raise the gain the speakers play.
        rig = Rig(self)
        rig.lead(applied=-6.0, level=db_of(50.0) - 6.0)
        self.assertTrue(rig.flow.routed)
        rig.run_for(1_000)
        rig.mark()
        rig.ep.browser_default = False
        rig.ep.move(pct=80.0)
        rig.ep.push_device('hp')
        rig.run_for(8_000, step=10)
        self.assertEqual(rig.flow.device_id, 'hp')
        self.assertFalse(rig.flow.routed)
        self.assertEqual([c for c in rig.ep_since() if c[0] == 'compare_and_set'], [],
                         'a return step lowered the headphones while the music plays on the speakers')

    def test_a_tap_just_after_the_music_starts_waits_for_where_it_plays(self):
        # On the Windows runner the browser's audio session became active up to a second after the page said the music
        # plays: the first answer said elsewhere and the next one here. A tap in that second keeps its Windows part.
        cases = (
            ('the tap asks again: here', [False, True], True),
            ('the tap waits for the next answer: here', [False, False, True], True),
            ('elsewhere until the grace is over', [False] * 12, False),
        )
        for name, answers, windows_part in cases:
            with self.subTest(name):
                rig = Rig(self)
                rig.lead(applied=0.0, level=db_of(50.0) + 3.0, sounding=False)
                rig.ep.browser = list(answers)
                rig.send_report(applied=0.0, sounding=True)
                rig.pump()                              # the music starts: the first answer says elsewhere
                started = rig.clock()
                self.assertFalse(rig.flow.routed)
                rig.pump(100)
                rig.mark()
                box = rig.command({'cmd': 'volup'})
                while not box.done.is_set() and rig.clock() - started < 2 * O.ROUTED_GRACE_MS:
                    rig.pump(10)
                self.assertLessEqual(rig.clock() - started, O.ROUTED_GRACE_MS + O.TICK_MS, 'the tap waited too long')
                self.assertEqual(box.answer[0], 200)
                sets = [c for c in rig.ep_since() if c[0] == 'compare_and_set']
                self.assertEqual(bool(sets), windows_part, sets)
                if windows_part:
                    self.assertEqual(box.answer[1]['said'], 'raised')
                    self.assertGreater(rig.ep.db, db_of(50.0) + 1.0, 'the tap raised nothing at full gain')
        # Past the first second of the music a tap does not wait, but it asks again rather than take an old False.
        rig = Rig(self)
        rig.lead(applied=0.0, level=db_of(50.0) + 3.0)
        rig.ep.browser = [False, True]
        rig.run_for(5_000)                              # the 5 s answer: elsewhere
        self.assertFalse(rig.flow.routed)
        rig.mark()
        self.assertEqual(rig.answer({'cmd': 'volup'})[1]['said'], 'raised')
        self.assertTrue([c for c in rig.ep_since() if c[0] == 'compare_and_set'])

    def test_a_tap_just_after_a_device_switch_waits_for_where_it_plays(self):
        # The browser's stream moves to the new default output, and its session there may not be active at once. A tap
        # in the first second after the switch waits for the answer, as at the start of the music, instead of losing
        # its Windows part (at full gain it would raise nothing at all).
        # The answers: the first check after the switch, the tap's own, then the re-asks every BROWSER_START_MS.
        for name, answers, windows_part in (('the tap waits for the next answer: here', [False, False, True], True),
                                            ('elsewhere until the grace is over', [False] * 12, False)):
            with self.subTest(name):
                rig = Rig(self)
                rig.lead(applied=0.0, store={'levels': {'spk': db_of(50.0), 'hp': db_of(50.0) + 3.0}})
                rig.run_for(2_000)
                rig.ep.push_device('hp')
                while rig.flow.device_id != 'hp':
                    rig.pump(10)
                switched = rig.clock()
                rig.ep.browser = list(answers)
                rig.pump(50)
                rig.mark()
                box = rig.command({'cmd': 'volup'})
                while not box.done.is_set() and rig.clock() - switched < 2 * O.ROUTED_GRACE_MS:
                    rig.pump(10)
                self.assertLessEqual(rig.clock() - switched, O.ROUTED_GRACE_MS + O.TICK_MS, 'the tap waited too long')
                sets = [c for c in rig.ep_since() if c[0] == 'compare_and_set']
                self.assertEqual(bool(sets), windows_part, sets)
                if windows_part:
                    self.assertEqual(box.answer[1]['said'], 'raised')
                    self.assertGreater(rig.ep.db, db_of(50.0) + 1.0, 'the tap raised nothing at full gain')

    def test_a_tap_that_waits_for_where_the_music_plays_still_waits_through_a_re_adopt(self):
        # The music has just started, the first answer said elsewhere, and a tap waits for the next one. Another
        # protocol-2 window becomes the active one meanwhile (a re-adopt): the tap still waits for that answer.
        rig = Rig(self)
        rig.lead(applied=0.0, level=db_of(50.0) + 3.0, sounding=False)
        rig.send_report(pid='p2', gen='h1', applied=0.0, sounding=True)
        rig.ep.browser = [False, False, False, True]  # the start, the tap, then the re-adopt or the next re-ask
        rig.send_report(applied=0.0, sounding=True)
        rig.pump()                                      # the music starts: the first answer says elsewhere
        started = rig.clock()
        self.assertFalse(rig.flow.routed)
        rig.pump(50)
        rig.mark()
        box = rig.command({'cmd': 'volup'})
        self.assertFalse(box.done.is_set())
        rig.bus.active = 'p2'
        while rig.owner._lead_pid != 'p2':
            rig.pump(10)
        self.assertLess(rig.clock() - started, O.ROUTED_GRACE_MS)
        while not box.done.is_set() and rig.clock() - started < 2 * O.ROUTED_GRACE_MS:
            rig.pump(10)
        self.assertEqual(box.answer[1]['said'], 'raised')
        self.assertTrue([c for c in rig.ep_since() if c[0] == 'compare_and_set'],
                        'the re-adopt answered the tap while the music still counted as elsewhere')

    def test_a_re_feed_never_makes_a_page_that_stopped_reporting_sound_longer(self):
        # The page's last report said it sounds, then nothing (frozen, or gone without a word). Where its audio plays
        # flips 10 s later, and the owner feeds that report again with the new routed: the flow must still count the
        # music as silent SOUNDING_STALE_MS after the report itself, not after the re-feed.
        rig = Rig(self)
        rig.lead(applied=-6.0, level=-2.0)
        last = rig.clock()
        rig.ep.browser = [True, False]                  # asked at 5 s and at 10 s
        rig.mark()
        rig.run_for(F.SOUNDING_STALE_MS + O.TICK_MS, step=50)
        self.assertTrue([c for c in rig.since() if c[0] == 'page'], 'routed never flipped')
        self.assertGreaterEqual(rig.clock() - last, F.SOUNDING_STALE_MS + O.TICK_MS)
        self.assertFalse(rig.flow.sounding, 'a page that stopped reporting still counts as sounding')

    def test_routed_is_never_fed_with_a_page_that_is_no_longer_active(self):
        rig = Rig(self)
        rig.lead(applied=-6.0, level=-2.0)              # the next answer is due 5 s after this, with a tick
        led = rig.clock()
        rig.send_report(pid='p2', gen='h1', applied=-6.0, moment=dict(MOMENT, videoId='other-window'))
        rig.pump()
        rig.run_for(4_950, step=50)
        rig.pump(led + 4_990 - rig.clock())
        rig.bus.active = 'p2'                           # page_bus switched pages just before the answer flips
        rig.ep.browser = [False]
        rig.mark()
        rig.pump(10)
        rig.run_for(500)
        fed = [(c[0], c[1][1]['videoId'] if c[0] == 'page' else None) for c in rig.since() if c[0] in ('page', 'adopt')]
        self.assertEqual(fed[0][0], 'adopt', fed)
        self.assertEqual({video for name, video in fed if name == 'page'}, {'other-window'}, fed)


class Lead(unittest.TestCase):
    def test_lead_follows_the_active_pages_protocol(self):
        rig = Rig(self, active=None)
        rig.send_report()
        rig.pump()
        self.assertNotIn('adopt', rig.names(rig.calls), 'a page that is not active does not lead')
        rig.mark()
        rig.bus.active = 'p1'
        rig.pump(250)
        self.assertEqual([n for n in rig.names() if n in ('adopt', 'page', 'follow')], ['adopt', 'page'])
        self.assertTrue(rig.owner.snapshot()['lead'])
        self.assertEqual(rig.owner.snapshot()['leadPid'], 'p1')
        rig.mark()
        rig.bus.active = 'p2'                           # an older page became active: it never reports
        rig.pump(250)
        self.assertEqual([n for n in rig.names() if n in ('adopt', 'follow')], ['follow'])
        self.assertEqual(rig.owner.snapshot()['lastLeadPid'], 'p1')
        rig.mark()
        rig.send_report(pid='p2', protocol=3)           # a protocol the owner does not speak
        rig.pump(250)
        self.assertNotIn('adopt', rig.names())
        self.assertFalse(rig.flow.lead)

    def test_follow_is_called_once_per_lead_exit(self):
        rig = Rig(self)
        rig.lead()
        rig.mark()
        rig.bus.active = None
        rig.run_for(5_000, step=250)
        self.assertEqual(rig.names().count('follow'), 1)

    def test_leaving_waits_for_the_new_generation_and_it_follows_and_adopts_in_one_step(self):
        # The old generation's leaving comes first as a rule, the new one's hello at the end of its code. Until the
        # hello (SWAP_PARK_MS at most) the flow keeps leading, so a change by hand in that gap is a gesture of the music
        # that plays; then follow(), adopt() and page() come in one step, whichever request came first.
        sequences = []
        for leaving_first in (True, False):
            with self.subTest(leaving_first=leaving_first):
                rig = Rig(self)
                rig.lead(gen='g1')
                rig.mark()
                leaving = report(gen='g1', leaving=True)
                fresh = report(gen='g2', applied=rig.flow.gain_db)
                for item in ((leaving, fresh) if leaving_first else (fresh, leaving)):
                    rig.owner.page_report(item)
                    rig.pump(60)
                    if item is leaving and leaving_first:
                        self.assertTrue(rig.flow.lead, 'the leaving ended the lead before the new generation came')
                        self.assertNotIn('follow', rig.names())
                sequences.append([n for n in rig.names() if n in ('adopt', 'follow', 'page')])
                self.assertTrue(rig.flow.lead)
                self.assertEqual(rig.owner._lead_gen, 'g2')
                rig.mark()
                rig.send_report(gen='g1', applied=-30.0)    # late, from the generation that left
                rig.pump()
                self.assertTrue(rig.flow.lead)
                self.assertNotIn('page', rig.names())
                self.assertTrue(rig.log('report_dropped'))
        self.assertEqual(sequences[0], ['follow', 'adopt', 'page'])
        self.assertEqual(sequences[1], sequences[0], 'the order of the two requests matters')
        # No new generation within SWAP_PARK_MS (it is slow, or an older page that never reports): the owner follows.
        rig = Rig(self)
        rig.lead(gen='g1')
        rig.mark()
        rig.owner.page_report(report(gen='g1', leaving=True))
        rig.pump()
        rig.run_for(O.SWAP_PARK_MS - 50, step=50)
        self.assertTrue(rig.flow.lead)
        rig.pump(50)
        self.assertFalse(rig.flow.lead, 'the lead waited past SWAP_PARK_MS')
        self.assertEqual(rig.names().count('follow'), 1)
        # An older page's code reads GET /api/volume: the owner follows at once.
        rig = Rig(self)
        rig.lead(gen='g1')
        rig.owner.page_report(report(gen='g1', leaving=True))
        rig.pump()
        box = O._Box(rig.clock())
        rig.owner.events.put(('read', box))
        rig.pump(10)
        self.assertFalse(rig.flow.lead)
        self.assertEqual(box.answer, {'volume': 50, 'db': db_of(50.0)})

    def test_an_older_pages_wait_on_the_windows_volume_ends_the_swap_wait(self):
        # An older page's code reads GET /api/volume at load and long-polls /api/volume-wait. Its first GET can reach
        # the owner before the leaving does; the next request it makes is a wait, which ends the wait for a hello.
        rig = Rig(self)
        rig.lead(gen='g1')
        rig.mark()
        rig.owner.page_report(report(gen='g1', leaving=True))
        rig.pump(10)
        self.assertTrue(rig.flow.lead)
        rig.owner.older_page('wait')
        rig.pump(10)
        self.assertFalse(rig.flow.lead, 'the lead waited for a hello the older page never sends')
        self.assertEqual([row['why'] for row in rig.log('lead') if row['to'] == 'follow'], ['older page (wait)'])
        # While the owner leads with no swap under way, such a request changes nothing.
        rig = Rig(self)
        rig.lead(gen='g1')
        rig.owner.older_page('wait')
        rig.pump(10)
        self.assertTrue(rig.flow.lead)

    def test_another_active_v2_page_is_re_adopted_without_follow(self):
        rig = Rig(self)
        rig.lead()
        rig.send_report(pid='p2', gen='h1', applied=-9.0)
        rig.pump()
        rig.mark()
        rig.bus.active = 'p2'
        rig.pump(250)
        self.assertEqual([n for n in rig.names() if n in ('adopt', 'follow', 'page')], ['adopt', 'page'])
        self.assertEqual(rig.owner.snapshot()['leadPid'], 'p2')
        self.assertEqual(rig.flow.gain_db, -9.0, 're-adopt takes the lower gain')

    def test_reports_of_other_pages_never_reach_the_flow(self):
        rig = Rig(self)
        rig.lead()
        rig.mark()
        other = dict(MOMENT, videoId='other-window')
        rig.send_report(pid='p2', gen='h1', moment=other)
        rig.pump()
        self.assertEqual([c for c in rig.since() if c[0] in ('page', 'adopt')], [])
        rig.run_for(60_000 + 500, step=250)
        rig.mark()
        rig.bus.active = 'p2'
        rig.pump(250)
        self.assertNotIn('adopt', rig.names(), 'the report of a page that was not active is dropped after 60 s')
        self.assertFalse(rig.flow.lead)


class Clocks(unittest.TestCase):
    def test_the_store_times_come_back_as_flow_time_and_published_times_are_wall_clock(self):
        rig = Rig(self)
        wall = rig.clock.wall()
        store = {'levels': {'spk': -2.0}, 'raiseTimes': [wall - 1_000, wall + 10_000], 'lastDrainAt': wall - 5_000}
        rig.lead(store=store)
        self.assertEqual(rig.flow.raise_times, [rig.clock() - 1_000], 'a time in the future is dropped')
        self.assertEqual(rig.flow.last_drain_at, rig.clock() - 5_000)
        state = rig.owner.snapshot()
        self.assertEqual(state['raiseTimes'], [wall - 1_000])
        self.assertEqual(state['lastDrainAt'], wall - 5_000)
        self.assertEqual(state['now'], wall)

    def test_the_published_gain_is_the_flows_not_the_pages(self):
        rig = Rig(self)
        rig.lead(applied=-6.0, level=-16.0)
        rig.send_report(applied=-3.0)
        rig.pump()
        self.assertEqual(rig.flow.applied_db, -3.0)
        self.assertEqual(rig.owner.snapshot()['gainDb'], rig.flow.gain_db)
        self.assertEqual(rig.owner.snapshot()['gainDb'], -6.0)


class Commands(unittest.TestCase):
    def test_volup_leading_answers_what_the_flow_said(self):
        # Each case on an owner of its own: a new generation of the same page is an in-place swap, whose lead entry
        # keeps the flow's own levels, so its store could not bring another level here.
        rig = Rig(self)
        rig.lead()
        self.assertEqual(rig.answer({'cmd': 'volup'}), (200, {'ok': True, 'volume': 'owner', 'said': 'raised'}))
        rig = Rig(self, pct=100.0)
        rig.lead(applied=0.0, level=0.0)                            # at the system's top: nothing left to raise
        self.assertEqual(rig.answer({'cmd': 'volup'})[1]['said'], 'no_room')
        rig = Rig(self)
        rig.lead(sounding=False)
        self.assertEqual(rig.answer({'cmd': 'volup'})[1]['said'], 'silent')
        # No level known yet (the first look comes with the next tick): the report and the tap in one batch.
        rig2 = Rig(self)
        rig2.send_report(applied=0.0, store=None)
        box = rig2.command({'cmd': 'volup'})
        self.assertEqual(box.answer, (200, {'ok': True, 'volume': 'owner', 'said': 'no_level'}))

    def test_a_tap_is_answered_with_what_its_windows_part_really_did(self):
        # The eleventh review of #282 (probe11 T1): key_up says 'raised' before its Windows set is made, and a set that
        # failed, was overtaken by the listener's hand or never showed where it landed still answered 'raised'. The
        # owner answers with the flow's tap_said once key_up's actions are done: the set, its set_result and, after
        # 'unknown', the read-back. With the gain at 0 dB the tap is all Windows, so when that part did not land
        # nothing rose: 'no_room'.
        def landed(ep, basis, target):
            ep.move(db=target)
            return ('moved',) + ep.now()

        def hand(ep, basis, target):
            ep.move(pct=55.0)                           # the listener moved Windows a moment before the set
            return ('changed',) + ep.now()
        cases = {
            'moved': (dict(sets=[landed]), 'raised'),
            'failed': (dict(sets=[('failed', 'setting the volume failed: scripted')]), 'no_room'),
            'changed by hand': (dict(sets=[hand]), 'no_room'),
            'unknown, the read-back shows it did not move': (
                dict(sets=[('unknown', 'reading the volume back failed: scripted')], reacquires=['same']), 'no_room'),
            'unknown, the read-back shows it landed': (
                dict(sets=[lambda ep, basis, target: (ep.move(db=target), ('unknown', 'scripted'))[1]]), 'raised'),
        }
        for name, (script, said) in cases.items():
            with self.subTest(name):
                rig = Rig(self)
                rig.lead(applied=0.0, level=-2.0)
                rig.ep.sets = list(script.get('sets', []))
                if script.get('reacquires') == ['same']:
                    rig.ep.reacquires = [rig.ep.now()]
                status, answer = rig.answer({'cmd': 'volup'})
                self.assertEqual((status, answer), (200, {'ok': True, 'volume': 'owner', 'said': said}))
                self.assertEqual(rig.log('cmd')[-1]['said'], said)
                in_line = [row for row in rig.log('in') if row['in'] == 'key_up'][-1]
                self.assertEqual(in_line['said'], 'raised', 'the log lost what key_up itself said')
        # With a gain part the tap raised something even when its Windows part failed.
        rig = Rig(self)
        rig.lead(applied=-1.0, level=-2.0)
        rig.ep.sets = [('failed', 'setting the volume failed: scripted')]
        self.assertEqual(rig.answer({'cmd': 'volup'})[1]['said'], 'raised')
        self.assertGreater(rig.flow.gain_db, -1.0)

    def test_a_parked_tap_is_answered_with_what_its_windows_part_really_did(self):
        # A tap that waited for a swap's new generation goes through the same answer once that generation leads.
        rig = Rig(self)
        rig.lead(applied=0.0, level=-2.0)
        rig.owner.page_report(report(gen='g1', leaving=True, applied=0.0))
        rig.pump(10)
        rig.run_for(O.SWAP_PARK_MS, step=50)
        self.assertFalse(rig.flow.lead)
        box = rig.command({'cmd': 'volup'})
        self.assertFalse(box.done.is_set())
        rig.ep.sets = [('failed', 'setting the volume failed: scripted')]
        rig.owner.page_report(report(gen='g2', applied=0.0, store={'levels': {'spk': -2.0}}))
        rig.pump(20)
        self.assertEqual(box.answer, (200, {'ok': True, 'volume': 'owner', 'said': 'no_room'}))
        self.assertEqual(rig.recorder.wait(1, timeout=0.2), [], 'a tap that raised nothing was recorded as a like')


    def test_volup_following_is_forwarded_or_409(self):
        rig = Rig(self)
        self.assertEqual(rig.answer({'cmd': 'volup'}), (200, {'ok': True, 'volume': 'owner', 'said': 'forward'}))
        self.assertEqual(rig.bus.sent, ['volup'])
        rig.bus.active = None
        self.assertEqual(rig.answer({'cmd': 'volup'}), (409, {'error': 'no player page open', 'volume': 'owner'}))

    def test_a_hold_lowers_windows_in_follow_mode_too(self):
        rig = Rig(self, active=None)
        rig.mark()
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 7, 'n': 0})[1]['said'], 'lowering')
        self.assertIn('key_down', rig.names())
        self.assertEqual([c for c in rig.ep_since() if c[0] == 'set_pct'], [('set_pct', db_of(50.0), 48.0)])
        self.assertAlmostEqual(rig.ep.pct, 48.0, places=2)

    def test_a_volcancel_says_how_many_steps_its_hold_took_windows_down(self):
        # For the keys' log line (#340): the sets of this hold that moved Windows, counted afresh for each hold, and
        # none for a hold that is not the owner's last one.
        rig = Rig(self, pct=70.0)
        rig.lead(applied=-6.0, level=db_of(70.0) - 3.0)
        before = rig.ep.names().count('set_pct')
        for n in range(1, 4):
            rig.answer({'cmd': 'voldown', 'hold': 8, 'n': n})
            rig.pump(80)
        moved = rig.ep.names().count('set_pct') - before
        self.assertGreaterEqual(moved, 2)
        self.assertEqual(rig.answer({'cmd': 'volcancel', 'hold': 8}), (200, {'ok': True, 'volume': 'owner',
                                                                             'steps': moved}))
        rig.answer({'cmd': 'voldown', 'hold': 9, 'n': 1})
        rig.answer({'cmd': 'volcancel', 'hold': 9})
        self.assertEqual(rig.answer({'cmd': 'volcancel', 'hold': 8}), (200, {'ok': True, 'volume': 'owner'}))

    def test_a_voldown_of_a_cancelled_or_ended_hold_is_ignored(self):
        rig = Rig(self, active=None)
        rig.answer({'cmd': 'voldown', 'hold': 'h1'})
        self.assertEqual(rig.answer({'cmd': 'volcancel', 'hold': 'h1'}), (200, {'ok': True, 'volume': 'owner', 'steps': 1}))
        rig.mark()
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 'h1', 'n': 3})[1]['said'], 'ended')
        self.assertNotIn('key_down', rig.names())
        rig.answer({'cmd': 'voldown', 'hold': 'h2'})
        rig.answer({'cmd': 'voldown', 'hold': 'h3'})      # a new hold replaces h2: h2 has ended
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 'h2'})[1]['said'], 'ended')

    def test_hold_ids_are_never_compared_by_size(self):
        rig = Rig(self, active=None)
        rig.answer({'cmd': 'voldown', 'hold': 1_767_000_000_100})
        rig.answer({'cmd': 'volcancel', 'hold': 1_767_000_000_100})
        rig.mark()
        # The keys' wall clock went back: a smaller id is a new hold.
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 1_766_999_000_000})[1]['said'], 'lowering')
        self.assertIn('key_down', rig.names())
        rig.answer({'cmd': 'volcancel', 'hold': 1_766_999_000_000})
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 1_767_000_000_100})[1]['said'], 'ended')
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 1_767_000_000_200})[1]['said'], 'lowering')

    def test_volup_ends_an_open_hold(self):
        rig = Rig(self)
        rig.lead()
        rig.answer({'cmd': 'voldown', 'hold': 9})
        rig.mark()
        rig.answer({'cmd': 'volup'})
        names = [n for n in rig.names() if n in ('key_cancel', 'key_up')]
        self.assertEqual(names, ['key_cancel', 'key_up'])
        self.assertEqual(next(c for c in rig.since() if c[0] == 'key_cancel')[1][0], 9)
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 9})[1]['said'], 'ended')

    def test_a_lease_expiry_does_not_end_the_hold_id(self):
        rig = Rig(self, active=None)
        rig.answer({'cmd': 'voldown', 'hold': 4})
        rig.run_for(400)                                # the flow's lease of 150 ms lapsed
        self.assertIsNone(rig.flow.hold)
        rig.mark()
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 4})[1]['said'], 'lowering')
        self.assertIn('set_pct', [c[0] for c in rig.ep_since()])

    def test_stale_commands_are_dropped(self):
        rig = Rig(self)
        rig.lead()
        rig.mark()
        abandoned = rig.command({'cmd': 'volup'}, pump=False)
        abandoned.abandoned = True
        old = rig.command({'cmd': 'voldown', 'hold': 3}, pump=False)
        old.at -= 2_001
        rig.pump()
        self.assertEqual([n for n in rig.names() if n.startswith('key_')], [])
        self.assertEqual(len(rig.log('stale_cmd')), 2)
        self.assertEqual(old.answer[0], 503)


class Likes(unittest.TestCase):
    def test_likes_are_recorded_off_the_owner_thread_with_source_and_dbs(self):
        rig = Rig(self)
        rig.lead()
        rig.answer({'cmd': 'volup'})
        rows = rig.recorder.wait(1)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(rig.recorder.threads, ['volume-likes'])
        self.assertEqual((row['videoId'], row['queue_id'], row['pos'], row['source'], row['direction']),
                         ('track-a', 7, 12.5, 'key', 'up'))
        self.assertEqual(row['level'], round(rig.ep.pct))
        self.assertAlmostEqual(row['windows_db'], rig.ep.db, places=3)
        self.assertEqual(row['gain_db'], 0.0)
        self.assertAlmostEqual(row['heard_db'], row['windows_db'] + row['gain_db'], places=3)
        self.assertGreater(row['net_db'], 0.5)
        # Without a moment there is nothing to like: no row, one line in the log.
        rig2 = Rig(self)
        rig2.lead(moment=None)
        rig2.answer({'cmd': 'volup'})
        self.assertEqual(rig2.recorder.wait(1, timeout=0.2), [])
        self.assertEqual(len(rig2.log('like_dropped')), 1)


    def test_a_taps_like_counts_what_its_windows_part_landed_whichever_input_says_it(self):
        # The eleventh review of #282: the tap's like waits for its set's result and counts only what landed. The owner
        # records a Like from whichever input brings it: set_result for a set that moved, the read-back's reading after
        # 'unknown'. A set that failed brings none (the gain at 0 dB: nothing rose).
        def halfway(ep, basis, target):
            ep.move(db=basis + (target - basis) / 2)
            return ('moved',) + ep.now()

        def unseen(ep, basis, target):
            ep.move(db=basis + (target - basis) / 2)
            return ('unknown', 'reading the volume back failed: scripted')
        for name, sets, source in (('moved halfway', [halfway], 'set_result'),
                                   ('unknown, then the read-back', [unseen], 'reading'),
                                   ('failed', [('failed', 'scripted')], None)):
            with self.subTest(name):
                rig = Rig(self)
                rig.lead(applied=0.0, level=-2.0)
                basis = rig.ep.db
                rig.ep.sets = sets
                rig.mark()
                rig.answer({'cmd': 'volup'})
                if source is None:
                    self.assertEqual(rig.recorder.wait(1, timeout=0.2), [])
                    continue
                rows = rig.recorder.wait(1)
                self.assertEqual(len(rows), 1)
                row = rows[0]
                self.assertAlmostEqual(row['net_db'], rig.ep.db - basis, places=3)
                self.assertAlmostEqual(row['windows_db'], rig.ep.db, places=3)
                self.assertEqual(row['gain_db'], 0.0)
                self.assertAlmostEqual(row['heard_db'], rig.ep.db, places=3)
                liked = [row for row in rig.log('in') if any(out.startswith('like:key') for out in row['out'])]
                self.assertEqual([row['in'] for row in liked], [source])

    def test_a_like_rows_percent_is_that_of_its_own_windows_db(self):
        # The fourth review of #285: a like row's `level` was the Windows percent at the moment the owner wrote it, and
        # a Like often comes in another input than the reading it counts. Its percent is the one of its windows_db.
        # A tap with a gain part whose Windows set the listener's hand overtook (to 70%): its like is the gain part at
        # the tap's own Windows, 50%.
        def hand(ep, basis, target):
            ep.move(pct=70.0)
            return ('changed',) + ep.now()
        rig = Rig(self)
        rig.lead(applied=-0.1, level=db_of(50.0) + 3.0)    # the gain takes 0.1 dB, Windows the rest
        basis = rig.ep.db
        rig.ep.sets = [hand]
        self.assertEqual(rig.answer({'cmd': 'volup'})[1]['said'], 'raised')
        row = rig.recorder.wait(1)[0]
        self.assertAlmostEqual(row['windows_db'], basis, places=3)
        self.assertEqual(row['level'], 50, "the row's percent is the hand's, not its windows_db's")
        # A raise by hand to 60% that a switch to the headphones settles, whose Windows reads the same dB at another
        # percent (each device has its own curve): the like is the speakers' 60%, not the headphones' 35%.
        rig = Rig(self)
        rig.lead(applied=-6.0, level=db_of(50.0) - 6.0)
        rig.run_for(1_000)
        rig.ep.move(pct=60.0)
        rig.ep.push_volume()
        rig.pump()
        rig.run_for(500)
        rig.ep.pct = 35.0                                   # the same dB as the speakers' 60%
        rig.ep.push_device('hp')
        rig.run_for(1_000)
        row = rig.recorder.wait(1)[0]
        self.assertEqual((row['source'], row['level']), ('hand', 60))
        self.assertAlmostEqual(row['windows_db'], db_of(60.0), places=3)
        self.assertEqual(rig.flow.device_id, 'hp')
        self.assertAlmostEqual(rig.flow.windows_db, row['windows_db'], places=3)



class Modes(unittest.TestCase):
    def test_portable_leads_the_gain_alone(self):
        rig = Rig(self, portable=True)
        self.assertEqual(rig.calls[0][:2], ('device', ('portable', 0.0, 100.0, False, 0.0, rig.clock())))
        rig.lead(applied=-12.0, level=None, store={'levels': {'portable': -3.0}})
        state = rig.owner.snapshot()
        self.assertEqual((state['system'], state['windowsDb'], state['windowsPct'], state['deviceId']),
                         (False, None, None, None))
        self.assertFalse(rig.flow.routed)
        status, answer = rig.answer({'cmd': 'volup'})
        self.assertEqual(answer['said'], 'raised')
        self.assertGreater(rig.flow.gain_db, -12.0)
        self.assertEqual(rig.flow.windows_db, 0.0, 'a tap raised the gain alone')
        rig.mark()
        rig.answer({'cmd': 'voldown', 'hold': 1})
        results = [c for c in rig.since() if c[0] == 'set_result']
        self.assertEqual(results[0][1][1], 'failed')
        self.assertEqual(rig.owner._windows_answer(rig.owner.snapshot()), {'volume': None, 'db': None})

    def test_an_endpoint_that_fails_to_build_is_retried_every_30_s(self):
        attempts = []
        holder = {}

        def factory(events):
            attempts.append(1)
            if len(attempts) < 3:
                raise OSError('the audio service is away')
            holder['ep'] = FakeEndpoint(events)
            return holder['ep']
        rig = Rig(self, factory=factory)
        self.assertEqual(rig.calls[0][:2], ('device', (None, None, None, False, 0.0, rig.clock())))
        state = rig.owner.snapshot()
        self.assertEqual((state['system'], state['windowsPct'], state['volume']), (True, None, 'owner'))
        # With no Endpoint the owner cannot lower Windows: the answer leaves "volume": "owner" out, so the keys
        # lower it themselves (keys.lowers_here; tests/volume/test_keys_contract.py), and the flow gets no hold.
        rig.mark()
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 2, 'n': 0}), (200, {'ok': True,
                                                                                  'said': 'no_system_volume'}))
        self.assertNotIn('key_down', rig.names())
        rig.run_for(29_900, step=100)
        self.assertEqual(len(attempts), 1)
        rig.run_for(200, step=100)
        self.assertEqual(len(attempts), 2)
        rig.run_for(30_000, step=100)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(rig.flow.device_id, 'spk')
        self.assertEqual(rig.owner.snapshot()['windowsPct'], 50.0)
        self.assertEqual(len([c for c in rig.calls if c[0] == 'device' and c[1][0] is None]), 1)
        # The hold the keys lowered for themselves stays theirs to its end, so there is never a second writer; the
        # next hold is the owner's again.
        rig.mark()
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 2, 'n': 400})[1], {'ok': True,
                                                                                  'said': 'no_system_volume'})
        self.assertEqual(rig.answer({'cmd': 'volcancel', 'hold': 2}), (200, {'ok': True}))
        self.assertNotIn('key_down', rig.names())
        self.assertEqual(rig.answer({'cmd': 'voldown', 'hold': 3, 'n': 0})[1]['volume'], 'owner')
        self.assertIn('key_down', rig.names())
        self.assertEqual(holder['ep'].names().count('set_pct'), 1)


class OldFunctions(unittest.TestCase):
    def test_with_no_endpoint_an_older_page_reads_and_sets_through_the_old_functions(self):
        # The Endpoint failed to build (its callbacks could not be registered); the desktop module's old functions need
        # none. On the owner thread they keep one writer, and an older page's own flow is not left blind.
        def factory(events):
            raise OSError('registering the volume callback failed')
        rig = Rig(self, factory=factory, active=None)

        class Old:
            def __init__(self):
                self.db, self.pct, self.calls = db_of(50.0), 50.0, []

            def system_volume(self):
                return round(self.pct)

            def system_volume_db(self):
                return self.db

            def set_system_volume_db(self, db):
                self.calls.append(('db', db, threading.current_thread().name))
                self.db, self.pct = db, pct_of(db)

            def set_system_volume(self, level):
                self.calls.append(('level', level, threading.current_thread().name))
                self.db, self.pct = db_of(float(level)), float(level)
        old = rig.owner.legacy = Old()
        box = O._Box(rig.clock())
        rig.owner.events.put(('read', box))
        rig.pump()
        self.assertEqual(box.answer, {'volume': 50, 'db': db_of(50.0)})
        box = O._Box(rig.clock())
        rig.owner.events.put(('legacy_set', {'db': db_of(40.0)}, box))
        rig.pump()
        self.assertEqual(box.answer, ({'volume': 40, 'db': db_of(40.0)}, True))
        self.assertEqual([c[:2] for c in old.calls], [('db', db_of(40.0))])
        # While the owner leads, nothing is set that way either.
        rig.bus.active = 'p1'
        rig.lead(applied=-6.0)
        box = O._Box(rig.clock())
        rig.owner.events.put(('legacy_set', {'db': db_of(30.0)}, box))
        rig.pump()
        self.assertFalse(box.answer[1])
        self.assertEqual(len(old.calls), 1)
        # Portable has no Windows volume at all: nothing is read or set.
        rig2 = Rig(self, portable=True, active=None)
        old2 = rig2.owner.legacy = Old()
        box = O._Box(rig2.clock())
        rig2.owner.events.put(('legacy_set', {'db': -3.0}, box))
        rig2.pump()
        self.assertEqual((box.answer[1], old2.calls), (False, []))


class Waiters(unittest.TestCase):
    def test_the_state_token_and_waiters(self):
        rig = Rig(self)
        state = rig.owner.snapshot()
        for token in ('', 'deadbeef-1', state['token'].split('-')[0] + '-0'):
            with self.subTest(token=token):
                started = time.monotonic()
                self.assertEqual(rig.owner.wait_state(token, 5)['token'], state['token'])
                self.assertLess(time.monotonic() - started, 0.5)
        got = {}
        waiter = threading.Thread(target=lambda: got.update(rig.owner.wait_state(state['token'], 5)))
        waiter.start()
        time.sleep(0.1)
        self.assertTrue(waiter.is_alive(), 'the current token answered at once')
        rig.owner._publish()
        waiter.join(2)
        self.assertNotEqual(got['token'], state['token'])
        started = time.monotonic()
        self.assertEqual(rig.owner.wait_state(got['token'], 0.2)['token'], got['token'])
        self.assertGreaterEqual(time.monotonic() - started, 0.2)

    def test_wait_windows_wakes_on_a_windows_change_only(self):
        rig = Rig(self, active=None)
        seen = rig.owner.snapshot()['windowsDb']
        got = {}
        waiter = threading.Thread(target=lambda: got.update(rig.owner.wait_windows(seen, 5)))
        waiter.start()
        rig.owner._publish()                            # same Windows: keeps waiting
        time.sleep(0.1)
        self.assertTrue(waiter.is_alive())
        rig.ep.move(pct=70.0)
        rig.ep.push_volume()
        rig.pump()
        waiter.join(2)
        self.assertEqual(got, {'volume': 70, 'db': db_of(70.0)})
        self.assertEqual(rig.owner.wait_windows(None, 5)['volume'], 70)


class Log(unittest.TestCase):
    def test_the_log_is_one_json_line_per_decision_and_rotates(self):
        rig = Rig(self)
        rig.lead()
        rig.answer({'cmd': 'volup'})
        kinds = {row['kind'] for row in rig.log()}
        self.assertTrue({'in', 'set', 'flow', 'lead', 'cmd', 'like', 'endpoint'} <= kinds, kinds)
        sets = rig.log('set')
        self.assertEqual((sets[0]['kind'], sets[0]['outcome']), ('set', 'moved'))
        self.assertEqual(rig.log('cmd')[-1]['said'], 'raised')
        tap = [row for row in rig.log('in') if row['in'] == 'key_up'][0]
        self.assertEqual(tap['said'], 'raised')
        self.assertTrue(any(out.startswith('set:tap') for out in tap['out']))
        # A tick that does nothing writes nothing.
        rig.send_report(applied=rig.flow.gain_db, sounding=False)
        rig.run_for(1_000)
        lines = len(rig.log())
        rig.run_for(1_000, step=250)
        self.assertEqual(len(rig.log()), lines)
        # Rotation at the limit.
        rig.owner.log_max_bytes = 2_000
        for _ in range(40):
            rig.owner._log('error', repr='x' * 100)
        self.assertTrue(rig.owner.log_path.with_name('volume.log.1').exists())
        self.assertLessEqual(rig.owner.log_path.stat().st_size, 2_000)

    def test_a_failing_input_is_logged_and_the_thread_keeps_running(self):
        owner = O.Owner(_temporary(self), endpoint_factory=FakeEndpoint, bus=FakeBus(), record=Recorder(), legacy=None)
        calls = []
        owner.flow = FlowSpy(owner.flow, calls, fail={'adopt': 1})
        owner.start()
        self.addCleanup(owner.stop)
        owner.page_report(report(applied=0.0, store={'levels': {'spk': -2.0}}))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not any(
                row.get('in') == 'adopt' for row in _lines(owner) if row['kind'] == 'error'):
            time.sleep(0.02)
        self.assertTrue(any(row.get('in') == 'adopt' for row in _lines(owner) if row['kind'] == 'error'))
        self.assertTrue(owner.alive())
        status, answer = owner.command({'cmd': 'voldown', 'hold': 1, 'n': 0})
        self.assertEqual((status, answer['said']), (200, 'lowering'))
        self.assertTrue(owner.alive())

    def test_stop_closes_the_endpoint(self):
        holder = {}

        def factory(events):
            holder['ep'] = FakeEndpoint(events)
            return holder['ep']
        owner = O.start(_temporary(self), endpoint_factory=factory, bus=FakeBus(), record=Recorder(),
                        legacy=None)
        self.addCleanup(owner.stop)
        self.assertIs(O.running(), owner)
        self.assertEqual(owner.command({'cmd': 'volup'})[1]['said'], 'forward')
        owner.stop()
        self.assertTrue(holder['ep'].closed)
        self.assertEqual(holder['ep'].names()[-1], 'close')
        self.assertIsNone(O.running())
        self.assertFalse(owner.alive())


class Swap(unittest.TestCase):
    """An in-place page swap (M58): the old generation says it is leaving and the new one reports, in either order,
    while the music plays on. The owner and the flow together must neither drop nor raise what is heard."""

    def swap(self, rig, gain, leaving_first, gen='g1', new='g2'):
        # Both generations send the store the page wrote from the owner's last state.
        store = {'gainDb': gain, 'levels': dict(rig.flow.levels), 'deviceId': rig.flow.device_id}
        leaving = report(gen=gen, leaving=True, applied=gain, store=store)
        fresh = report(gen=new, applied=gain, store=store)
        for item in ((leaving, fresh) if leaving_first else (fresh, leaving)):
            rig.owner.page_report(item)
            rig.pump(20)

    def test_a_small_raise_by_hand_is_not_taken_off_at_a_swap(self):
        for leaving_first in (True, False):
            with self.subTest(leaving_first=leaving_first):
                rig = Rig(self)
                rig.lead(applied=-6.0, level=db_of(50.0) - 6.0)
                rig.ep.move(pct=50.9)                   # 0.27 dB: under RAISE_DB, so no new level
                rig.ep.push_volume()
                rig.run_for(4_600)
                self.assertFalse(rig.flow.gesture, 'the raise did not settle')
                self.assertEqual(rig.flow.level_db, db_of(50.0) - 6.0)
                gain = rig.flow.gain_db
                self.swap(rig, gain, leaving_first)
                self.assertTrue(rig.flow.lead)
                self.assertEqual(rig.flow.gain_db, gain, 'the swap took the small raise off while the music plays')

    def test_a_change_by_hand_between_the_leaving_and_the_hello_is_kept(self):
        # The old generation's leaving reaches the owner first, the new one's hello tens of ms later (60 ms here). A
        # raise by hand in that gap, while the music plays on, is the listener's: it is neither taken off at the new
        # generation's lead entry nor lost from the level. A hold step in the gap lowers the level like any other.
        for name, change in (('a raise', 'raise'), ('a hold', 'hold')):
            with self.subTest(name):
                rig = Rig(self)
                rig.lead(applied=-6.0, level=db_of(50.0) - 6.0)
                rig.run_for(1_000)
                gain = rig.flow.gain_db
                store = {'gainDb': gain, 'levels': dict(rig.flow.levels), 'deviceId': 'spk'}
                rig.owner.page_report(report(gen='g1', leaving=True, applied=gain, store=store))
                rig.pump(10)
                if change == 'raise':
                    rig.ep.move(pct=56.0)
                    rig.ep.push_volume()
                    rig.pump(30)
                else:
                    rig.answer({'cmd': 'voldown', 'hold': 5, 'n': 0})
                    rig.pump(30)
                    rig.answer({'cmd': 'volcancel', 'hold': 5})
                set_by_hand = rig.ep.db + gain
                rig.owner.page_report(report(gen='g2', applied=gain, store=store))
                rig.pump(20)
                self.assertTrue(rig.flow.lead)
                self.assertEqual(rig.flow.gain_db, gain, 'the new generation\'s lead entry took the change off')
                rig.run_for(F.SETTLE_MS + 500)
                self.assertAlmostEqual(rig.flow.level_db, set_by_hand, places=3)
                if change == 'raise':
                    self.assertEqual([row['source'] for row in rig.recorder.wait(1)], ['hand'])

    def test_a_level_the_flow_set_just_before_the_swap_is_kept(self):
        # The page writes its store one latency after each Publish and stops at the leaving, so the store both
        # generations send can lack a level the flow has just set: a hold or a raise by hand that settled by quiet a
        # moment before the swap, or one that would settle inside the wait for the hello. The lead entry keeps the
        # flow's own level; from the store, a lowering would come undone and the next tap would only go back up to the
        # old level instead of raising the level the listener has just chosen (#354), and a raise would come off at the
        # next pause.
        timings = (
            ('settled 10 ms before the leaving', 'settled', 20, True),
            ('settled 10 ms before the hello, which comes first', 'settled', 20, False),
            ('due to settle inside the wait for the hello', 'due', 700, True),
        )
        for change in ('hold', 'raise'):
            for name, when, gap, leaving_first in timings:
                with self.subTest(change=change, timing=name):
                    rig = Rig(self)
                    level0 = db_of(50.0) - 3.0              # gain -6: heard is 3 dB under the level, so a tap raises
                    rig.lead(applied=-6.0, level=level0)
                    rig.run_for(1_000)
                    gain = rig.flow.gain_db
                    # What the page stored from the owner's last state before the change; nothing newer reaches it.
                    store = {'gainDb': gain, 'levels': dict(rig.flow.levels), 'deviceId': 'spk', 'ceilingDb': level0}
                    if change == 'hold':
                        for n in range(1, 7):
                            rig.answer({'cmd': 'voldown', 'hold': 77, 'n': n})
                            rig.pump(80)
                        rig.answer({'cmd': 'volcancel', 'hold': 77})
                    else:
                        rig.ep.move(pct=65.0)               # heard ends 0.9 dB over the old level
                        rig.ep.push_volume()
                        rig.pump()
                    set_by_hand = rig.ep.db + gain
                    last = rig.flow.gesture['last_at']
                    if when == 'settled':
                        while rig.flow.gesture is not None:
                            rig.pump(10)
                        rig.pump(10)
                    else:
                        while rig.clock() - last < F.SETTLE_MS - 300:   # the tick that settles it is under 550 ms away
                            rig.pump(10)
                        self.assertIsNotNone(rig.flow.gesture)
                    leaving = report(gen='g1', leaving=True, applied=gain, store=store)
                    hello = report(gen='g2', applied=gain, store=store)
                    first, second = (leaving, hello) if leaving_first else (hello, leaving)
                    rig.owner.page_report(first)
                    rig.pump(1)
                    rig.run_for(gap, step=10)
                    rig.owner.page_report(second)
                    rig.pump(1)
                    self.assertTrue(rig.flow.lead)
                    self.assertEqual(rig.owner._lead_gen, 'g2')
                    self.assertAlmostEqual(rig.flow.level_db, set_by_hand, places=3,
                                           msg='the lead entry took the level from the older store')
                    rig.run_for(300)
                    heard = rig.flow.level_db       # an up step that waits for the page gives its gain back first
                    # At that level a tap raises the level itself, a third of the way up to Windows 100% with the gain
                    # at 0 dB (#354): from the level just chosen, not from the older store's.
                    rig.answer({'cmd': 'volup'})
                    rig.run_for(300)
                    tapped = rig.ep.db + rig.flow.gain_db
                    r = 10 ** (heard / 20)
                    self.assertAlmostEqual(tapped, 20 * math.log10(r + (1 - r) / 3), delta=0.01,
                                           msg='the tap did not raise the level the listener has just chosen')
                    self.assertAlmostEqual(rig.flow.level_db, tapped, delta=0.001)    # the endpoint reads 3 decimals
                    rig.send_report(gen='g2', applied=rig.flow.gain_db, sounding=False)   # a pause: the silence clamp
                    rig.run_for(500)
                    self.assertAlmostEqual(rig.ep.db + rig.flow.gain_db, tapped, places=3,
                                           msg='the pause took the tap off')

    def test_after_an_older_page_the_lead_entry_takes_the_store_again(self):
        # The swap went to older code (no hello: the owner follows after the wait), which runs its own flow and writes
        # its own store ({gainDb, ceilingDb}, no levels). A protocol-2 generation that comes back within seconds brings
        # that store, whose level is newer than the flow's: it is taken, not the flow's own from before the swap.
        rig = Rig(self)
        rig.lead(applied=-6.0, level=db_of(50.0) - 6.0)
        rig.owner.page_report(report(gen='g1', leaving=True, applied=-6.0))
        rig.pump(10)
        rig.run_for(O.SWAP_PARK_MS, step=50)
        self.assertFalse(rig.flow.lead)
        box = O._Box(rig.clock())
        rig.owner.events.put(('read', box))             # the older code's GET /api/volume
        rig.pump(10)
        older_level = db_of(50.0) - 9.0                 # the listener lowered it while the older page ran
        rig.owner.page_report(report(gen='g3', applied=-9.0, store={'gainDb': -9.0, 'ceilingDb': older_level}))
        rig.pump(10)
        self.assertTrue(rig.flow.lead)
        self.assertAlmostEqual(rig.flow.level_db, older_level, places=3)
        self.assertEqual(len(rig.log('swap_levels_dropped')), 1)

    def test_the_wait_for_the_hello_makes_no_automatic_windows_set(self):
        # Windows at 70%: return steps every 2 s while the music sounds. Between the leaving and the hello no code
        # plays the owner's gain (and an older page never does), so a step there would dip the music until the new
        # code runs, or for good, and an older page's own flow would take it for the listener's lowering. Whatever
        # the step's phase at the swap, nothing sets Windows until the owner follows or the new generation leads.
        for older in (True, False):
            for offset in range(0, F.MOVE_EVERY_MS, 100):
                with self.subTest(older_page=older, offset=offset):
                    rig = Rig(self, pct=70.0)
                    rig.lead(applied=-6.0, level=db_of(70.0) - 6.0)
                    while not [c for c in rig.ep.calls if c[0] == 'compare_and_set']:
                        rig.pump(50)
                    rig.run_for(300)
                    rig.send_report(applied=rig.flow.gain_db)       # the page plays the make-up
                    rig.pump(10)
                    rig.run_for(offset, step=10)
                    played = rig.flow.gain_db
                    if older:
                        box = O._Box(rig.clock())
                        rig.owner.events.put(('read', box))         # the older code's first GET, before the leaving
                        rig.pump(5)
                    rig.mark()
                    rig.owner.page_report(report(gen='g1', leaving=True, applied=played))
                    rig.pump(5)
                    if older:
                        while rig.flow.lead:
                            rig.pump(10)
                    else:
                        rig.run_for(O.SWAP_PARK_MS - 200, step=10)
                        rig.owner.page_report(report(gen='g2', applied=played))
                        rig.pump(5)
                        self.assertTrue(rig.flow.lead)
                    self.assertEqual([c for c in rig.ep_since() if c[0] in ('compare_and_set', 'set_pct')], [],
                                     'an automatic Windows set during the wait for the hello')

    def test_a_raise_by_hand_then_a_device_switch_keeps_the_raise(self):
        rig = Rig(self, pct=40.0)
        rig.lead(applied=-6.0, level=db_of(40.0) - 6.0)
        rig.ep.move(pct=55.0)
        rig.ep.push_volume()
        rig.pump()
        raised = rig.flow.windows_db + rig.flow.gain_db
        rig.run_for(800)
        rig.ep.push_device('hp')
        rig.run_for(1_000)
        self.assertEqual(rig.flow.device_id, 'hp')
        self.assertAlmostEqual(rig.flow.levels['spk'], raised, places=3)
        self.assertEqual([row['source'] for row in rig.recorder.wait(1)], ['hand'])

    def test_a_return_steps_make_up_survives_a_swap_before_the_page_played_it(self):
        for leaving_first in (True, False):
            with self.subTest(leaving_first=leaving_first):
                rig = Rig(self, pct=70.0)
                heard = db_of(70.0) - 6.0
                rig.lead(applied=-6.0, level=heard)
                while not [c for c in rig.ep.calls if c[0] == 'compare_and_set']:
                    rig.pump(50)
                self.assertGreater(rig.flow.gain_db, -6.0, 'no step_down came')
                made_up = rig.flow.gain_db
                self.swap(rig, -6.0, leaving_first)     # the page still played -6 dB when it swapped
                self.assertEqual(rig.flow.gain_db, made_up)
                self.assertAlmostEqual(rig.flow.windows_db + rig.flow.gain_db, heard, places=2)

    def test_an_up_step_that_a_swap_stops_gives_its_gain_back(self):
        for leaving_first in (True, False):
            with self.subTest(leaving_first=leaving_first):
                rig = Rig(self, pct=30.0)
                heard = db_of(30.0) - 3.0                # before the up step lowers the gain
                rig.lead(applied=-3.0, level=db_of(30.0) - 1.0)
                while not rig.flow.pending:
                    rig.pump(50)
                lowered = rig.flow.gain_db
                self.assertLess(lowered, -3.0)
                rig.send_report(applied=lowered)        # the page plays the lower gain ...
                rig.pump(20)
                self.swap(rig, lowered, leaving_first)  # ... and swaps before Windows came up
                self.assertEqual([c for c in rig.ep.calls if c[0] == 'compare_and_set'], [])
                self.assertAlmostEqual(rig.flow.windows_db + rig.flow.gain_db, heard, places=3)

    def test_a_tap_during_a_swap_waits_for_the_new_generation(self):
        # While the lead waits for the new generation, the flow still leads: a tap is its tap at once.
        rig = Rig(self)
        rig.lead(applied=-6.0, level=-2.0)
        rig.owner.page_report(report(gen='g1', leaving=True, applied=-6.0))
        rig.pump(10)
        self.assertEqual(rig.answer({'cmd': 'volup'}), (200, {'ok': True, 'volume': 'owner', 'said': 'raised'}))
        # Once that wait is over the owner follows, and a tap waits for the new generation's lead.
        rig = Rig(self)
        rig.lead(applied=-6.0, level=-2.0)
        rig.owner.page_report(report(gen='g1', leaving=True, applied=-6.0))
        rig.pump(10)
        rig.run_for(O.SWAP_PARK_MS, step=50)
        self.assertFalse(rig.flow.lead)
        box = rig.command({'cmd': 'volup'})
        self.assertFalse(box.done.is_set(), 'the tap was answered before the new generation reported')
        self.assertEqual(rig.bus.sent, [], 'forwarded, the new generation would drop the tap')
        rig.mark()
        rig.owner.page_report(report(gen='g2', applied=-6.0, store={'levels': {'spk': -2.0}}))
        rig.pump(20)
        self.assertEqual(box.answer, (200, {'ok': True, 'volume': 'owner', 'said': 'raised'}))
        self.assertEqual([n for n in rig.names() if n in ('adopt', 'page', 'key_up')], ['adopt', 'page', 'key_up'])
        # No new generation within SWAP_PARK_MS: the tap goes to the page as before.
        rig2 = Rig(self)
        rig2.lead(applied=-6.0, level=-2.0)
        rig2.owner.page_report(report(gen='g1', leaving=True, applied=-6.0))
        rig2.pump(10)
        rig2.run_for(O.SWAP_PARK_MS, step=50)
        box = rig2.command({'cmd': 'volup'})
        rig2.run_for(O.SWAP_PARK_MS, step=50)
        self.assertEqual(box.answer, (200, {'ok': True, 'volume': 'owner', 'said': 'forward'}))
        self.assertEqual(rig2.bus.sent, ['volup'])


class Retire(unittest.TestCase):
    def test_a_restart_keeps_a_raise_by_hand_the_listener_just_made(self):
        # A raise by hand while a track plays, and the worker restarts for an update a moment later (the gesture is
        # still open). Settled and published before the exit, the level reaches the page's store, and the next owner's
        # lead entry keeps the raise instead of taking it off while the music plays.
        rig = Rig(self)
        rig.lead(applied=-6.0, level=db_of(50.0) - 6.0)
        rig.run_for(1_000)
        rig.ep.move(pct=60.0)
        rig.ep.push_volume()
        rig.pump()
        raised = rig.ep.db - 6.0
        self.assertTrue(rig.flow.gesture)
        rig.run_for(1_000)
        self.assertFalse(rig.owner.retire(timeout=0))   # no thread here: the test pumps
        rig.pump()
        state = rig.owner.snapshot()
        self.assertEqual((state['lead'], state['lastLeadPid']), (False, 'p1'))
        self.assertAlmostEqual(state['levelDb'], raised, places=3)
        self.assertEqual([row['source'] for row in rig.recorder.wait(1)], ['hand'])
        rig.send_report(applied=-6.0)                   # until the process ends the owner never leads again
        rig.run_for(1_000)
        self.assertFalse(rig.flow.lead)
        # What the page stores from that state (storeVolumeState), and the next owner leading from it.
        store = {'gainDb': -6.0, 'ceilingDb': state['levelDb'], 'levels': state['levels'],
                 'raiseTimes': state['raiseTimes'], 'lastDrainAt': state['lastDrainAt'],
                 'windowsDb': state['windowsDb'], 'deviceId': state['deviceId']}
        rig2 = Rig(self, pct=60.0)
        rig2.lead(applied=-6.0, store=store)
        adopted = [row for row in rig2.log('in') if row['in'] == 'adopt'][0]
        self.assertEqual(adopted['state']['gainDb'], -6.0, 'the next owner took the raise off while the music plays')
        self.assertAlmostEqual(rig2.ep.db + rig2.flow.gain_db, raised, places=3)

    def test_restart_worker_retires_the_owner_before_it_exits(self):
        import updates
        order = []

        class Running:
            def retire(self):
                order.append('retire')
                return True
        real = O._running
        O._running = Running()
        self.addCleanup(setattr, O, '_running', real)
        with mock.patch.object(updates.time, 'sleep', lambda s: order.append('sleep')), \
                mock.patch.object(updates.subprocess, 'Popen', lambda *a, **k: order.append('helper')), \
                mock.patch.object(updates.os, '_exit', lambda code: order.append('exit')), \
                mock.patch.object(updates, 'record'):   # not into this checkout's cache/update/history.jsonl
            updates.restart_worker()
        self.assertEqual(order, ['retire', 'sleep', 'helper', 'exit'])

    def test_a_tap_during_a_retire_is_forwarded_at_once_not_parked(self):
        # A retire is not a swap in place: no new generation of the page will report, and restart_worker exits about
        # 1 s after the retire. Parked for a hello that never comes, the tap would die unanswered with the process; the
        # page that plays on takes it now and raises its gain (the fourth review of #285).
        rig = Rig(self)
        rig.lead(applied=-6.0, level=-2.0)
        self.assertFalse(rig.owner.retire(timeout=0))   # no thread here: the test pumps
        rig.pump()
        self.assertFalse(rig.flow.lead)
        rig.run_for(100)
        box = rig.command({'cmd': 'volup'})
        self.assertTrue(box.done.is_set(), 'a tap during a retire waited for a new generation that never comes')
        self.assertEqual(box.answer, (200, {'ok': True, 'volume': 'owner', 'said': 'forward'}))
        self.assertEqual(rig.bus.sent, ['volup'])
        self.assertEqual(rig.owner._parked, [])
        self.assertEqual(rig.log('cmd_parked'), [])

    def test_a_restart_whose_helper_does_not_start_gives_the_lead_back(self):
        # restart_worker retires the owner, then starts the helper; if that fails (a blocked or missing pythonw) the
        # worker runs on, and an owner that stayed retired would keep no rule: no silence clamp, no return to 50%,
        # taps that raise the gain alone.
        import updates
        order = []

        class Running:
            def retire(self):
                order.append('retire')
                return True

            def unretire(self):
                order.append('unretire')
                return True

        def blocked(*args, **kwargs):
            order.append('helper')
            raise OSError(5, 'Access is denied')
        real = O._running
        O._running = Running()
        self.addCleanup(setattr, O, '_running', real)
        with mock.patch.object(updates.time, 'sleep', lambda s: order.append('sleep')), \
                mock.patch.object(updates.subprocess, 'Popen', blocked), \
                mock.patch.object(updates.os, '_exit', lambda code: order.append('exit')), \
                mock.patch.object(updates, '_log', lambda message: None):
            with self.assertRaises(OSError):
                updates.restart_worker()
        self.assertEqual(order, ['retire', 'sleep', 'helper', 'unretire'])

    def test_unretire_leads_again_and_keeps_the_level_the_flow_set_before_the_retire(self):
        # The page's last report is older than the flow's levels: a hold that settled by quiet just before the retire
        # is not in its store. Leading again from that store would undo the lowering the listener has just made.
        rig = Rig(self, pct=70.0)
        level0 = db_of(70.0) - 3.0                      # gain -6: heard 3 dB under the level
        rig.lead(applied=-6.0, level=level0)
        for n in range(1, 4):
            rig.answer({'cmd': 'voldown', 'hold': 8, 'n': n})
            rig.pump(80)
        rig.answer({'cmd': 'volcancel', 'hold': 8})
        lowered = rig.ep.db + rig.flow.gain_db
        while rig.flow.gesture is not None:
            rig.pump(10)
        self.assertAlmostEqual(rig.flow.level_db, lowered, places=3)
        self.assertFalse(rig.owner.retire(timeout=0))   # no thread here: the test pumps
        rig.pump()
        self.assertFalse(rig.flow.lead)
        rig.run_for(1_000)
        self.assertFalse(rig.owner.unretire(timeout=0))
        rig.pump()
        self.assertTrue(rig.flow.lead, 'the owner never leads again after a restart that did not happen')
        self.assertEqual([row.get('why') for row in rig.log('lead') if row['to'] in ('follow', 'lead')][-2:],
                         ['retire', 'lead'])
        self.assertAlmostEqual(rig.flow.level_db, lowered, places=3, msg='the lead came back with the older level')
        rig.mark()
        rig.run_for(5_000)
        self.assertTrue([c for c in rig.ep_since() if c[0] == 'compare_and_set'], 'no return step after the undo')
        self.assertLessEqual(rig.ep.db + rig.flow.gain_db, lowered + F.EPS_DB)


class Restart(unittest.TestCase):
    """The first lead entry of a new owner's flow (the worker restarted: an update, a crash) under a page that played
    on (the second review of #285, worker_restart): adopt(restarted=True), with the store's windowsDb and deviceId."""

    DB0 = db_of(50.0)
    LEVEL = DB0 - 3.45                                  # the page plays -3 dB: 0.45 dB over the level

    def store(self, **kw):
        store = {'levels': {'spk': self.LEVEL}, 'gainDb': -3.0, 'windowsDb': self.DB0, 'deviceId': 'spk'}
        store.update(kw)
        return store

    def test_the_first_lead_entry_keeps_what_the_page_was_playing_until_the_next_silence(self):
        rig = Rig(self)
        rig.lead(applied=-3.0, store=self.store())
        self.assertEqual(rig.flow.gain_db, -3.0, 'the restart took the excess off while the music plays')
        adopt = next(c for c in rig.calls if c[0] == 'adopt')
        self.assertEqual(adopt[2], {'restarted': True})
        store = adopt[1][0]['store']
        self.assertEqual((store.get('windowsDb'), store.get('deviceId')), (self.DB0, 'spk'))
        for _ in range(4):                              # the page's heartbeats: nothing comes off while it sounds
            rig.run_for(500)
            rig.send_report(applied=-3.0, store=self.store())
            rig.pump()
        self.assertEqual(rig.flow.gain_db, -3.0)
        rig.send_report(applied=-3.0, sounding=False, store=self.store())
        rig.run_for(300)                                # the pause: the next tick clamps, never heard
        self.assertAlmostEqual(rig.ep.db + rig.flow.gain_db, self.LEVEL, places=3)

    def test_the_restart_counts_only_by_the_stores_windows_on_the_same_device(self):
        # Windows moved while nobody led (a raise by hand while the worker was down), or the store is another
        # device's: the lead entry clamps to the level at once, as before.
        for name, store in (('Windows moved', self.store(windowsDb=self.DB0 + 0.02)),
                            ('another device', self.store(deviceId='hp')),
                            ('no Windows dB', {k: v for k, v in self.store().items() if k != 'windowsDb'})):
            with self.subTest(name):
                rig = Rig(self)
                rig.lead(applied=-3.0, store=store)
                self.assertAlmostEqual(rig.ep.db + rig.flow.gain_db, self.LEVEL, places=3)

    def test_only_the_first_lead_entry_of_a_flow_says_restarted(self):
        # A later lead entry is this flow's own: after an older page led for longer than a swap's heard is kept, the
        # page that comes back is clamped to the level at once, even while it sounds and Windows has not moved.
        rig = Rig(self)
        rig.lead(applied=-3.0, store=self.store())
        rig.send_report(applied=-3.0, store=self.store(), protocol=1)
        rig.pump()
        self.assertFalse(rig.flow.lead)
        rig.run_for(F.SOUNDING_STALE_MS + 500, step=250)
        rig.send_report(applied=-3.0, store=self.store())
        rig.pump()
        self.assertTrue(rig.flow.lead)
        adopts = [c for c in rig.calls if c[0] == 'adopt']
        self.assertEqual([c[2] for c in adopts], [{'restarted': True}, {}])
        self.assertAlmostEqual(rig.ep.db + rig.flow.gain_db, self.LEVEL, places=3)
        # A new owner (the next restart) says it again.
        rig2 = Rig(self)
        rig2.lead(applied=-3.0, store=self.store())
        self.assertEqual([c[2] for c in rig2.calls if c[0] == 'adopt'], [{'restarted': True}])


class StoreDevice(unittest.TestCase):
    def test_another_devices_ceiling_never_becomes_this_ones_level(self):
        # The speakers' page closed; the listener plugged in headphones; a new page opens with the shared store.
        store = {'gainDb': -6.0, 'ceilingDb': -16.3, 'levels': {'spk': -16.3}, 'deviceId': 'spk'}
        rig = Rig(self, device='hp', pct=30.0)
        rig.lead(applied=-6.0, level=None, store=store)
        self.assertEqual(rig.flow.levels['spk'], -16.3)
        # The first look (the tick in the same pump): what plays is the headphones' level, not the speakers'.
        self.assertAlmostEqual(rig.flow.levels['hp'], db_of(30.0) - 6.0, places=2)
        for _ in range(5):                              # taps raise toward the headphones' level, never past it
            rig.answer({'cmd': 'volup'})
            rig.run_for(800)
        self.assertLessEqual(rig.flow.windows_db + rig.flow.gain_db, rig.flow.levels['hp'] + 0.01)
        # The store of an older page names no device: its ceiling is this device's level, as before.
        rig2 = Rig(self, device='hp')
        rig2.lead(applied=-6.0, level=None, store={'gainDb': -6.0, 'ceilingDb': -12.0})
        self.assertEqual(rig2.flow.levels['hp'], -12.0)
        # A store of this very device: its ceiling fills it.
        rig3 = Rig(self, device='hp')
        rig3.lead(applied=-6.0, level=None, store={'ceilingDb': -12.0, 'levels': {}, 'deviceId': 'hp'})
        self.assertEqual(rig3.flow.levels['hp'], -12.0)


class Timing(unittest.TestCase):
    def test_a_windows_raise_in_silence_is_clamped_in_the_same_pump(self):
        rig = Rig(self)
        rig.lead(applied=-6.0, level=db_of(50.0) - 6.0)
        rig.send_report(applied=-6.0, sounding=False)
        rig.pump(250)                                   # a tick: the next one is 250 ms away
        rig.ep.move(pct=70.0)
        rig.ep.push_volume()
        rig.pump(10)
        self.assertLessEqual(rig.flow.windows_db + rig.flow.gain_db, db_of(50.0) - 6.0 + 0.001,
                             'music resumed now would start over the level')

    def test_an_up_step_sets_windows_when_its_margin_is_over_not_at_the_next_tick(self):
        rig = Rig(self, pct=30.0)
        rig.lead(applied=-3.0, level=db_of(30.0) - 1.0)
        while not rig.flow.pending:
            rig.pump(50)
        rig.pump(250)                                   # just after a tick
        acked = rig.clock()
        rig.send_report(applied=rig.flow.gain_db)
        rig.pump()
        while not [c for c in rig.ep.calls if c[0] == 'compare_and_set']:
            rig.pump(10)
        self.assertLessEqual(rig.clock() - acked, F.ACK_MARGIN_MS + 10, 'the gain stayed down a tick longer')

    def test_a_stored_report_is_fed_with_its_position_moved_on(self):
        rig = Rig(self, active=None)
        rig.send_report(applied=-6.0, store={'levels': {'spk': -2.0}})
        rig.pump()
        rig.run_for(2_000)                              # page_bus learns of the page later (a worker restart)
        rig.mark()
        rig.bus.active = 'p1'
        rig.pump(250)
        page = [c for c in rig.since() if c[0] == 'page'][0]
        self.assertAlmostEqual(page[1][1]['pos'], MOMENT['pos'] + 2.25, places=3)


class Robustness(unittest.TestCase):
    def test_a_read_that_raises_loses_no_other_request(self):
        rig = Rig(self)
        rig.lead()
        real = rig.ep.read

        def broken():
            rig.ep.read = real
            raise RuntimeError('a bug in the adapter')
        rig.ep.read = broken
        rig.ep.push_volume()
        box = rig.command({'cmd': 'volup'}, pump=False)
        rig.pump()
        self.assertEqual(box.answer, (200, {'ok': True, 'volume': 'owner', 'said': 'raised'}))
        self.assertEqual([row['where'] for row in rig.log('error')], ['event'])

    def test_an_older_pages_set_whose_request_gave_up_is_never_made(self):
        rig = Rig(self, active=None)
        before = rig.ep.db
        rig.owner.set_wait_s = 0.05
        answer, did_set = rig.owner.legacy_set({'db': before + 0.5})      # the owner thread is busy: nobody pumps
        self.assertFalse(did_set)
        rig.pump()
        self.assertEqual(rig.legacy.calls, [], 'the set came after its request gave up')
        self.assertEqual(rig.ep.db, before)
        self.assertEqual(len(rig.log('stale_legacy_set')), 1)
        # One that is merely old (its request thread has not noticed yet) is not made either.
        box = O._Box(rig.clock() - 3_001)
        rig.owner.events.put(('legacy_set', {'db': before + 0.5}, box))
        rig.pump()
        self.assertEqual(rig.legacy.calls, [])
        self.assertEqual(box.answer[1], False)
        # A fresh one is.
        rig.owner.set_wait_s = O.SET_WAIT_S
        box = O._Box(rig.clock())
        rig.owner.events.put(('legacy_set', {'db': before + 0.5}, box))
        rig.pump()
        self.assertEqual([c[:2] for c in rig.legacy.calls], [('db', before + 0.5)])

    def threaded(self, active='p1'):
        """A running owner thread on a FakeEndpoint (built on that thread) and the old setters."""
        built = []

        def build(events):
            built.append(FakeEndpoint(events))
            return built[0]
        legacy = FakeLegacy(lambda: built[0])
        owner = O.Owner(_temporary(self), endpoint_factory=build, bus=FakeBus(active), record=Recorder(),
                        legacy=legacy)
        owner.start()
        self.addCleanup(owner.stop)
        deadline = time.monotonic() + 2
        while not built and time.monotonic() < deadline:
            time.sleep(0.01)
        return owner, built[0], legacy

    def test_a_tap_the_owner_began_is_never_answered_busy(self):
        # The request gives up after cmd_wait_s; here the owner thread has begun the tap by then and its Windows set
        # is slow. The answer must say what happened: "busy" with Windows raised would show the keys a false label.
        owner, ep, _ = self.threaded()
        owner.page_report(report(applied=0.0, store={'levels': {'spk': db_of(50.0) + 3.0}}))
        deadline = time.monotonic() + 2
        while not owner.snapshot()['lead'] and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(owner.snapshot()['lead'])

        def slow(endpoint, basis, target):
            time.sleep(1.8)                             # longer than the request's wait and a short grace after it
            endpoint.move(db=round(target, 3))
            return ('moved',) + endpoint.now()
        ep.sets = [slow]
        owner.cmd_wait_s = 0.15
        before = ep.db
        status, answer = owner.command({'cmd': 'volup'})
        self.assertGreater(ep.db, before + 0.5, 'the tap did not raise Windows')
        self.assertEqual((status, answer.get('said')), (200, 'raised'))
        # An owner thread that is still at it past the bound for a hung thread: never "busy" for a begun command.
        def stuck(endpoint, basis, target):
            time.sleep(0.5)
            return ('moved',) + endpoint.now()
        ep.sets = [stuck]
        owner.claimed_wait_s = 0.1
        status, answer = owner.command({'cmd': 'volup'})
        self.assertEqual((status, answer.get('begun')), (504, True))

    def test_an_older_pages_set_the_owner_began_says_it_set(self):
        # The same for an older page's POST /api/volume: told "not set", that page gives its gain back while Windows
        # moved by the step, and the music jumps.
        owner, ep, legacy = self.threaded(active=None)
        real = legacy.set_system_volume_db

        def slow(db):
            time.sleep(1.8)                             # longer than the request's wait and a short grace after it
            real(db)
        legacy.set_system_volume_db = slow
        owner.set_wait_s = 0.15
        target = ep.db + 1.0
        answer, did_set = owner.legacy_set({'db': target})
        self.assertAlmostEqual(ep.db, target, places=3)
        self.assertTrue(did_set, 'the set happened but the older page was told it did not')
        self.assertAlmostEqual(answer['db'], target, places=3)

    def test_a_command_nobody_began_is_answered_busy_and_never_carried_out(self):
        owner, ep, _ = self.threaded()
        gate = threading.Event()
        real = ep.read

        def stuck():
            gate.wait(2)
            return real()
        ep.read = stuck
        ep.push_volume()                                # the owner thread is now in a long read
        owner.cmd_wait_s, owner.claimed_wait_s = 0.1, 0.1
        status, answer = owner.command({'cmd': 'voldown', 'hold': 9, 'n': 0})
        self.assertEqual((status, answer['error']), (503, 'volume owner busy'))
        before = ep.pct
        gate.set()
        time.sleep(0.3)
        self.assertEqual(ep.pct, before, 'a command answered busy was carried out later')

    def test_the_log_goes_on_while_a_reader_holds_it(self):
        rig = Rig(self)
        rig.owner.log_max_bytes = 2_000

        def held(*args):
            raise PermissionError('another process holds the file')
        real = O.os.replace
        O.os.replace = held
        self.addCleanup(setattr, O.os, 'replace', real)
        for n in range(60):
            rig.owner._log('error', repr=f'line {n} ' + 'x' * 100)
        text = rig.owner.log_path.read_text(encoding='utf-8')
        self.assertIn('line 59 ', text.splitlines()[-1])
        self.assertLessEqual(rig.owner.log_path.stat().st_size, 2 * 2_000)
        self.assertFalse(rig.owner.log_path.with_name('volume.log.1').exists())


def _temporary(test):
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    return Path(folder.name)


def _lines(owner):
    try:
        return [json.loads(line) for line in owner.log_path.read_text(encoding='utf-8').splitlines()]
    except FileNotFoundError:
        return []


class Parsing(unittest.TestCase):
    GOOD = {'pid': 'p1', 'gen': 'g1', 'protocol': 2, 'sounding': True, 'appliedGainDb': -6.0,
            'moment': {'videoId': 'a', 'queue_id': 3, 'pos': 1.5, 'at': 5.0, 'playing': True}, 'store': None}

    def test_parse_report_refuses_bad_types_and_cleans_the_store(self):
        self.assertEqual(O.parse_report(self.GOOD)['moment']['videoId'], 'a')
        bad = {'pid': ['', 'a b', 'x' * 81, 7, None], 'gen': ['', 'g/1', 'x' * 41, 1], 'protocol': [True, 2.0, '2', None],
               'leaving': ['yes', 1], 'sounding': [None, 1, 'true'], 'appliedGainDb': [True, float('nan'),
                                                                                        float('inf'), '-6'],
               'moment': [[], 'a', 5, {'videoId': 5}, {'videoId': 'a', 'pos': -1},
                          {'videoId': 'a', 'pos': float('nan')}, {'videoId': 'a', 'playing': 'yes'},
                          {'videoId': 'a', 'queue_id': 1.5}, {'videoId': 'x' * 201}, {'videoId': 'a', 'at': True}]}
        for key, values in bad.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    with self.assertRaises(O.BadRequest):
                        O.parse_report(dict(self.GOOD, **{key: value}))
        with self.assertRaises(O.BadRequest):
            O.parse_report([])
        store = {'gainDb': -6, 'ceilingDb': float('nan'), 'levels': {'a': -10, 'b': 'x', 'c': float('inf'),
                                                                     **{f'd{i}': -1 for i in range(100)}},
                 'raiseTimes': [1, 'x', 2.5, float('nan')] + list(range(2000)), 'lastDrainAt': True,
                 'windowsDb': -10.5, 'deviceId': 7, 'junk': 1}
        clean = O.parse_report(dict(self.GOOD, store=store))['store']
        self.assertEqual(clean['gainDb'], -6.0)
        self.assertNotIn('ceilingDb', clean)
        self.assertNotIn('lastDrainAt', clean)
        self.assertNotIn('deviceId', clean)
        self.assertNotIn('junk', clean)
        self.assertEqual(len(clean['levels']), 64)
        self.assertEqual(clean['levels']['a'], -10.0)
        self.assertNotIn('b', clean['levels'])
        self.assertEqual(len(clean['raiseTimes']), 1000)
        self.assertEqual(clean['raiseTimes'][-1], 1999.0)
        self.assertIsNone(O.parse_report(dict(self.GOOD, store='junk'))['store'])

    def test_parse_command(self):
        self.assertEqual(O.parse_command({'cmd': 'volup', 'hold': 'x'}), {'cmd': 'volup'})
        self.assertEqual(O.parse_command({'cmd': 'voldown', 'hold': 5, 'n': 2}), {'cmd': 'voldown', 'hold': 5, 'n': 2})
        self.assertEqual(O.parse_command({'cmd': 'voldown', 'hold': 'k-1.2'}), {'cmd': 'voldown', 'hold': 'k-1.2',
                                                                                 'n': None})
        self.assertEqual(O.parse_command({'cmd': 'volcancel', 'hold': 0}), {'cmd': 'volcancel', 'hold': 0})
        for body in ({'cmd': 'voldown'}, {'cmd': 'voldown', 'hold': True}, {'cmd': 'voldown', 'hold': -1},
                     {'cmd': 'voldown', 'hold': 2 ** 63}, {'cmd': 'voldown', 'hold': 1.5},
                     {'cmd': 'voldown', 'hold': 'a b'}, {'cmd': 'voldown', 'hold': 'x' * 41},
                     {'cmd': 'voldown', 'hold': 1, 'n': -1}, {'cmd': 'voldown', 'hold': 1, 'n': True},
                     {'cmd': 'volcancel'}, {'cmd': 'volcancel', 'hold': None}, {'cmd': 'next'}, []):
            with self.subTest(body=body):
                with self.assertRaises(O.BadRequest):
                    O.parse_command(body)


if __name__ == '__main__':
    unittest.main()
