"""The keys (desktop/windows/hotkeys/keys.py, #286) against the volume owner (volume/owner.py, #285), end to end.

Each answer the owner can give a volume command is made by a real Owner on the fakes of owner_fakes.py and fed to the
real key logic (keys.Keys), which must do what dev/SPEC.md section 10 says: the corner label for a tap's `said`, no
label for an error that says nothing about the music, and a hold that the keys lower themselves only when the answer
lacks "volume": "owner". The hold itself runs from the keys' commands to the owner's Windows sets, on one clock.
"""

import itertools
import threading
import time
import unittest

from desktop.windows.hotkeys import keys as K
from tests.volume.owner_fakes import Rig, db_of
from volume import flow as F
from volume import owner as O

VOL = K.DEFAULTS[0]                   # the volume key (left Ctrl)


class Keys:
    """keys.Keys with a fake corner label, a fake Windows volume and a fake real keyboard. Its commands go to
    `answer(body)`, whose dict is what keys.post() returns: the answer's body, whatever its HTTP status."""

    def __init__(self, answer, volume=50, hold_ids=None, pump=None):
        self.answer, self.pump = answer, pump or (lambda ms: None)
        self.level, self.sets, self.shown, self.bodies, self.real = volume, [], [], [], set()
        self.k = K.Keys(K.DEFAULTS, send=self.send, volume=lambda: self.level, set_volume=self.set_volume,
                        show=lambda text, fraction: self.shown.append(text), hide=lambda: self.shown.append(None),
                        save=lambda keys: None, held=self.real.__contains__, hold_ids=hold_ids,
                        log=lambda line: None)
        self.now = 0

    def send(self, body, reply=None):
        self.bodies.append(body)
        outcome = self.answer(body)
        if reply is not None:
            reply(outcome)

    def set_volume(self, level):
        self.sets.append(level)
        self.level = level

    def run(self, ms, step=5):
        for _ in range(ms // step):
            self.now += step
            self.pump(step)
            self.k.tick(self.now)

    def press(self, hold=40):
        self.real.add(VOL)
        self.k.key_down(VOL, self.now)
        self.run(hold)
        self.real.discard(VOL)
        self.k.key_up(VOL, self.now)

    def label_of(self, answer):
        """The label one tap shows for `answer`, or None."""
        self.answer = lambda body: answer
        self.press()
        self.run(100)
        return next((text for text in self.shown if text), None)


def owner_answer(rig, body):
    status, answer = rig.answer(body)
    return answer


class TapAnswers(unittest.TestCase):
    """Every answer the owner gives a volup has its label (dev/SPEC.md section 10, keys.SAID)."""

    def tap(self, rig, prepare=None):
        if prepare:
            prepare(rig)
        status, answer = rig.answer({'cmd': 'volup'})
        return status, answer, Keys(None).label_of(answer)

    def test_every_said_of_a_tap_has_its_label(self):
        def leading(**kw):
            rig = Rig(self)
            rig.lead(**kw)
            return rig

        def failed_set(rig):
            rig.ep.sets = [('failed', 'setting the volume failed: scripted')]
        no_level = Rig(self)
        no_level.send_report(applied=0.0, store=None)      # no level known yet: the report and the tap in one batch
        cases = [
            ('raised', leading(), None, K.LOUDER),
            ('silent', leading(sounding=False), None, K.NO_MUSIC),
            ('no_level', no_level, None, K.AT_LEVEL),
            ('no_room', leading(applied=0.0, level=-2.0), failed_set, K.NO_ROOM),
            ('windows_unknown', self.no_endpoint(), None, None),
            ('forward', Rig(self), None, K.LOUDER),
        ]
        for said, rig, prepare, label in cases:
            with self.subTest(said):
                status, answer, shown = self.tap(rig, prepare)
                self.assertEqual((status, answer), (200, {'ok': True, 'volume': 'owner', 'said': said}))
                self.assertEqual(shown, label)
        # at_level comes only from an older worker now: at the level the volume module raises the level itself (#354).
        self.assertEqual(set(K.SAID) | {'forward'}, {said for said, *_ in cases} | {'at_level'})

    def no_endpoint(self):
        """An owner whose Endpoint failed to build (the audio service not up yet; it tries again every 30 s), leading
        a page that sounds."""
        def no_endpoint(events):
            raise OSError('the audio service is away')
        rig = Rig(self, factory=no_endpoint)
        rig.send_report(applied=-6.0, sounding=True, store={'levels': {'spk': -2.0}, 'ceilingDb': -2.0})
        rig.pump()
        return rig

    def test_a_tap_while_the_owner_cannot_read_windows_shows_no_label(self):
        # Not «Музыка не играет» while the music plays (the review of the keys' join): with no Endpoint, and after a
        # failed read until the reacquire (REACQUIRE_MS) reads Windows again.
        failed_read = Rig(self)
        failed_read.lead(applied=-6.0, level=-2.0)
        failed_read.ep.reads = [None]
        failed_read.ep.push_volume()
        failed_read.pump(10)
        for name, rig in {'no Endpoint': self.no_endpoint(), 'failed read': failed_read}.items():
            with self.subTest(name):
                self.assertEqual((rig.flow.lead, rig.flow.sounding, rig.flow.windows_db), (True, True, None))
                gain = rig.flow.gain_db
                status, answer, shown = self.tap(rig)
                self.assertEqual((status, answer), (200, {'ok': True, 'volume': 'owner', 'said': 'windows_unknown'}))
                self.assertIsNone(shown)
                self.assertEqual(rig.flow.gain_db, gain, 'nothing raised')
        failed_read.pump(O.REACQUIRE_MS + 100)
        self.assertIsNotNone(failed_read.flow.windows_db)
        self.assertEqual(self.tap(failed_read)[1]['said'], 'raised')

    def test_no_page_open_says_no_music(self):
        rig = Rig(self, active=None)
        status, answer, shown = self.tap(rig)
        self.assertEqual((status, answer), (409, {'error': K.NO_PAGE, 'volume': 'owner'}))
        self.assertEqual(shown, K.NO_MUSIC)

    def test_an_error_that_says_nothing_about_the_music_shows_no_label(self):
        # 503: the owner thread did not begin the tap within CMD_WAIT_S, so nothing was raised.
        rig = Rig(self)
        rig.lead()
        rig.owner.cmd_wait_s = 0.05
        busy = rig.owner.command({'cmd': 'volup'})           # nobody pumps: the request thread gives up
        # 503 too for a tap the owner thread takes up only after the request's wait.
        box = rig.command({'cmd': 'volup'}, pump=False)
        rig.pump(int(rig.owner.cmd_wait_s * 1000) + 10)
        stale = box.answer
        # 500: the flow failed on the tap.
        failing = Rig(self)
        failing.lead()
        failing.owner.flow.__dict__['_fail']['key_up'] = 1
        failed = failing.answer({'cmd': 'volup'})
        # 504: the owner thread began the tap and is still at it after CLAIMED_WAIT_S (it hangs).
        hung = Rig(self)
        hung.owner.cmd_wait_s, hung.owner.claimed_wait_s = 0.5, 0.05
        result = []
        thread = threading.Thread(target=lambda: result.append(hung.owner.command({'cmd': 'volup'})))
        thread.start()
        while True:
            item = hung.owner.events.get(timeout=2)
            if item[0] == 'cmd':
                item[2].claim()
                break
        thread.join(3)
        cases = {'busy': (busy, 503), 'stale': (stale, 503), 'failed': (failed, 500), 'hung': (result[0], 504)}
        for name, ((status, answer), wanted) in cases.items():
            with self.subTest(name):
                self.assertEqual(status, wanted)
                self.assertEqual(answer['volume'], 'owner')
                self.assertNotIn('ok', answer)
                self.assertIsNone(Keys(None).label_of(answer), answer)
        self.assertTrue(result[0][1]['begun'])


class HoldAnswers(unittest.TestCase):
    """The keys lower Windows themselves only for a hold that the owner does not take."""

    def hold(self, answer, ms=800):
        keys = Keys(lambda body: answer)
        keys.press(hold=ms)
        return keys

    def test_lowering_and_ended_leave_the_hold_to_the_owner(self):
        rig = Rig(self)
        rig.lead()
        lowering = owner_answer(rig, {'cmd': 'voldown', 'hold': 7, 'n': 1})
        owner_answer(rig, {'cmd': 'volcancel', 'hold': 7})
        ended = owner_answer(rig, {'cmd': 'voldown', 'hold': 7, 'n': 2})
        self.assertEqual(lowering, {'ok': True, 'volume': 'owner', 'said': 'lowering'})
        self.assertEqual(ended, {'ok': True, 'volume': 'owner', 'said': 'ended'})
        for answer in (lowering, ended):
            with self.subTest(answer['said']):
                keys = self.hold(answer)
                self.assertEqual((keys.sets, keys.level), ([], 50))
                self.assertGreater(len([b for b in keys.bodies if b['cmd'] == 'voldown']), 3)
                self.assertEqual(keys.bodies[-1]['cmd'], 'volcancel')

    def test_an_owner_without_the_windows_volume_hands_the_hold_to_the_keys(self):
        def no_endpoint(events):
            raise OSError('the audio service is away')
        rig = Rig(self, factory=no_endpoint)
        answer = owner_answer(rig, {'cmd': 'voldown', 'hold': 3, 'n': 1})
        self.assertEqual(answer, {'ok': True, 'said': 'no_system_volume'})
        keys = self.hold(answer, ms=650)
        self.assertEqual(keys.sets[:2], [48, 46])
        self.assertLess(keys.level, 50)

    def test_a_busy_owner_keeps_the_hold(self):
        rig = Rig(self)
        rig.owner.cmd_wait_s = 0.05
        status, answer = rig.owner.command({'cmd': 'voldown', 'hold': 4, 'n': 1})     # nobody pumps
        self.assertEqual((status, answer), (503, {'error': 'volume owner busy', 'volume': 'owner'}))
        keys = self.hold(answer)
        self.assertEqual(keys.sets, [], 'a busy owner made the keys a second writer')


class OneClock(unittest.TestCase):
    """The keys' commands straight to the owner, the two on one clock."""

    def connected(self, **lead):
        rig = Rig(self)
        rig.lead(**lead)
        keys = Keys(lambda body: owner_answer(rig, body), pump=rig.pump)
        return rig, keys

    def test_a_tap_raises_in_the_owner_and_says_so(self):
        rig, keys = self.connected(applied=-6.0, level=-2.0)
        before = rig.flow.gain_db
        keys.press()
        keys.run(100)
        self.assertEqual(keys.bodies, [{'cmd': 'volup'}])
        self.assertGreater(rig.flow.gain_db, before)
        self.assertEqual([text for text in keys.shown if text], [K.LOUDER])
        self.assertEqual(keys.sets, [])

    def test_a_hold_lowers_windows_through_the_owner_alone(self):
        rig, keys = self.connected()
        keys.real.add(VOL)
        keys.k.key_down(VOL, keys.now)
        keys.run(K.LOWER_AFTER_MS - 5)
        self.assertEqual((keys.bodies, rig.ep.pct), ([], 50.0), 'lowered before the hold began')
        keys.run(505)
        keys.real.discard(VOL)
        keys.k.key_up(VOL, keys.now)
        downs = [b for b in keys.bodies if b['cmd'] == 'voldown']
        self.assertEqual([b['n'] for b in downs], list(range(1, len(downs) + 1)))
        self.assertEqual(len({b['hold'] for b in keys.bodies}), 1)
        self.assertEqual(keys.bodies[-1], {'cmd': 'volcancel', 'hold': downs[0]['hold']})
        self.assertEqual(keys.sets, [], 'the keys set Windows themselves although the owner took the hold')
        # One step of HOLD_STEP_PCT per voldown, LOWER_EVERY_MS apart: what the keys alone did before.
        self.assertAlmostEqual(rig.ep.pct, 50.0 - F.HOLD_STEP_PCT * len(downs), delta=F.HOLD_STEP_PCT)
        self.assertIsNone(rig.flow.hold)
        lowered = rig.ep.pct
        keys.run(1000)
        self.assertEqual(rig.ep.pct, lowered, 'the hold went on after the key was let go')
        self.assertEqual(keys.shown, [K.QUIETER, None])

    def test_a_tap_ends_a_hold_whose_volcancel_it_overtook(self):
        rig, keys = self.connected()
        hold = int(time.time() * 1000)
        owner_answer(rig, {'cmd': 'voldown', 'hold': hold, 'n': 1})
        self.assertIsNotNone(rig.flow.hold)
        keys.press()                                        # its volup comes before the hold's volcancel
        self.assertIsNone(rig.flow.hold)
        # The voldown took Windows down one step; the volcancel says so even after the tap ended the hold (#340).
        self.assertEqual(owner_answer(rig, {'cmd': 'volcancel', 'hold': hold}), {'ok': True, 'volume': 'owner', 'steps': 1})
        self.assertEqual(owner_answer(rig, {'cmd': 'voldown', 'hold': hold, 'n': 2})['said'], 'ended')

    def test_wall_clock_hold_ids_are_compared_by_equality_only(self):
        # Each keys process starts its ids from the wall clock in ms, which can step back: a newer process may send
        # a smaller id than an ended one, and the owner must take it as a new hold.
        rig, _ = self.connected()
        start = int(time.time() * 1000)
        old = Keys(lambda body: owner_answer(rig, body), hold_ids=itertools.count(start), pump=rig.pump)
        old.press(hold=600)
        new = Keys(lambda body: owner_answer(rig, body), hold_ids=itertools.count(start - 60_000), pump=rig.pump)
        before = rig.ep.pct
        new.real.add(VOL)
        new.k.key_down(VOL, new.now)
        new.run(600)
        self.assertEqual(new.bodies[0], {'cmd': 'voldown', 'hold': start - 60_000, 'n': 1})
        self.assertEqual(O.parse_command(new.bodies[0])['hold'], start - 60_000)
        self.assertLess(rig.ep.pct, before, 'a hold with a smaller id than an ended one was ignored')


class Timing(unittest.TestCase):
    def test_the_keys_wait_longer_than_a_busy_and_shorter_than_a_hung_owner(self):
        # A busy (the owner thread never began the tap) reaches the keys within their wait, and says no label; a tap
        # the owner thread began is never answered busy, and one it is still at gets no answer from the keys' side
        # (dev/volume-flow.md).
        self.assertLess(O.CMD_WAIT_S, K.ANSWER_S)
        self.assertLess(K.ANSWER_S, O.CLAIMED_WAIT_S)

    def test_the_keys_repeat_a_hold_within_the_owners_lease(self):
        self.assertEqual((K.LOWER_EVERY_MS, K.LOWER_STEP), (F.HOLD_EVERY_MS, F.HOLD_STEP_PCT))
        self.assertLess(K.LOWER_EVERY_MS, F.HOLD_LEASE_MS)
        self.assertEqual(K.LOWER_AFTER_MS, 500)            # the owner 2026-12-30 (R6 of volume/flow.py)
        # The keys tick on a 30 ms Windows timer (keys.run, SetTimer), which Windows rounds up to its own 15.6 ms
        # clock, and send a voldown on the first tick at least LOWER_EVERY_MS after the last: every third tick, so
        # about every 90 ms (91 ms measured by the keys' join review, the runner's job log 80-104 ms), as the docs say.
        # That is still well inside the owner's lease, so a hold never lapses between two repeats.
        for tick in (30, 31.25):
            gap = -(-K.LOWER_EVERY_MS // tick) * tick
            self.assertLess(gap, F.HOLD_LEASE_MS, tick)
            self.assertTrue(85 <= gap <= 95, (tick, gap))


if __name__ == '__main__':
    unittest.main()
