"""The keys (desktop/windows/hotkeys/keys.py, #286) against the volume owner (volume/owner.py, #285), end to end.

Each answer the owner can give a volume command is made by a real Owner on the fakes of owner_fakes.py and fed to the
real key logic (keys.Keys), which must do what dev/SPEC.md section 10 says: the corner label for a tap's `said`, and
no label for an error that says nothing about the music. Since #443 the volume key only adds: a long press sends
nothing and sets nothing, whatever the owner would answer. The owner still takes an older keys.py's hold commands.
"""

import threading
import time
import unittest

from desktop.windows.hotkeys import keys as K
from tests.volume.owner_fakes import Rig, db_of
from volume import flow as F
from volume import owner as O

VOL = K.DEFAULTS[0]                   # the volume key (left Ctrl)


class Keys:
    """keys.Keys with a fake corner label and a fake real keyboard. Its commands go to `answer(body)`, whose dict is
    what keys.post() returns: the answer's body, whatever its HTTP status."""

    def __init__(self, answer, pump=None):
        self.answer, self.pump = answer, pump or (lambda ms: None)
        self.shown, self.bodies, self.real = [], [], set()
        self.k = K.Keys(K.DEFAULTS, send=self.send,
                        show=lambda text, fraction: self.shown.append(text), hide=lambda: self.shown.append(None),
                        save=lambda keys: None, held=self.real.__contains__, log=lambda line: None)
        self.now = 0

    def send(self, body, reply=None):
        self.bodies.append(body)
        outcome = self.answer(body)
        if reply is not None:
            reply(outcome)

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


class LongPress(unittest.TestCase):
    """The volume key only adds (the owner 2026-12-31, #443): a press of TAP_MAX_MS or longer does nothing."""

    def test_a_long_press_sends_nothing_whatever_the_owner_would_answer(self):
        answers = ({'ok': True, 'volume': 'owner', 'said': 'lowering'}, {'ok': True, 'said': 'no_system_volume'},
                   {'error': 'volume owner busy', 'volume': 'owner'}, K.REFUSED, None)
        for answer in answers:
            for ms in (K.TAP_MAX_MS, K.TAP_MAX_MS + 5, 3000):
                with self.subTest(answer=answer, ms=ms):
                    keys = Keys(lambda body: answer)
                    keys.press(hold=ms)
                    keys.run(1000)
                    self.assertEqual(keys.bodies, [])
                    self.assertEqual([text for text in keys.shown if text], [])

    def test_a_press_just_under_the_limit_is_still_a_tap(self):
        keys = Keys(lambda body: {'ok': True, 'volume': 'owner', 'said': 'raised'})
        keys.press(hold=K.TAP_MAX_MS - 10)
        keys.run(100)
        self.assertEqual(keys.bodies, [{'cmd': 'volup'}])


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

    def test_a_long_press_leaves_windows_and_the_gain_as_they_were(self):
        rig, keys = self.connected(applied=-6.0, level=-2.0)
        before = (rig.ep.pct, rig.flow.gain_db, rig.flow.level_db)
        keys.press(hold=1500)
        keys.run(1000)
        self.assertEqual(keys.bodies, [])
        self.assertEqual((rig.ep.pct, rig.flow.gain_db, rig.flow.level_db), before)
        self.assertIsNone(rig.flow.hold)

    def test_a_tap_ends_a_hold_whose_volcancel_it_overtook(self):
        # The hold comes from an older keys.py (before #443), which still lowers on a hold.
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
        # An older keys.py (before #443) starts its hold ids from the wall clock in ms, which can step back: a newer
        # process may send a smaller id than an ended one, and the owner must take it as a new hold.
        rig, _ = self.connected()
        start = int(time.time() * 1000)
        owner_answer(rig, {'cmd': 'voldown', 'hold': start, 'n': 1})
        owner_answer(rig, {'cmd': 'volcancel', 'hold': start})
        rig.pump(500)
        before = rig.ep.pct
        answer = owner_answer(rig, {'cmd': 'voldown', 'hold': start - 60_000, 'n': 1})
        rig.pump(200)
        self.assertEqual(answer['said'], 'lowering')
        self.assertEqual(O.parse_command({'cmd': 'voldown', 'hold': start - 60_000, 'n': 1})['hold'], start - 60_000)
        self.assertLess(rig.ep.pct, before, 'a hold with a smaller id than an ended one was ignored')


class Timing(unittest.TestCase):
    def test_the_keys_wait_longer_than_a_busy_and_shorter_than_a_hung_owner(self):
        # A busy (the owner thread never began the tap) reaches the keys within their wait, and says no label; a tap
        # the owner thread began is never answered busy, and one it is still at gets no answer from the keys' side
        # (dev/volume-flow.md).
        self.assertLess(O.CMD_WAIT_S, K.ANSWER_S)
        self.assertLess(K.ANSWER_S, O.CLAIMED_WAIT_S)

    def test_a_tap_is_a_press_under_half_a_second(self):
        self.assertEqual(K.TAP_MAX_MS, 500)                 # the owner 2026-12-30, the hold's old start (#443)


if __name__ == '__main__':
    unittest.main()
