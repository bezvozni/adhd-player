"""The volume rules (volume/flow.py): one pinned example per rule and edge case (issue #282, rules R1-R10).

Every expected value is exact, or computed here from the rule's own formula. Times are integer milliseconds after T0.
The flow is driven by hand, as its owner would drive it; `Rig` is a fake owner for the walks that take many steps.
"""

import dataclasses
import math
import unittest

from volume import flow as F

T0 = 1_000_000
MOMENT = {'videoId': 'track-a', 'queue_id': 7, 'pos': 12.5, 'at': 0, 'playing': True}


def db_of(pct):
    """The fake endpoint's taper, the one of draft PR #276: 100% is 0 dB, 50% about -10.33 dB."""
    return 34.32 * math.log10(pct / 100) if pct > 0 else -96.0


def pct_of(db):
    return max(0.0, min(100.0, 100 * 10 ** (db / 34.32)))


def plain(actions):
    """The actions without the logs, which are for diagnosis only."""
    return [action for action in actions if not isinstance(action, F.Log)]


def of(kind, actions):
    return [action for action in actions if isinstance(action, kind)]


def moment_at(ms_after_t0, base=MOMENT):
    return {**base, 'pos': round(base['pos'] + ms_after_t0 / 1000, 3)}


def leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0, inc=0.0, raises=(), sounding=True, muted=False, levels=None):
    """A flow that leads from T0: the device is known, the page has reported, then it adopted a v2 store."""
    flow = F.Flow(T0)
    flow.device('spk', db, pct, muted, inc, T0)
    flow.page(sounding, dict(MOMENT), gain, True, T0)
    if levels is None:
        levels = {} if level is None else {'spk': level}
    flow.adopt({'appliedGainDb': gain, 'store': {'levels': levels, 'raiseTimes': list(raises), 'lastDrainAt': T0}}, T0)
    return flow


def report(flow, now, routed=True):
    """The page reports that it sounds and plays the published gain."""
    return flow.page(True, dict(MOMENT), flow.gain_db, routed, now)


def whole_percent(db):
    """An endpoint that rounds every set to a whole percent and reports no increment."""
    pct = float(round(pct_of(db)))
    return db_of(pct), pct


def phase(flow):
    """The pending step's phase, None when nothing is pending (so a missing step fails an assertion, not a lookup)."""
    return flow.pending['phase'] if flow.pending else None


def logs(event, actions):
    return [action.fields for action in actions if isinstance(action, F.Log) and action.event == event]


def tap_up(heard, level):
    """R5 as the design writes it: a third of what is left up to the level, on a linear scale."""
    r = 10 ** ((heard - level) / 20)
    return min(level - heard, level + 20 * math.log10(r + (1 - r) / 3) - heard)


def tap_step(heard, top):
    """R5 (#354): a tap's raise toward top: the third, or all of it when that third is under TAP_MIN_DB."""
    third = tap_up(heard, top)
    return top - heard if third < F.TAP_MIN_DB else third


def perform(flow, actions, now):
    """Performs each Windows set exactly where it asks ('moved'), and what its result asks in turn."""
    for action in actions:
        if isinstance(action, F.SetWindows):
            perform(flow, flow.set_result(action, 'moved', action.target_db, pct_of(action.target_db), now), now)
        elif isinstance(action, F.SetWindowsPct):
            perform(flow, flow.set_result(action, 'moved', db_of(action.target_pct), action.target_pct, now), now)


def play_on(flow, now, until, sounding=True):
    """Ticks every 250 ms until `until`, performing each set; the page reports after each tick while it sounds."""
    while now < until:
        now += 250
        perform(flow, flow.tick(now), now)
        if sounding:
            report(flow, now)
    return now


def older_excess(pct, raises=3):
    """Three hand raises of 0.45 dB while the music sounds, each too small to set the level and each settled: heard
    sits 1.306 dB over the level with no gesture open, and the return may have moved Windows meanwhile (the probes of
    the seventh review of #282). With one raise, 0.45 dB. Returns the flow and the time."""
    flow = leading(gain=-6.0, level=db_of(pct) - 6.0, db=db_of(pct), pct=pct)
    now = T0
    for _ in range(raises):
        now += 100
        raised = pct_of(flow.windows_db + 0.45)
        perform(flow, flow.reading(db_of(raised), raised, False, now), now)
        now = play_on(flow, now, now + 4_500)
    assert flow.gesture is None and flow.level_db == db_of(pct) - 6.0
    excess = {1: 0.45, 3: 1.306}[raises]
    assert abs(flow.heard_db - flow.level_db - excess) < 1e-3, flow.heard_db - flow.level_db
    return flow, now


def next_step(flow, now, kind):
    """Ticks (the page reporting) until the return asks for a step of this kind; returns it and the time."""
    while True:
        now += 250
        actions = flow.tick(now)
        report(flow, now)
        steps = [action for action in actions if isinstance(action, F.SetWindows) and action.kind == kind]
        if steps:
            return steps[0], now
        perform(flow, actions, now)


class Rig:
    """A fake owner: performs the actions in list order on an exact endpoint (the taper above) and a page that plays
    every published gain at once. It records what the listener hears whenever Windows or the played gain changes."""

    def __init__(self, flow, now=T0, land=None):
        self.flow, self.now, self.done = flow, now, []
        self.land = land or (lambda db: (db, pct_of(db)))
        self.played = flow.gain_db
        self.heard = [flow.heard_db]

    def perform(self, actions):
        for action in actions:
            self.done.append(action)
            if isinstance(action, F.SetWindows):
                db, pct = self.land(action.target_db)
                self.heard.append(db + self.played)
                self.perform(self.flow.set_result(action, 'moved', db, pct, self.now))
            elif isinstance(action, F.Publish) and self.flow.lead:
                self.played = self.flow.gain_db
                self.heard.append(self.flow.windows_db + self.played)
                self.perform(self.flow.page(True, dict(MOMENT), self.played, True, self.now))

    def run(self, until, every=250):
        while self.now < until:
            self.now += every
            self.perform(self.flow.tick(self.now))

    def drains(self):
        return sum(1 for action in self.done if isinstance(action, F.Log) and action.event == 'drain')


class Drain(unittest.TestCase):
    """R2: one inaudible step per interval, only while the listener can hear it and answer it."""

    def test_one_step_at_ten_seconds_not_before(self):
        flow = leading()
        self.assertEqual(plain(flow.tick(T0 + 9_999)), [])
        self.assertEqual(flow.gain_db, -6.0)
        self.assertEqual(plain(flow.tick(T0 + 10_000)), [F.Publish()])
        self.assertEqual(flow.gain_db, -6.0 + 20 * math.log10(0.995))
        self.assertEqual(flow.last_drain_at, T0 + 10_000)
        self.assertAlmostEqual(F.DRAIN_DB, -0.04354, places=5)

    def test_each_raise_in_the_last_ten_minutes_adds_ten_seconds(self):
        flow = leading(raises=(T0 - 1_000, T0 - 2_000, T0 - 3_000))
        report(flow, T0 + 30_000)
        flow.tick(T0 + 39_999)
        self.assertEqual(flow.gain_db, -6.0)
        flow.tick(T0 + 40_000)
        self.assertEqual(flow.gain_db, -6.0 + F.DRAIN_DB)

    def test_the_interval_is_capped_at_two_minutes(self):
        flow = leading(raises=[T0 - i for i in range(30)])
        report(flow, T0 + 110_000)
        flow.tick(T0 + 119_999)
        self.assertEqual(flow.gain_db, -6.0)
        flow.tick(T0 + 120_000)
        self.assertEqual(flow.gain_db, -6.0 + F.DRAIN_DB)

    def test_raises_older_than_ten_minutes_stop_counting(self):
        flow = leading(raises=(T0 - 590_000,))       # 600 000 ms old at T0 + 10 000: no longer counts
        flow.tick(T0 + 10_000)
        self.assertEqual(flow.gain_db, -6.0 + F.DRAIN_DB)
        self.assertEqual(flow.raise_times, [])
        flow = leading(raises=(T0 - 589_999,))       # 599 999 ms old: still counts, so the interval is 20 s
        flow.tick(T0 + 10_000)
        self.assertEqual(flow.gain_db, -6.0)
        self.assertEqual(flow.raise_times, [T0 - 589_999])

    def test_the_floor_is_minus_40_db(self):
        flow = leading(gain=-39.98, level=-49.98)
        flow.tick(T0 + 10_000)
        self.assertEqual(flow.gain_db, -40.0)
        report(flow, T0 + 15_000)
        flow.tick(T0 + 20_000)
        self.assertEqual(flow.gain_db, -40.0)
        self.assertEqual(flow.last_drain_at, T0 + 20_000)

    def test_no_drain_while_silent_muted_below_two_percent_or_unknown(self):
        unknown = leading()
        unknown.reading(None, None, False, T0 + 1)
        cases = {'paused': leading(sounding=False), 'muted': leading(muted=True),
                 'below 2%': leading(db=-60.0, pct=1.9, level=-66.0), 'unknown': unknown}
        for name, flow in cases.items():
            with self.subTest(name):
                self.assertFalse(flow.audible)
                flow.tick(T0 + 10_000)
                self.assertEqual(flow.gain_db, -6.0)
                self.assertEqual(flow.last_drain_at, T0)


class Settle(unittest.TestCase):
    """R3: a gesture on the Windows volume counts once, SETTLE_MS after its last change, by its net change."""

    def test_a_gesture_settles_4000_ms_after_its_last_change(self):
        flow = leading()
        flow.reading(-9.0, 51.0, False, T0 + 100)
        flow.reading(-8.0, 51.0, False, T0 + 1_000)
        self.assertEqual(plain(flow.tick(T0 + 4_999)), [])
        self.assertIsNotNone(flow.gesture)
        actions = flow.tick(T0 + 5_000)
        self.assertIsNone(flow.gesture)
        self.assertEqual(of(F.Like, actions), [F.Like('hand', moment_at(100), 2.0, -8.0, -6.0, -14.0)])
        self.assertIn(F.Publish(), actions)
        self.assertEqual(flow.level_db, -14.0)
        self.assertEqual(flow.raise_times, [T0 + 5_000])

    def test_half_a_decibel_up_is_a_like_and_0_49_is_nothing(self):
        flow = leading()
        flow.reading(-9.51, 50.5, False, T0 + 100)
        self.assertEqual(of(F.Like, flow.tick(T0 + 4_100)), [])
        self.assertEqual(flow.level_db, -16.0)
        self.assertEqual(flow.raise_times, [])
        flow = leading()
        flow.reading(-9.5, 50.5, False, T0 + 100)
        report(flow, T0 + 2_000)       # the track plays on; the like keeps the moment the gesture began
        self.assertEqual(of(F.Like, flow.tick(T0 + 4_100)), [F.Like('hand', moment_at(100), 0.5, -9.5, -6.0, -15.5)])
        self.assertEqual(flow.level_db, -15.5)

    def test_a_lowering_sets_the_level_and_four_hundredths_do_not(self):
        flow = leading()
        flow.reading(-10.05, 49.9, False, T0 + 100)
        self.assertEqual(of(F.Like, flow.tick(T0 + 4_100)), [])
        self.assertEqual(flow.level_db, -10.05 + -6.0)
        flow = leading()
        flow.reading(-10.04, 49.9, False, T0 + 100)
        self.assertIsNotNone(flow.gesture, 'a change of 0.04 dB is a gesture')
        flow.tick(T0 + 4_100)
        self.assertIsNone(flow.gesture)
        self.assertEqual(flow.level_db, -16.0, 'but too small to set the level')

    def test_a_raise_after_the_drain_keeps_the_higher_level(self):
        # The live install of 2026-12-29: the gain had drained to -21.4 dB under a level of -8.51 dB. A raise that
        # cannot reach the old level is a like and must not pull the level down (the owner 2026-12-30, #104).
        for pct in (100.0, 60.0):
            with self.subTest(pct=pct):
                flow = leading(gain=-21.4, level=-8.51, db=db_of(50), pct=50.0)
                flow.reading(db_of(pct), pct, False, T0 + 100)
                likes = of(F.Like, flow.tick(T0 + 4_100))
                self.assertEqual([like.net_db for like in likes], [db_of(pct) - db_of(50)])
                self.assertEqual(flow.level_db, -8.51)

    def test_a_gesture_with_no_sound_at_any_moment_sets_nothing(self):
        for db in (-8.0, -12.0):
            with self.subTest(db=db):
                flow = leading(sounding=False)
                flow.reading(db, 50.5, False, T0 + 100)
                self.assertEqual(of(F.Like, flow.tick(T0 + 4_100)), [])
                self.assertIsNone(flow.gesture)
                self.assertEqual(flow.level_db, -16.0)
                self.assertEqual(flow.raise_times, [])

    def test_a_gesture_counts_if_music_sounded_at_some_moment_of_it(self):
        flow = leading(sounding=False)
        flow.reading(-9.0, 50.5, False, T0 + 100)      # paused
        report(flow, T0 + 500)                         # the music starts (R7 first: gain -7)
        flow.reading(-8.0, 50.5, False, T0 + 1_000)    # the same gesture goes on while it sounds
        self.assertEqual(len(of(F.Like, flow.tick(T0 + 5_000))), 1)
        self.assertEqual(flow.level_db, -15.0)

    def test_a_muted_gesture_sets_nothing(self):
        flow = leading(muted=True)
        flow.reading(-12.0, 50.5, True, T0 + 100)
        flow.tick(T0 + 4_100)
        self.assertEqual(flow.level_db, -16.0)

    def test_a_raise_while_playing_survives_a_pause_before_it_settles(self):
        # The listener raises Windows while the music plays and pauses a second later, before the 4 s settle. The
        # change was made while the music sounded, so it sets the level; the silence clamp must not take it back.
        flow = leading(gain=-10.0, level=-16.0, db=db_of(50), pct=50.0)
        raised = db_of(50) + 6.0
        flow.reading(raised, pct_of(raised), False, T0 + 1_000)
        flow.tick(T0 + 1_250)
        flow.page(False, {**MOMENT, 'pos': 14.0, 'playing': False}, -10.0, True, T0 + 2_000)
        done = []
        for now in range(T0 + 2_250, T0 + 5_250, 250):
            done += flow.tick(now)
        self.assertEqual(flow.heard_db, raised - 10.0, 'the pause takes nothing back')
        likes = of(F.Like, done)
        self.assertEqual([(like.moment, like.windows_db, like.gain_db, like.heard_db) for like in likes],
                         [(moment_at(1_000), raised, -10.0, raised - 10.0)])
        self.assertAlmostEqual(likes[0].net_db, 6.0, places=12)
        self.assertEqual(flow.level_db, raised - 10.0)
        flow.page(True, {**MOMENT, 'pos': 14.0}, -10.0, True, T0 + 6_000)
        self.assertEqual(flow.heard_db, raised - 10.0, 'the music comes back as loud as the listener set it')

    def test_a_raise_before_a_gap_between_tracks_is_kept(self):
        flow = leading(gain=-6.0, level=db_of(50) - 6.0, db=db_of(50), pct=50.0)
        flow.reading(db_of(60), 60.0, False, T0 + 250)              # 50% to 60% while the track plays
        flow.tick(T0 + 2_000)
        flow.page(False, {**MOMENT, 'pos': 170.0, 'playing': False}, -6.0, True, T0 + 2_000)    # the track ends
        flow.tick(T0 + 2_250)
        flow.page(True, {**MOMENT, 'videoId': 'track-b', 'pos': 0.0}, -6.0, True, T0 + 2_500)
        for now in range(T0 + 2_750, T0 + 6_000, 250):
            flow.tick(now)
        self.assertEqual(flow.heard_db, db_of(60) - 6.0)
        self.assertEqual(flow.level_db, db_of(60) - 6.0)

    def test_a_lowering_while_playing_then_a_pause_is_the_level(self):
        flow = leading()
        flow.reading(-13.0, 40.0, False, T0 + 1_000)
        flow.page(False, {**MOMENT, 'playing': False}, -6.0, True, T0 + 2_000)
        for now in range(T0 + 2_250, T0 + 5_250, 250):
            flow.tick(now)
        self.assertEqual((flow.level_db, flow.heard_db), (-19.0, -19.0))
        flow.page(True, dict(MOMENT), -6.0, True, T0 + 6_000)
        self.assertEqual(flow.heard_db, -19.0)

    def test_a_raise_that_goes_on_in_silence_counts_up_to_its_last_sounded_change(self):
        flow = leading()
        flow.reading(-8.0, 52.0, False, T0 + 500)                  # +2 dB while it sounds: heard -14
        flow.page(False, {**MOMENT, 'playing': False}, -6.0, True, T0 + 1_000)
        flow.reading(-5.0, 58.0, False, T0 + 1_500)                # +3 dB more in silence
        flow.tick(T0 + 1_750)
        self.assertEqual(flow.heard_db, -14.0, 'in silence it just moves Windows')
        done = flow.tick(T0 + 5_500)
        self.assertEqual([(like.net_db, like.windows_db, like.heard_db) for like in of(F.Like, done)],
                         [(2.0, -8.0, -14.0)])
        self.assertEqual(flow.level_db, -14.0)
        flow.page(True, dict(MOMENT), flow.gain_db, True, T0 + 6_000)
        self.assertEqual(flow.heard_db, -14.0)
        # A raise too small for a like, then more in silence: no like, and the level stays.
        flow = leading()
        flow.reading(-9.7, 51.0, False, T0 + 500)
        flow.page(False, {**MOMENT, 'playing': False}, -6.0, True, T0 + 1_000)
        flow.reading(-6.7, 56.0, False, T0 + 1_500)
        self.assertEqual(of(F.Like, flow.tick(T0 + 5_500)), [])
        self.assertEqual((flow.level_db, flow.heard_db), (-16.0, -16.0))


class SilenceClamp(unittest.TestCase):
    """R7: what is heard is at most the level whenever the music is silent, and when it starts, at lead entry and on a
    device change. Windows itself just moves."""

    def test_a_windows_raise_while_paused_never_comes_back_louder(self):
        flow = leading(sounding=False)
        flow.reading(-4.0, 65.0, False, T0 + 100)
        flow.tick(T0 + 250)
        self.assertEqual(flow.gain_db, -12.0)
        self.assertEqual(flow.heard_db, -16.0)
        report(flow, T0 + 1_000)
        self.assertEqual(flow.heard_db, -16.0)
        flow.tick(T0 + 4_100)                          # the gesture settles: made in silence, so no level
        self.assertEqual(flow.level_db, -16.0)
        self.assertEqual(flow.windows_db, -4.0)

    def test_at_the_moment_the_music_starts(self):
        # What sat over the level while the music sounded (0.3 dB, too small to set it) comes off at the moment the
        # music starts again, when no tick came between the pause's report and the next one.
        flow = leading()
        flow.reading(-9.7, 50.5, False, T0 + 100)      # inside the home band: no return
        flow.tick(T0 + 4_100)                          # it settles: no level
        self.assertEqual((flow.gesture, flow.level_db), (None, -16.0))
        flow.page(False, {**MOMENT, 'playing': False}, -6.0, True, T0 + 4_200)
        self.assertEqual(flow.gain_db, -6.0)           # no tick before the next report
        done = report(flow, T0 + 4_300)
        self.assertEqual([c['why'] for c in logs('clamp', done)], ['starts sounding'])
        self.assertAlmostEqual(flow.heard_db, -16.0, places=12)
        # A Windows raise made in the pause never waits for that: its own reading clamps it, so the Publish of that
        # reading already carries the lower gain (the eleventh review of #282: a worker restart right after it kept
        # the raise as heard).
        flow = leading(sounding=False)
        done = flow.reading(-4.0, 65.0, False, T0 + 100)
        self.assertEqual([(c['why'], c['from_db'], c['to_db']) for c in logs('clamp', done)],
                         [('silence', -6.0, -12.0)])
        self.assertIn(F.Publish(), done)
        self.assertEqual(logs('clamp', report(flow, T0 + 150)), [])
        self.assertEqual(flow.gain_db, -12.0)

    def test_at_lead_entry(self):
        # Windows was raised while the player was closed (the audit of 2026-12-29): the run must not start louder.
        flow = F.Flow(T0)
        flow.device('spk', -4.0, 65.0, False, 0.0, T0)
        actions = flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': -16.0}}}, T0)
        self.assertEqual(flow.gain_db, -12.0)
        self.assertEqual(plain(actions), [F.Publish()])

    def test_at_lead_entry_whichever_of_page_and_adopt_comes_first(self):
        # Windows was raised to 80% while the player was closed, and the page already plays: the run still starts at
        # the level, in either order.
        report_ = {'appliedGainDb': -6.0, 'store': {'levels': {'spk': -16.0}}}
        for order in ('page first', 'adopt first'):
            with self.subTest(order):
                flow = F.Flow(T0)
                flow.device('spk', db_of(80), 80.0, False, 0.0, T0)
                if order == 'page first':
                    flow.page(True, dict(MOMENT), -6.0, True, T0)
                    flow.adopt(report_, T0)
                else:
                    flow.adopt(report_, T0)
                    flow.page(True, dict(MOMENT), -6.0, True, T0)
                self.assertAlmostEqual(flow.heard_db, -16.0, places=12)
                self.assertTrue(flow.audible)

    def test_an_in_place_page_swap_while_the_music_sounds_changes_nothing(self):
        # The old page hands over (follow) and the new one reports and is adopted, in either order. Heard is under the
        # level, as the flow kept it, so the clamp at lead entry changes nothing.
        report_ = {'appliedGainDb': -8.0, 'store': {'levels': {'spk': -16.0}}}
        for order in ('page first', 'adopt first'):
            with self.subTest(order):
                flow = leading(gain=-8.0)
                done = flow.follow(T0 + 100)
                if order == 'page first':
                    done += flow.page(True, dict(MOMENT), -8.0, True, T0 + 200) + flow.adopt(report_, T0 + 200)
                else:
                    done += flow.adopt(report_, T0 + 200) + flow.page(True, dict(MOMENT), -8.0, True, T0 + 200)
                self.assertEqual((flow.gain_db, flow.heard_db), (-8.0, -18.0))
                self.assertEqual(logs('clamp', done), [])

    def test_on_a_device_change_even_while_sounding(self):
        flow = leading(levels={'spk': -16.0, 'hp': -20.0})
        actions = flow.device('hp', -2.0, 75.0, False, 0.0, T0 + 100)
        self.assertEqual(flow.gain_db, -18.0)
        self.assertEqual(flow.heard_db, -20.0)
        self.assertEqual(plain(actions), [F.Publish()])

    def test_the_gain_stops_at_its_floor(self):
        flow = leading(gain=-6.0, level=-50.0, db=-44.0, pct=5.0)
        flow.page(False, dict(MOMENT), -6.0, True, T0 + 10)
        flow.reading(0.0, 100.0, False, T0 + 100)
        flow.tick(T0 + 250)
        self.assertEqual(flow.gain_db, -40.0)

    def test_a_silent_lowering_is_not_made_up(self):
        flow = leading(sounding=False)
        flow.reading(-14.0, 40.0, False, T0 + 100)
        flow.tick(T0 + 250)
        self.assertEqual(flow.gain_db, -6.0)


class FirstLook(unittest.TestCase):
    """R8: with no level for this device, the first time music sounds what is heard is the level."""

    def test_what_is_heard_becomes_the_level(self):
        flow = leading(level=None)
        self.assertEqual(flow.key_up(T0 + 1), ([], 'no_level'))
        flow.tick(T0 + 250)
        self.assertEqual(flow.level_db, -16.0)

    def test_not_while_silent_or_while_a_gesture_is_open(self):
        flow = leading(level=None, sounding=False)
        flow.tick(T0 + 250)
        self.assertIsNone(flow.level_db)
        flow = leading(level=None)
        flow.reading(-9.0, 50.5, False, T0 + 100)
        flow.tick(T0 + 250)
        self.assertIsNone(flow.level_db)
        flow.tick(T0 + 4_100)                          # the raise settles and sets it: -9 + -6
        self.assertEqual(flow.level_db, -15.0)


class Devices(unittest.TestCase):
    """R9: one level per output device; the gain is one value."""

    def test_the_level_kept_before_the_device_was_known_moves_to_it(self):
        flow = F.Flow(T0)
        flow.page(True, dict(MOMENT), -6.0, True, T0)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'gainDb': -6.0, 'ceilingDb': -12.0}}, T0)
        self.assertEqual(flow.levels, {'': -12.0})
        flow.device('spk', -10.0, 50.0, False, 0.0, T0 + 100)
        self.assertEqual(flow.levels, {'spk': -12.0})
        flow.device('hp', -20.0, 30.0, False, 0.0, T0 + 200)
        self.assertIsNone(flow.level_db)
        flow.tick(T0 + 300)                            # first look on the headphones
        self.assertEqual(flow.levels, {'spk': -12.0, 'hp': -26.0})
        flow.device('spk', -10.0, 50.0, False, 0.0, T0 + 400)
        self.assertEqual(flow.level_db, -12.0)

    def test_it_never_replaces_a_level_the_device_has(self):
        flow = F.Flow(T0)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'': -12.0, 'spk': -15.0}}}, T0)
        flow.device('spk', -10.0, 50.0, False, 0.0, T0 + 100)
        self.assertEqual(flow.levels, {'': -12.0, 'spk': -15.0})

    def test_lead_entry_moves_it_when_the_device_is_known_already(self):
        flow = F.Flow(T0)
        flow.device('spk', -10.0, 50.0, False, 0.0, T0)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'': -12.0}}}, T0)
        self.assertEqual(flow.levels, {'spk': -12.0})
        # The '' level moves before an old store's ceilingDb could fill the device: it is the more specific of the two.
        flow = F.Flow(T0)
        flow.device('spk', -10.0, 50.0, False, 0.0, T0)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'': -12.0, 'spk': math.inf}, 'ceilingDb': -9.0}}, T0)
        self.assertEqual(flow.levels, {'spk': -12.0})

    def test_a_device_change_clears_gesture_hold_stuck_and_pending(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -7.5, 60.0, T0 + 250)      # the endpoint ignored it
        self.assertEqual(flow.stuck, 1)
        hold = of(F.SetWindowsPct, flow.key_down('h1', T0 + 300))[0]
        flow.set_result(hold, 'moved', -8.0, 58.0, T0 + 300)
        self.assertIsNotNone(flow.gesture)
        self.assertIsNotNone(flow.hold)
        flow.device('hp', -12.0, 45.0, False, 0.0, T0 + 400)
        self.assertEqual((flow.gesture, flow.hold, flow.pending, flow.stuck), (None, None, None, 0))
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        self.assertEqual(flow.pending['kind'], 'up')
        flow.device('hp', -12.0, 45.0, False, 0.0, T0 + 400)
        self.assertIsNone(flow.pending)
        self.assertEqual(flow.inc_db, 0.0)

    def test_a_device_switch_within_the_settle_keeps_the_sounded_raise(self):
        # The sixth review of #282 (probe_device): the listener raises Windows 30% -> 40% while the music sounds and
        # switches to headphones within the settle. The gesture was dropped, so the speakers kept the old level and
        # the device clamp took 4.3 dB off when the listener came back to them. It settles first now, as at follow().
        db0 = db_of(30)
        flow = leading(gain=-6.0, level=db0 - 6.0, db=db0, pct=30.0)
        flow.reading(db_of(40), 40.0, False, T0 + 200)
        done = flow.device('hp', db_of(20), 20.0, False, 0.0, T0 + 1_000)
        hand = [like for like in of(F.Like, done) if like.source == 'hand']
        self.assertEqual(([s['why'] for s in logs('settle', done)], len(hand), flow.gesture), (['device'], 1, None))
        self.assertAlmostEqual(hand[0].net_db, db_of(40) - db0, places=12)
        self.assertAlmostEqual(flow.levels['spk'], db_of(40) - 6.0, places=12)
        self.assertNotIn('hp', flow.levels)
        done = flow.device('spk', db_of(40), 40.0, False, 0.0, T0 + 3_000)
        self.assertEqual(logs('clamp', done), [])
        self.assertAlmostEqual(flow.heard_db, db_of(40) - 6.0, places=12)


class Return(unittest.TestCase):
    """R4: Windows quietly back to 50%, each step made up by the gain, waiting for the page where the order matters."""

    def test_down_windows_first_then_the_gain_and_the_page_must_play_it(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        actions = plain(flow.tick(T0 + 250))
        self.assertEqual(actions, [F.SetWindows(-8.0, -7.5, 'step_down')])
        self.assertEqual(plain(flow.set_result(actions[0], 'moved', -8.0, 58.5, T0 + 260)), [F.Publish()])
        self.assertEqual(flow.gain_db, -5.5)
        self.assertEqual(flow.heard_db, -13.5)
        self.assertEqual(phase(flow), 'await_apply')
        self.assertEqual(flow.last_move_at, T0 + 260)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 2_259)), [], 'the page has not played -5.5 yet')
        report(flow, T0 + 2_259)
        self.assertIsNone(flow.pending)
        self.assertEqual(plain(flow.tick(T0 + 2_260)), [F.SetWindows(-8.5, -8.0, 'step_down')])

    def test_one_step_at_most_every_two_seconds(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -8.0, 58.5, T0 + 260)
        report(flow, T0 + 300)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 2_259)), [])
        self.assertEqual(len(of(F.SetWindows, flow.tick(T0 + 2_260))), 1)

    def test_up_the_gain_first_and_windows_only_once_the_page_plays_it(self):
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        self.assertEqual(plain(flow.tick(T0 + 250)), [F.Publish()])
        self.assertEqual(flow.gain_db, -6.5)
        self.assertEqual(flow.pending['phase'], 'await_page')
        self.assertEqual(plain(flow.tick(T0 + 500)), [], 'the page still plays -6')
        report(flow, T0 + 600)                         # it plays -6.5 now; Windows may rise 150 ms later
        self.assertEqual(plain(flow.tick(T0 + 749)), [])
        actions = plain(flow.tick(T0 + 750))
        self.assertEqual(actions, [F.SetWindows(-13.5, -14.0, 'step_up')])
        flow.set_result(actions[0], 'moved', -13.5, 41.5, T0 + 760)
        self.assertEqual(flow.gain_db, -6.5)
        self.assertEqual(flow.heard_db, -20.0)
        self.assertIsNone(flow.pending)
        self.assertEqual((flow.last_move_at, flow.stuck), (T0 + 760, 0))

    def test_up_only_once_the_page_plays_the_published_gain(self):
        # A tap raises the gain to -2.457 dB; the page has not played it, and its last report still says -6. Lowered by
        # 0.5 the target would be -2.957, which that stale -6 already satisfies: the step would raise Windows while the
        # page still plays the tap's gain, 0.5 dB louder than the tap chose. So the step waits for the page.
        flow = leading(db=-14.0, pct=40.0, level=-12.0)
        flow.key_up(T0 + 100)
        tapped = -6.0 + tap_up(-20.0, -12.0)
        self.assertEqual(flow.gain_db, tapped)
        self.assertEqual(plain(flow.tick(T0 + 250)), [])
        flow.page(True, dict(MOMENT), -6.0, True, T0 + 300)       # a report from before the page played the tap
        self.assertEqual(plain(flow.tick(T0 + 500)), [])
        self.assertIsNone(flow.pending)
        report(flow, T0 + 600)                                     # now it plays the tap's gain
        self.assertEqual(plain(flow.tick(T0 + 750)), [F.Publish()])
        self.assertEqual((flow.pending['kind'], flow.gain_db), ('up', tapped - 0.5))
        self.assertEqual(plain(flow.tick(T0 + 1_000)), [], 'the page still plays the higher gain')
        report(flow, T0 + 1_100)
        self.assertEqual(plain(flow.tick(T0 + 1_250)), [F.SetWindows(-13.5, -14.0, 'step_up')])

    def test_up_windows_waits_while_the_music_is_silent_or_elsewhere(self):
        # The page plays the lowered gain, then pauses before Windows was due: a raise now would be heard,
        # uncompensated, in every other app. Windows rises once the music sounds again within the step's two seconds.
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        flow.page(False, dict(MOMENT), -6.5, True, T0 + 400)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 500)), [])
        self.assertEqual((flow.pending['kind'], flow.gain_db), ('up', -6.5))
        flow.page(True, dict(MOMENT), -6.5, True, T0 + 900)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 1_000)), [F.SetWindows(-13.5, -14.0, 'step_up')])
        # The same while the page's audio plays on another output.
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300, routed=False)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 500)), [])
        report(flow, T0 + 600)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 750)), [F.SetWindows(-13.5, -14.0, 'step_up')])

    def test_up_a_silence_past_the_deadline_gives_the_gain_back_and_rests(self):
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        flow.page(False, dict(MOMENT), -6.5, True, T0 + 400)
        flow.tick(T0 + 2_249)
        self.assertEqual(flow.pending['kind'], 'up')
        actions = flow.tick(T0 + 2_250)
        self.assertEqual(of(F.SetWindows, actions), [])
        self.assertEqual((flow.gain_db, flow.pending, flow.rest_until), (-6.0, None, T0 + 32_250))
        self.assertEqual(flow.windows_db, -14.0)

    def test_up_the_gain_comes_back_by_what_windows_did_not_give(self):
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'moved', -13.75, 40.5, T0 + 510)    # Windows gave 0.25 of the 0.5
        self.assertEqual(flow.gain_db, -6.25)
        self.assertEqual(flow.heard_db, -20.0)
        self.assertEqual(flow.pending['phase'], 'await_apply', 'the page must play the higher gain first')

    def test_an_up_step_moved_below_its_basis_gives_back_only_what_it_took(self):
        # The fourth review of #282 (probe_new A): the owner's compare-and-set saw the listener lower Windows 1 dB
        # between its set and its read, and said 'moved' with that reading. Giving back want - gave (1.5 dB) put the
        # gain at +0.8 dB, above 0 dB, and undid the listener's lowering. The step gives back what it took, no more.
        db0 = db_of(30)
        flow = leading(gain=-0.2, level=db0 - 0.2, db=db0, pct=30.0)
        flow.tick(T0 + 250)
        self.assertAlmostEqual(flow.gain_db, -0.7, places=12)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        after = step.basis_db - 1.0
        flow.set_result(step, 'moved', after, pct_of(after), T0 + 510)
        self.assertLessEqual(flow.gain_db, F.GAIN_CEIL_DB)
        self.assertAlmostEqual(flow.gain_db, -0.2, places=12)
        self.assertAlmostEqual(flow.heard_db, db0 - 1.0 - 0.2, places=12, msg="the listener's lowering stays")
        self.assertEqual((flow.gesture, flow.level_db), (None, db0 - 0.2))

    def test_an_up_step_from_just_above_the_floor_stays_on_it(self):
        # The fourth review of #282 (seed 92029): want snapped to whole increments came out a hair over the gain's
        # room, the gain went to -40.00000000000001, and an overshoot's correction back to -40 dB looked like a rise
        # that opened a wait for the page.
        db0 = db_of(40)
        gain = -39.5 - 1e-14
        flow = leading(gain=gain, level=db0 + gain, db=db0, pct=40.0, inc=0.03125)
        flow.tick(T0 + 250)
        self.assertGreaterEqual(flow.gain_db, F.GAIN_FLOOR_DB)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'moved', step.target_db + 0.125, pct_of(step.target_db + 0.125), T0 + 510)
        self.assertEqual((flow.gain_db, flow.pending), (F.GAIN_FLOOR_DB, None))

    def test_the_up_step_gives_up_after_two_seconds_without_the_page(self):
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        flow.tick(T0 + 2_249)
        self.assertEqual((flow.gain_db, flow.pending['kind']), (-6.5, 'up'))
        flow.tick(T0 + 2_250)
        self.assertEqual(flow.gain_db, -6.0)
        self.assertIsNone(flow.pending)
        self.assertEqual(flow.rest_until, T0 + 2_250 + 30_000)
        report(flow, T0 + 32_000)
        flow.tick(T0 + 32_249)
        self.assertIsNone(flow.pending, 'no step while it rests')
        report(flow, T0 + 32_249)                      # the page plays the drain step of that tick
        flow.tick(T0 + 32_250)
        self.assertEqual(flow.pending['kind'], 'up')

    def test_the_down_step_rests_when_the_page_never_plays_the_higher_gain(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -8.0, 58.5, T0 + 260)
        flow.tick(T0 + 2_259)
        self.assertEqual(flow.pending['kind'], 'down')
        flow.tick(T0 + 2_260)
        self.assertIsNone(flow.pending)
        self.assertEqual(flow.rest_until, T0 + 32_260)
        self.assertEqual(flow.gain_db, -5.5)

    def test_a_failed_step_rests_thirty_seconds(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'failed', None, None, T0 + 260)
        self.assertEqual((flow.gain_db, flow.pending, flow.rest_until), (-6.0, None, T0 + 30_260))
        report(flow, T0 + 30_000)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 30_259)), [])
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 30_260)), [F.SetWindows(-8.0, -7.5, 'step_down')])

    def test_a_step_that_did_not_move_grows_the_next_up_to_six_times(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        now, sizes = T0 + 250, []
        for _ in range(7):
            report(flow, now - 10)
            step = of(F.SetWindows, flow.tick(now))[0]
            sizes.append(step.basis_db - step.target_db)
            flow.set_result(step, 'moved', step.basis_db, 60.0, now)    # the endpoint ignored it
            report(flow, now + 1)
            now += 2_000
        self.assertEqual(sizes, [0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.0])
        self.assertEqual(flow.stuck, 5)
        report(flow, now - 10)
        step = of(F.SetWindows, flow.tick(now))[0]
        flow.set_result(step, 'moved', step.target_db, 52.0, now)
        self.assertEqual(flow.stuck, 0)

    def test_steps_snap_to_the_endpoint_increment(self):
        for inc, size in ((0.25, 0.5), (0.3, 0.3), (0.75, 0.75), (1.0, 1.0)):
            with self.subTest(inc=inc):
                flow = leading(db=-7.5, pct=60.0, level=-13.5, inc=inc)
                step = of(F.SetWindows, flow.tick(T0 + 250))[0]
                self.assertAlmostEqual(step.basis_db - step.target_db, size, places=12)
        flow = leading(db=-14.0, pct=40.0, level=-20.0, inc=0.75)
        flow.tick(T0 + 250)
        self.assertEqual((flow.gain_db, (flow.pending or {}).get('want')), (-6.75, 0.75))
        flow = leading(gain=-0.6, level=-8.1, db=-7.5, pct=60.0, inc=0.75)    # 0.6 dB of room: no whole step fits
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 250)), [])

    def test_no_return_for_a_coarse_endpoint_or_audio_on_another_one(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5, inc=1.5)
        self.assertEqual(plain(flow.tick(T0 + 250)), [])
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        flow.page(True, dict(MOMENT), -6.0, False, T0 + 10)
        self.assertFalse(flow.routed)
        self.assertEqual(plain(flow.tick(T0 + 250)), [])
        self.assertEqual(flow.gain_db, -6.0)

    def test_no_return_inside_the_home_band_or_without_room(self):
        for pct in (51.0, 49.0):
            with self.subTest(pct=pct):
                self.assertEqual(plain(leading(pct=pct).tick(T0 + 250)), [])
        self.assertEqual(len(of(F.SetWindows, leading(pct=51.5).tick(T0 + 250))), 1)
        self.assertEqual(plain(leading(gain=0.0, level=-7.5, db=-7.5, pct=60.0).tick(T0 + 250)), [])
        self.assertEqual(plain(leading(gain=-40.0, level=-54.0, db=-14.0, pct=40.0).tick(T0 + 250)), [])

    def test_no_return_while_silent_or_while_the_listener_is_at_it(self):
        self.assertEqual(plain(leading(db=-7.5, pct=60.0, level=-13.5, sounding=False).tick(T0 + 250)), [])
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        flow.reading(-7.0, 61.0, False, T0 + 100)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 250)), [])

    def test_a_whole_return_from_above_is_never_louder(self):
        flow = leading(db=db_of(70), pct=70.0, level=db_of(70) - 6.0)
        rig = Rig(flow)
        rig.run(T0 + 60_000)
        self.assertLessEqual(abs(flow.windows_pct - 50.0), 1.0)
        self.assertLessEqual(max(rig.heard), rig.heard[0] + 1e-9)
        self.assertAlmostEqual(flow.heard_db, rig.heard[0] + rig.drains() * F.DRAIN_DB, places=9)

    def test_a_whole_return_on_a_whole_percent_endpoint_keeps_the_level(self):
        # The endpoint rounds every step to a whole percent and reports no increment, so a step down often lands a bit
        # lower than asked. That is the flow's own move: the gain makes up all of it, and the level never sinks.
        flow = leading(gain=-10.0, level=db_of(80) - 8.0, db=db_of(80), pct=80.0)
        rig = Rig(flow, land=whole_percent)
        rig.run(T0 + 90_000)
        self.assertLessEqual(abs(flow.windows_pct - 50.0), 1.0)
        self.assertEqual(flow.level_db, db_of(80) - 8.0)
        self.assertIsNone(flow.gesture)
        self.assertLessEqual(max(rig.heard), rig.heard[0] + 1e-9)
        self.assertAlmostEqual(flow.heard_db, rig.heard[0] + rig.drains() * F.DRAIN_DB, places=9)
        self.assertGreater(sum(1 for f in logs('step', rig.done) if f.get('gave_db', 0) > f['want_db'] + F.EPS_DB), 0,
                           'some steps went further than asked')

    def test_a_whole_percent_endpoint_never_sinks_the_music_faster_than_the_drain(self):
        # The review of #282 (probe_c): an endpoint that rounds to a whole percent and reports no increment, the gain
        # at -0.5 dB, 30 minutes with nobody touching anything. Each step the gain's room allowed was a few hundredths
        # of a decibel, the endpoint moved a whole point anyway, and heard ended 2.5 dB under the drain alone. Now the
        # flow learns the step the endpoint takes and waits until the gain has room for it.
        flow = leading(gain=-0.5, level=db_of(80) - 0.5, db=db_of(80), pct=80.0)
        rig = Rig(flow, land=whole_percent)
        rig.run(T0 + 30 * 60_000)
        heard0 = rig.heard[0]
        self.assertLessEqual(abs(flow.windows_pct - 50.0), 1.0)
        self.assertEqual((flow.level_db, flow.gesture), (heard0, None))
        self.assertLessEqual(max(rig.heard), heard0 + 1e-9)
        self.assertGreater(flow.heard_db, heard0 + rig.drains() * F.DRAIN_DB - 0.3,
                           'no more than 0.3 dB under the drain alone (rounding beyond what a step asked)')
        self.assertGreater(flow.eff_inc_db, 0.0)

    def test_a_step_that_moved_more_than_it_asked_teaches_the_endpoints_step(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -8.25, 59.0, T0 + 260)       # asked 0.5, moved one point: 0.75
        self.assertEqual((flow.eff_inc_db, flow.eff_at_db, flow.gain_db), (0.75, -8.25, -5.25))
        report(flow, T0 + 300)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 2_260)), [F.SetWindows(-9.0, -8.25, 'step_down')])
        # One endpoint step is one percent point, measured where the step landed: two points of 0.75 dB is 0.375.
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -8.25, 58.0, T0 + 260)
        self.assertEqual(flow.eff_inc_db, 0.375)
        # A step that moved within EPS_DB of its ask (a grid's float noise) teaches nothing: taken for a step of the
        # endpoint, 0.005 dB over a tenth of a point would be a 5 dB step, and the return would stop. (The walks
        # caught this until the seventh review of #282 changed them, so it is pinned here.)
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        self.assertEqual(step, F.SetWindows(-8.0, -7.5, 'step_down'))
        flow.set_result(step, 'moved', -8.005, 59.9, T0 + 260)
        self.assertEqual((flow.eff_inc_db, flow.eff_at_db), (0.0, None))
        # No step while the gain's room is smaller than that step: asked for less, the endpoint would move 0.75 dB
        # anyway, and all beyond the room would only make the music quieter.
        flow = leading(gain=-1.0, db=-7.5, pct=60.0, level=-8.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -8.25, 59.0, T0 + 260)
        self.assertEqual(flow.gain_db, -0.25)
        report(flow, T0 + 300)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 2_260)), [])
        # A new endpoint rounds its own way: the device change forgets the step.
        flow.device('spk', -8.25, 59.0, False, 0.0, T0 + 2_300)
        self.assertEqual((flow.eff_inc_db, flow.eff_at_db), (0.0, None))
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 4_260)), [F.SetWindows(-8.5, -8.25, 'step_down')])

    def test_the_endpoints_step_is_measured_anew_at_every_step_and_only_counts_where_it_was_measured(self):
        # The third review of #282: kept as the largest move seen, the step grew with every step that rounded over
        # (0.5, 0.727, 0.932, 1.105 dB from 20% on a whole-percent endpoint) and stopped the return for the session.
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -8.25, 59.0, T0 + 260)       # one point here is 0.75 dB
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 2_260))[0]
        self.assertEqual(step, F.SetWindows(-9.0, -8.25, 'step_down'))
        flow.set_result(step, 'moved', -8.85, 58.0, T0 + 2_270)     # it landed one point lower: 0.6 dB here
        self.assertAlmostEqual(flow.eff_inc_db, 0.6, places=12)
        report(flow, T0 + 2_300)
        step = of(F.SetWindows, flow.tick(T0 + 4_270))[0]
        self.assertAlmostEqual(step.basis_db - step.target_db, 0.6, places=12)
        flow.set_result(step, 'moved', step.basis_db, 58.0, T0 + 4_280)     # ignored: nothing new to measure
        self.assertAlmostEqual(flow.eff_inc_db, 0.6, places=12)
        # Once the listener moves Windows, the step measured where it was says nothing about where it is now: the
        # return asks MOVE_STEP_DB again (twice it, after the ignored step) and learns anew. With 0.6 dB still
        # counting it would ask one such step.
        flow.reading(-9.5, 56.0, False, T0 + 4_300)
        flow.tick(T0 + 8_300)                                       # the gesture settles
        report(flow, T0 + 8_400)
        step = of(F.SetWindows, flow.tick(T0 + 8_500))[0]
        self.assertEqual(step, F.SetWindows(-10.5, -9.5, 'step_down'))

    def test_a_whole_percent_endpoint_brings_windows_home_from_either_side(self):
        # The third review of #282 (trace_ratchet.py, probe_ratchet.py): an endpoint that rounds to whole percent and
        # reports no increment, 30 minutes with nobody touching anything. The learned step ratcheted up past 1 dB and
        # stopped the return at 42-45% from below. Now Windows comes home, and heard stays with the drain.
        rounders = {'nearest': round, 'up': math.ceil, 'down': math.floor}
        for name, rnd in rounders.items():
            for start in (20.0, 40.0, 80.0):
                with self.subTest(rounding=name, start=start):
                    def land(db, rnd=rnd):
                        pct = float(rnd(pct_of(db)))
                        return db_of(pct), pct
                    flow = leading(gain=-6.0, level=db_of(start) - 6.0, db=db_of(start), pct=start)
                    rig = Rig(flow, land=land)
                    rig.run(T0 + 30 * 60_000)
                    drained = rig.heard[0] + rig.drains() * F.DRAIN_DB
                    self.assertLessEqual(abs(flow.windows_pct - 50.0), 1.0)
                    self.assertEqual((flow.level_db, flow.gesture), (rig.heard[0], None))
                    # An overshoot within EPS_DB is not taken off the gain.
                    self.assertLessEqual(flow.heard_db, drained + F.EPS_DB, 'never louder than the drain leaves it')
                    self.assertGreater(flow.heard_db, drained - 0.3, 'no more than 0.3 dB under the drain alone')
                    # A step that rounds up is heard until the page plays the gain that takes it off: at most what
                    # one point beyond MOVE_STEP_DB gives here (0.38 dB from 20%, as before the learned step).
                    self.assertLess(max(rig.heard) - rig.heard[0], 0.47)

    def test_an_endpoint_seen_to_step_more_than_1_db_gets_no_return(self):
        # As one that reports an increment over MAX_INC_FOR_RETURN_DB: each step would be heard.
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -8.7, 59.0, T0 + 260)        # asked 0.5, moved one point of 1.2 dB
        self.assertAlmostEqual(flow.eff_inc_db, 1.2, places=12)
        report(flow, T0 + 300)
        self.assertEqual(plain(flow.tick(T0 + 2_260)), [])
        flow = leading(db=db_of(12), pct=12.0, level=db_of(12) - 6.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'moved', db_of(13), 13.0, T0 + 510)   # asked 0.5 up, moved a whole point: 1.19 dB
        self.assertAlmostEqual(flow.heard_db, db_of(12) - 6.0, places=12)
        report(flow, T0 + 600)
        for now in range(T0 + 750, T0 + 6_000, 250):
            self.assertEqual(of(F.SetWindows, flow.tick(now)), [])
        self.assertIsNone(flow.pending)
        # Only while Windows is where that step was measured: after the listener raises it to 80% and the gesture
        # settles, a point there is 0.19 dB and the return goes on (probe_low of the third review of #282).
        flow.reading(db_of(80), 80.0, False, T0 + 6_000)
        flow.tick(T0 + 10_000)
        report(flow, T0 + 10_100)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 10_250)), [F.SetWindows(db_of(80) - 0.5, db_of(80), 'step_down')])

    def test_an_up_step_asks_move_step_db_not_whole_learned_steps(self):
        # Whole steps measured lower down are more than whole steps further up: an endpoint that rounds up then moves
        # one point more, heard until the page plays the gain that takes it off. Up steps have room down to -40 dB,
        # so they ask MOVE_STEP_DB (or whole reported increments).
        flow = leading(db=db_of(20), pct=20.0, level=db_of(20) - 6.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'moved', db_of(21), 21.0, T0 + 510)   # 0.727 dB of the 0.5 asked
        self.assertAlmostEqual(flow.eff_inc_db, db_of(21) - db_of(20), places=12)
        report(flow, T0 + 600)
        flow.tick(T0 + 2_510)
        self.assertEqual(flow.pending['want'], 0.5)

    def test_a_drain_while_the_down_step_waits_ends_the_wait_without_a_rest(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 8_500))[0]
        flow.set_result(step, 'moved', -8.0, 58.5, T0 + 8_500)    # the gain -5.5, waiting for the page to play it
        flow.tick(T0 + 10_000)                                     # the drain
        self.assertEqual(flow.gain_db, -5.5 + F.DRAIN_DB)
        flow.page(True, dict(MOMENT), flow.gain_db, True, T0 + 10_100)    # the page plays the drained gain
        self.assertIsNone(phase(flow), 'the drained gain is still the step played')
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 10_500)), [F.SetWindows(-8.5, -8.0, 'step_down')])
        self.assertEqual(flow.rest_until, T0)

    def test_a_step_that_moves_part_of_the_way_resets_the_growth(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -7.5, 60.0, T0 + 250)       # the endpoint ignored it
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 2_250))[0]
        self.assertEqual(step, F.SetWindows(-8.5, -7.5, 'step_down'))
        flow.set_result(step, 'moved', -7.55, 59.9, T0 + 2_250)    # 0.05 dB of the 1.0 asked
        self.assertEqual(flow.stuck, 0)

    def test_a_whole_return_from_below_is_never_louder(self):
        flow = leading(db=db_of(30), pct=30.0, level=db_of(30) - 6.0)
        rig = Rig(flow)
        rig.run(T0 + 60_000)
        self.assertLessEqual(abs(flow.windows_pct - 50.0), 1.0)
        self.assertLessEqual(max(rig.heard), rig.heard[0] + 1e-9)
        self.assertAlmostEqual(flow.heard_db, rig.heard[0] + rig.drains() * F.DRAIN_DB, places=9)


class Tap(unittest.TestCase):
    """R5: a tap adds a third of what is left up to the level, the gain first; under the level it never sets the level,
    and at the level (within TAP_MIN_DB) it raises the level by what it made heard."""

    def test_a_third_of_what_is_left_the_gain_first(self):
        # From the page tests: 40% of the level plus a third of the remaining 60% is 60%, on a linear scale.
        gain = 20 * math.log10(0.4)
        flow = leading(gain=gain, level=-20.0, db=-20.0)
        actions, said = flow.key_up(T0 + 1_000)
        up = tap_up(-20.0 + gain, -20.0)
        self.assertEqual(said, 'raised')
        self.assertEqual(flow.gain_db, gain + up)
        self.assertAlmostEqual(10 ** (flow.gain_db / 20), 0.6, places=12)
        self.assertEqual(plain(actions), [F.Publish(), F.Like('key', moment_at(1_000), up, -20.0, gain + up,
                                                               -20.0 + (gain + up))])
        self.assertEqual(flow.windows_db, -20.0)
        self.assertEqual(flow.level_db, -20.0, 'a tap never sets the level')
        self.assertEqual(flow.raise_times, [T0 + 1_000])

    def test_windows_takes_what_the_gain_cannot_hold_after_the_gain_is_published(self):
        flow = leading(gain=0.0, level=-20.0, db=-26.0, pct=40.0)
        actions, said = flow.key_up(T0 + 1_000)
        up = tap_up(-26.0, -20.0)
        r = 10 ** (-6 / 20)
        self.assertAlmostEqual(-26.0 + up, -20.0 + 20 * math.log10(r + (1 - r) / 3), places=12)
        self.assertEqual(plain(actions), [F.Publish(), F.SetWindows(-26.0 + up, -26.0, 'tap')])
        self.assertEqual((said, flow.tap_said, flow.raise_times), ('raised', 'raised', []), 'the like awaits the set')
        done = flow.set_result(plain(actions)[1], 'moved', -26.0 + up, pct_of(-26.0 + up), T0 + 1_010)
        self.assertEqual(plain(done), [F.Publish(), F.Like('key', moment_at(1_000), up, -26.0 + up, 0.0, -26.0 + up)])
        self.assertEqual((flow.tap_said, flow.raise_times), ('raised', [T0 + 1_000]))
        self.assertEqual(flow.heard_db, -26.0 + up)
        self.assertLess(flow.heard_db, -20.0)
        self.assertIsNone(flow.gesture, "the tap's own move is not a gesture")

    def test_the_windows_part_snaps_down_to_the_endpoint_increment(self):
        # The like is the 2 dB the tap raised, not the 2.49 dB it planned (the second review of #285).
        flow = leading(gain=0.0, level=-20.0, db=-26.0, pct=40.0, inc=1.0)
        actions, _ = flow.key_up(T0 + 1_000)
        self.assertGreater(tap_up(-26.0, -20.0), 2.4)
        self.assertEqual(of(F.SetWindows, actions), [F.SetWindows(-24.0, -26.0, 'tap')])
        done = flow.set_result(of(F.SetWindows, actions)[0], 'moved', -24.0, pct_of(-24.0), T0 + 1_010)
        self.assertEqual(of(F.Like, done), [F.Like('key', moment_at(1_000), 2.0, -24.0, 0.0, -24.0)])
        self.assertEqual(logs('like', done)[0]['net_db'], 2.0)
        # Less than one increment left for Windows under the level, with the gain at 0 dB: the tap raises the level
        # toward the system's top instead (#354), its Windows part rounded up to whole increments, 17.29 dB to 18.
        flow = leading(gain=0.0, level=-25.5, db=-26.0, pct=40.0, inc=1.0)
        actions, said = flow.key_up(T0 + 1_000)
        self.assertAlmostEqual(tap_step(-26.0, 0.0), 17.29, places=2)
        self.assertEqual((said, of(F.SetWindows, actions)), ('raised', [F.SetWindows(-8.0, -26.0, 'tap')]))
        flow.set_result(of(F.SetWindows, actions)[0], 'moved', -8.0, pct_of(-8.0), T0 + 1_010)
        self.assertEqual(flow.level_db, -8.0)

    def test_a_taps_like_and_its_answer_are_what_its_windows_part_really_raised(self):
        # The eleventh review of #282 (probe11 T1): the gain at 0 dB and the level 6 dB over heard at 40%, so the whole
        # tap is a Windows part of 2.488 dB. The like was recorded with key_up, of that plan, whatever the set did:
        # 2.488 dB and 'raised' for a failed set, for one the listener pre-empted (heard fell 1 dB) and for one that
        # landed halfway (1.244 dB). Now the like comes with the set's result and records what landed, at most the part
        # asked; nothing raised in total: no like, no raise time, and tap_said says no_room. With 0.5 dB of the gain's
        # room, that part stays raised whatever the set does.
        db0 = db_of(40)
        cases = ('moved', 'moved halfway', 'moved beyond', 'moved below the basis', 'moved a hair', 'failed', 'changed',
                 'unknown, read-back', 'unknown, read-back halfway', 'unknown, failed re-read', 'unknown, follow',
                 'unknown, device')
        for gain in (0.0, -0.5):
            for case in cases:
                if case == 'moved a hair' and gain:
                    continue                    # 0.005 dB landed matters only where it is all the tap raised
                with self.subTest(gain=gain, case=case):
                    flow = leading(gain=gain, level=db0 + gain + 6.0, db=db0, pct=40.0)
                    actions, said = flow.key_up(T0 + 1_000)
                    tap = of(F.SetWindows, actions)[0]
                    part = tap.target_db - tap.basis_db
                    self.assertAlmostEqual(part, 2.488 + gain, places=3)
                    self.assertEqual((said, flow.tap_said, of(F.Like, actions), flow.raise_times),
                                     ('raised', 'raised', [], []), 'the like awaits the set')
                    moved = {'moved': part, 'moved halfway': part / 2, 'moved beyond': part + 0.3,
                             'moved below the basis': -0.2, 'moved a hair': 0.005, 'unknown, read-back': part,
                             'unknown, read-back halfway': part / 2}.get(case)
                    if case.startswith('moved'):
                        done = flow.set_result(tap, 'moved', db0 + moved, pct_of(db0 + moved), T0 + 1_010)
                    elif case == 'failed':
                        done = flow.set_result(tap, 'failed', None, None, T0 + 1_010)
                    elif case == 'changed':
                        done = flow.set_result(tap, 'changed', db0 - 1.0, pct_of(db0 - 1.0), T0 + 1_010, muted=False)
                    else:
                        done = flow.set_result(tap, 'unknown', None, None, T0 + 1_010)
                        self.assertEqual((of(F.Like, done), flow.tap_said), ([], 'raised'),
                                         'it waits for the read-back')
                        if moved is not None:
                            done = flow.reading(db0 + moved, pct_of(db0 + moved), False, T0 + 1_020)
                        elif case == 'unknown, failed re-read':
                            done = flow.reading(None, None, False, T0 + 1_020)
                        elif case == 'unknown, follow':
                            done = flow.follow(T0 + 1_020)
                        else:
                            done = flow.device('hp', -20.0, pct_of(-20.0), False, 0.0, T0 + 1_020)
                    landed = 0.0 if moved is None else max(0.0, min(part, moved))
                    raised = -gain + landed
                    if raised <= F.EPS_DB:
                        self.assertEqual((of(F.Like, done), flow.raise_times, flow.tap_said), ([], [], 'no_room'))
                        continue
                    self.assertEqual(of(F.Like, done), [F.Like('key', moment_at(1_000), raised, db0 + landed, 0.0,
                                                               db0 + landed)])
                    self.assertEqual(logs('like', done)[0]['net_db'], raised)
                    self.assertEqual((flow.raise_times, flow.tap_said), ([T0 + 1_000], 'raised'))
        # A later tap answers for itself: the first tap's read-back brings its like but leaves the answer alone.
        flow = leading(gain=0.0, level=db0 + 6.0, db=db0, pct=40.0)
        tap = of(F.SetWindows, flow.key_up(T0 + 1_000)[0])[0]
        flow.set_result(tap, 'unknown', None, None, T0 + 1_010)
        self.assertEqual(flow.key_up(T0 + 1_100), ([], 'no_room'))        # no Windows part while the first one waits
        done = flow.reading(tap.target_db, pct_of(tap.target_db), False, T0 + 1_200)
        self.assertEqual(len(of(F.Like, done)), 1)
        self.assertEqual(flow.tap_said, 'no_room')
        flow = leading(gain=0.0, level=db0 + 6.0, db=db0, pct=40.0)
        tap = of(F.SetWindows, flow.key_up(T0 + 1_000)[0])[0]
        flow.set_result(tap, 'unknown', None, None, T0 + 1_010)
        flow.page(False, dict(MOMENT), 0.0, True, T0 + 1_050)
        self.assertEqual(flow.key_up(T0 + 1_100), ([], 'silent'))
        flow.reading(None, None, False, T0 + 1_200)
        self.assertEqual((flow.tap_said, flow.raise_times), ('silent', []))

    def test_a_tap_whose_windows_part_is_a_hundredth_or_less_sends_no_set(self):
        # The eleventh review of #282: a Windows part of 0.01 dB or less counts as none, so no set goes out for it. With
        # the gain's room the tap raises that alone.
        # Heard -21 dB with the gain at -1, and a level where a third of what is left is 1.008 dB: the gain takes 1.0
        # and the Windows part of 0.008 dB is none.
        level = -21.0 + 20 * math.log10(3 * 10 ** (1.008 / 20) - 2)
        flow = leading(gain=-1.0, level=level, db=-20.0, pct=pct_of(-20.0))
        self.assertAlmostEqual(tap_step(-21.0, flow.level_db), 1.008, places=9)
        actions, said = flow.key_up(T0 + 1_000)
        self.assertEqual((said, of(F.SetWindows, actions)), ('raised', []))
        self.assertEqual(of(F.Like, actions), [F.Like('key', moment_at(1_000), 1.0, -20.0, 0.0, -20.0)])
        # With the gain at 0 dB, on an endpoint with a 0.1 dB increment, a tap 0.08 dB under the level, more than
        # AT_LEVEL_DB, has a share for Windows that snaps down to nothing, so it raises the level itself toward the
        # system's top instead (#354), its Windows part rounded up to whole increments.
        flow = leading(gain=0.0, level=-19.92, db=-20.0, pct=pct_of(-20.0), inc=0.1)
        self.assertGreater(flow.level_db - flow.heard_db, F.AT_LEVEL_DB)
        actions, said = flow.key_up(T0 + 1_000)
        up = math.ceil(tap_step(-20.0, 0.0) / 0.1 - 1e-9) * 0.1
        self.assertEqual(said, 'raised')
        self.assertAlmostEqual(of(F.SetWindows, actions)[0].target_db, -20.0 + up, places=9)
        # The same hundredth on the gain's side: a gain part of 0.008 dB, with Windows at 100% for the rest, is nothing.
        flow = leading(gain=-0.008, level=-1.0, db=-3.0, pct=100.0)
        self.assertEqual(flow.key_up(T0 + 1_000), ([], 'no_room'))
        self.assertEqual((flow.gain_db, flow.raise_times, flow.tap_said), (-0.008, [], 'no_room'))

    def test_a_tap_with_nothing_to_raise_leaves_a_pending_step_as_it_is(self):
        # The eleventh review of #282: a no_room tap changes nothing, a pending step included. A down step waits for
        # the page to play its raised gain (0 dB), and the audio plays elsewhere, so the tap has no Windows part. An up
        # step waits for a page that has not said it plays its lower gain; given back, the gain is at 0 dB, and with no
        # Windows part the tap has nothing to raise: the step keeps its lowered gain and its wait.
        flow = leading(gain=-0.5, level=db_of(70) + 2.5, db=db_of(70), pct=70.0)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', step.target_db, pct_of(step.target_db), T0 + 250)
        self.assertEqual((phase(flow), flow.gain_db), ('await_apply', 0.0))
        flow.page(True, dict(MOMENT), -0.5, False, T0 + 300)                       # still the old gain; elsewhere
        pending = dict(flow.pending)
        self.assertEqual(flow.key_up(T0 + 400), ([], 'no_room'))
        self.assertEqual((flow.pending, flow.gain_db, flow.raise_times), (pending, 0.0, []))
        flow = leading(gain=0.0, level=db_of(30) + 3.0, db=db_of(30), pct=30.0)
        flow.tick(T0 + 250)
        self.assertEqual((phase(flow), flow.pending['ready_at'], flow.gain_db), ('await_page', None, -0.5))
        flow.page(True, dict(MOMENT), 0.0, False, T0 + 300)                        # the old gain; audio elsewhere
        pending = dict(flow.pending)
        self.assertEqual(flow.key_up(T0 + 400), ([], 'no_room'))
        self.assertEqual((flow.pending, flow.gain_db, flow.raise_times), (pending, -0.5, []))

    def test_no_windows_part_at_100_percent_or_for_audio_elsewhere(self):
        # The second review of #285 (p3_tap_at_track_start): with no Windows part the tap said 'raised' and recorded a
        # like of all it planned, though only the gain's part rose, or nothing at all with the gain at 0 dB. Now the
        # like is what the gain took, and with nothing to raise the tap says no_room and records nothing.
        # An endpoint whose top is -3 dB: at 100% Windows cannot rise.
        for gain, said_, raised in ((0.0, 'no_room', None), (-0.3, 'raised', 0.3)):
            for case in ('100%', 'audio elsewhere'):
                with self.subTest(gain=gain, case=case):
                    if case == '100%':
                        flow = leading(gain=gain, level=-1.0, db=-3.0, pct=100.0)
                    else:
                        flow = leading(gain=gain, level=-20.0, db=-26.0, pct=40.0)
                        flow.page(True, dict(MOMENT), gain, False, T0 + 10)
                    actions, said = flow.key_up(T0 + 1_000)
                    self.assertEqual((said, of(F.SetWindows, actions)), (said_, []))
                    if raised is None:
                        self.assertEqual((actions, flow.gain_db, flow.raise_times), ([], 0.0, []))
                        continue
                    windows = flow.windows_db
                    moment = moment_at(1_000 if case == '100%' else 990)        # the last report came at T0 + 10
                    like = of(F.Like, actions)
                    self.assertEqual(len(like), 1)
                    self.assertAlmostEqual(like[0].net_db, raised, places=12)
                    self.assertEqual(dataclasses.replace(like[0], net_db=raised),
                                     F.Like('key', moment, raised, windows, 0.0, windows))
                    self.assertEqual((flow.gain_db, flow.raise_times), (0.0, [T0 + 1_000]))

    def test_at_the_level_a_tap_raises_the_level(self):
        # The owner 2026-12-31 (#354): at the level a tap raises the level itself by a third of the loudness left up to
        # the system's top, Windows 100% with the gain at 0 dB. Heard -16 dB: up to -7.15 dB, the gain's 6 dB at once
        # (and the level with it), Windows the rest once its set lands.
        flow = leading()
        actions, said = flow.key_up(T0 + 1)
        up = tap_step(-16.0, 0.0)
        self.assertEqual((said, flow.gain_db, flow.level_db), ('raised', 0.0, -10.0))
        self.assertEqual(of(F.SetWindows, actions), [F.SetWindows(-10.0 + up - 6.0, -10.0, 'tap')])
        done = flow.set_result(of(F.SetWindows, actions)[0], 'moved', -16.0 + up, pct_of(-16.0 + up), T0 + 20)
        self.assertAlmostEqual(flow.level_db, -16.0 + up, places=12)
        self.assertEqual([like.net_db for like in of(F.Like, done)], [up])
        self.assertEqual(flow.raise_times, [T0 + 1])
        # Within TAP_MIN_DB of the level counts as at it (#354): the drain leaves heard just under the level, and going
        # the rest of the way would not be heard either.
        flow = leading(gain=-6.9)
        self.assertEqual(flow.key_up(T0 + 1)[1], 'raised')
        self.assertEqual((flow.gain_db, flow.level_db), (0.0, -10.0))
        # 1.5 dB under it the third, 0.53 dB, is too small to hear: the tap goes the rest of the way, no further.
        flow = leading(gain=-7.5)
        self.assertLess(tap_up(-17.5, -16.0), F.TAP_MIN_DB)
        self.assertEqual(flow.key_up(T0 + 1)[1], 'raised')
        self.assertAlmostEqual(flow.gain_db, -6.0, places=12)
        self.assertEqual(flow.level_db, -16.0)

    def test_a_tap_at_the_level_raises_it_only_by_what_landed(self):
        # The review of #356: the level rose by the plan before Windows moved, and stayed up when the set failed, was
        # clipped at 100%, or was planned past 100%. Now the Windows part raises the level only as far as it landed,
        # and is never planned past 100%.
        for outcome, landed, level in (('failed', None, -10.0), ('changed', -9.0, -10.0), ('moved', -9.0, -9.0)):
            with self.subTest(outcome=outcome):
                flow = leading()
                tap = of(F.SetWindows, flow.key_up(T0 + 1)[0])[0]
                self.assertEqual(flow.level_db, -10.0, "the gain's part, at once")
                pct = pct_of(landed) if landed is not None else None
                flow.set_result(tap, outcome, landed, pct, T0 + 20)
                self.assertAlmostEqual(flow.level_db, level, places=12)
        flow = leading()
        tap = of(F.SetWindows, flow.key_up(T0 + 1)[0])[0]
        flow.set_result(tap, 'unknown', None, None, T0 + 20)
        flow.reading(None, None, False, T0 + 30)                        # nobody saw it land
        self.assertEqual(flow.level_db, -10.0)
        # A set nobody saw land (its read-back failed too): the next known reading shows how far it rose, and that
        # raises the level, so the music is not over the level in force and nothing comes off at the next pause.
        flow = leading()
        tap = of(F.SetWindows, flow.key_up(T0 + 1)[0])[0]
        flow.set_result(tap, 'unknown', None, None, T0 + 20)
        flow.reading(None, None, False, T0 + 30)
        flow.reading(tap.target_db, pct_of(tap.target_db), False, T0 + 2_000)
        self.assertAlmostEqual(flow.level_db, tap.target_db, places=12)
        self.assertAlmostEqual(flow.heard_db, flow.level_db, places=12)
        flow.page(False, {**MOMENT, 'playing': False}, 0.0, True, T0 + 3_000)
        flow.tick(T0 + 3_250)
        self.assertAlmostEqual(flow.heard_db, tap.target_db, places=12, msg='the pause took the tap off')
        # Windows at 96% with the gain at 0 dB: what is left up to the top goes to Windows, never past 100%.
        flow = leading(gain=0.0, level=db_of(96), db=db_of(96), pct=96.0)
        tap = of(F.SetWindows, flow.key_up(T0 + 1)[0])[0]
        self.assertEqual(tap, F.SetWindows(0.0, db_of(96), 'tap'))     # a third of 0.61 dB is under 1 dB: all of it
        flow.set_result(tap, 'moved', 0.0, 100.0, T0 + 20)
        self.assertEqual((flow.level_db, flow.heard_db), (0.0, 0.0))
        self.assertEqual(flow.key_up(T0 + 100), ([], 'no_room'))
        # On a 1 dB grid half a dB under 100%: all of it, rounded up to one increment, would pass 100%; it stops there.
        flow = leading(gain=0.0, level=-0.5, db=-0.5, pct=pct_of(-0.5), inc=1.0)
        tap = of(F.SetWindows, flow.key_up(T0 + 1)[0])[0]
        self.assertEqual(tap, F.SetWindows(0.0, -0.5, 'tap'))

    def test_nothing_while_silent(self):
        paused_unknown = leading(gain=-10.0, sounding=False)
        paused_unknown.reading(None, None, False, T0 + 1)
        muted_unknown = leading(gain=-10.0, muted=True)
        muted_unknown.reading(None, None, False, T0 + 1)       # a failed read keeps the last mute state known
        cases = {'paused': leading(gain=-10.0, sounding=False), 'muted': leading(gain=-10.0, muted=True),
                 'below 2%': leading(gain=-10.0, db=-60.0, pct=1.9, level=-50.0),
                 'paused, Windows unknown': paused_unknown, 'muted, Windows unknown': muted_unknown}
        for name, flow in cases.items():
            with self.subTest(name):
                self.assertEqual(flow.key_up(T0 + 2), ([], 'silent'))
                self.assertEqual((flow.gain_db, flow.tap_said), (-10.0, 'silent'))

    def test_a_tap_while_windows_is_unknown_and_the_music_sounds_says_so(self):
        # Not 'silent', which the keys show as «Музыка не играет» while the music plays (the review of the keys' join
        # into #285): a failed read, a tap's set that nobody saw land, and no endpoint at all.
        failed_read = leading(gain=-10.0)
        failed_read.reading(None, None, False, T0 + 1)
        unseen = leading(gain=0.0, level=-14.0, db=-20.0, pct=pct_of(-20.0))
        tap = of(F.SetWindows, unseen.key_up(T0 + 1)[0])[0]
        unseen.set_result(tap, 'unknown', None, None, T0 + 2)
        unseen.reading(None, None, False, T0 + 3)              # its read-back fails too
        self.assertEqual(unseen.tap_said, 'no_room', 'nothing it could see rose')
        no_endpoint = leading(gain=-10.0)
        no_endpoint.device('spk', None, None, False, 0.0, T0 + 1)
        for name, flow in {'failed read': failed_read, 'unseen set': unseen, 'no endpoint': no_endpoint}.items():
            with self.subTest(name):
                gain = flow.gain_db
                self.assertTrue(flow.sounding)
                self.assertEqual(flow.key_up(T0 + 700), ([], 'windows_unknown'))
                self.assertEqual((flow.gain_db, flow.tap_said, flow.raise_times), (gain, 'windows_unknown', []))
        # Once Windows reads again, the tap raises as before.
        failed_read.reading(-10.0, 50.0, False, T0 + 800)
        self.assertEqual(failed_read.key_up(T0 + 900)[1], 'raised')

    def test_no_level_and_follow_mode(self):
        self.assertEqual(leading(level=None).key_up(T0 + 1), ([], 'no_level'))
        flow = F.Flow(T0)
        flow.device('spk', -10.0, 50.0, False, 0.0, T0)
        self.assertEqual(flow.key_up(T0 + 1), ([], 'forward'))

    def test_a_tap_while_an_up_step_waits_for_the_page_plans_from_the_gain_the_page_may_play(self):
        # The eleventh review of #282 (probe11 T2): the return lowered the gain first, and the page has not said yet
        # that it plays the lower gain, so it may still play the gain from before the step. Planned from the lowered
        # gain, the tap counted the step's unplayed lowering as raised (a like of 1.33 dB for 0.83 dB heard), and a tap
        # smaller than the step left the music quieter. Now the step gives its gain back first, as at follow() and at
        # its deadline, and the tap plans from that.
        flow = leading(db=-14.0, pct=40.0, level=-12.0)
        flow.tick(T0 + 250)                            # the return lowered the gain first: -6.5, waiting for the page
        self.assertEqual((phase(flow), flow.pending['ready_at'], flow.gain_db), ('await_page', None, -6.5))
        actions, said = flow.key_up(T0 + 300)
        up = tap_up(-20.0, -12.0)
        self.assertEqual((said, flow.pending), ('raised', None))
        self.assertEqual(flow.gain_db, -6.0 + up)
        self.assertEqual(of(F.Like, actions), [F.Like('key', moment_at(300), up, -14.0, -6.0 + up, -20.0 + up)])
        self.assertEqual(of(F.SetWindows, actions), [])
        report(flow, T0 + 400)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 600)), [], "the cancelled step's Windows part never comes")
        # Once the page has said it plays the lower gain, the tap plans from it, and the step's lowering stays.
        flow = leading(db=-14.0, pct=40.0, level=-12.0)
        flow.tick(T0 + 250)
        flow.page(True, dict(MOMENT), -6.5, True, T0 + 260)
        self.assertEqual(flow.pending['ready_at'], T0 + 260 + F.ACK_MARGIN_MS)
        actions, said = flow.key_up(T0 + 300)
        up = tap_up(-20.5, -12.0)
        self.assertEqual((said, flow.pending, flow.gain_db), ('raised', None, -6.5 + up))
        self.assertEqual(of(F.Like, actions), [F.Like('key', moment_at(40), up, -14.0, -6.5 + up, -20.5 + up)])

    def test_a_tap_right_after_a_hand_lowering_raises_from_that_lower_level(self):
        # The review of #282 (P4): the listener lowers Windows 3 dB while the music plays, then taps half a second
        # later. The lowering will set the level to what they hear, -19 dB, so the tap is at that level: it raises the
        # level from there toward the system's top (#354), never from the old -16 dB, and the settle keeps it.
        flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
        flow.reading(-13.0, 49.5, False, T0 + 1_000)               # heard -19 (inside the home band: no return)
        actions, said = flow.key_up(T0 + 1_500)
        up = tap_step(-19.0, 0.0)
        self.assertEqual((said, flow.gain_db), ('raised', 0.0))
        self.assertEqual(of(F.SetWindows, actions), [F.SetWindows(-13.0 + up - 6.0, -13.0, 'tap')])
        self.assertEqual(flow.level_db, -16.0, 'inside the gesture the stored level waits for the settle')
        perform(flow, actions, T0 + 1_510)
        done = flow.tick(T0 + 5_000)
        self.assertEqual(logs('level', done), [{'from_db': -16.0, 'to_db': -19.0 + up}])
        self.assertAlmostEqual(flow.level_db, -19.0 + up, places=12)
        self.assertAlmostEqual(flow.heard_db, flow.level_db, places=12)
        level = flow.level_db
        flow.page(False, {**MOMENT, 'pos': 170.0, 'playing': False}, 0.0, True, T0 + 7_000)    # the track ends
        flow.tick(T0 + 7_250)
        flow.page(True, {**MOMENT, 'videoId': 'track-b', 'pos': 0.0}, 0.0, True, T0 + 7_500)
        self.assertEqual((flow.level_db, flow.heard_db), (level, level), 'the gap between tracks takes nothing back')

    def test_a_hand_change_after_a_tap_in_the_same_gesture_sets_the_level(self):
        # The review of #356: a level a tap at the level raised inside an open gesture survived a later hand lowering
        # whose gesture was still a net raise. The listener's later change decides: the tap's level gives way to it.
        for after, level in ((-9.0, -9.0), (-12.0, -12.0)):
            with self.subTest(after=after):
                flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
                flow.reading(-8.0, 50.5, False, T0 + 1_000)            # a hand raise, heard -14: at the level it sets
                actions, said = flow.key_up(T0 + 1_500)
                self.assertEqual((said, flow.gain_db), ('raised', 0.0))
                perform(flow, actions, T0 + 1_510)
                self.assertGreater(flow.heard_db, -8.0)
                flow.reading(after, pct_of(after), False, T0 + 2_000)  # the hand again, heard `after` + 0
                flow.tick(T0 + 6_000)
                self.assertEqual(flow.gesture, None)
                self.assertAlmostEqual(flow.level_db, max(-16.0, level), places=12)
                self.assertLessEqual(flow.heard_db, flow.level_db + 1e-9)

    def test_a_small_hand_change_after_a_tap_in_the_same_gesture_keeps_the_taps_level(self):
        # The second review of #356 (finding 1): a tap at the level inside an open gesture, then a small hand change.
        # Judged from the gesture's start, the change fell back to the level before the tap, 9 dB under what played.
        # Judged from the tap's level: a change that leaves heard LOWER_DB or more under it is a lowering, and what
        # was heard after it is the level; anything smaller keeps the tap's level.
        for before, after in ((0.2, 0.2), (2.0, -1.9), (0.2, -0.04)):
            with self.subTest(before=before, after=after):
                flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
                flow.reading(-10.0 + before, pct_of(-10.0 + before), False, T0 + 1_000)
                actions, said = flow.key_up(T0 + 1_500)
                self.assertEqual(said, 'raised')
                perform(flow, actions, T0 + 1_510)
                tapped = flow.heard_db
                self.assertGreater(tapped, -16.0 + 5.0)
                db = flow.windows_db + after
                flow.reading(db, pct_of(db), False, T0 + 2_000)
                heard = flow.heard_db
                flow.tick(T0 + 6_000)
                self.assertIsNone(flow.gesture)
                if after <= -F.LOWER_DB:
                    self.assertAlmostEqual(flow.level_db, heard, places=12, msg='the lowering after the tap sets it')
                else:
                    self.assertAlmostEqual(flow.level_db, tapped, places=12, msg='the tap\'s level stays')

    def test_a_third_the_increments_cut_below_a_db_takes_whole_increments_that_fit_under_the_level(self):
        # The second review of #356 (finding 2): 3 dB under the level with the gain at 0 dB and a card with 0.75 dB
        # steps. The third, 1.12 dB, snapped to 0.75 dB, under TAP_MIN_DB, so the tap counted as at the level and
        # went 7.5 dB over it though 1.5 dB fitted under it. It takes the fewest whole steps that make TAP_MIN_DB.
        flow = leading(gain=0.0, level=-13.0, db=-16.0, pct=pct_of(-16.0), inc=0.75)
        actions, said = flow.key_up(T0 + 1_000)
        self.assertEqual((said, of(F.SetWindows, actions)), ('raised', [F.SetWindows(-14.5, -16.0, 'tap')]))
        perform(flow, actions, T0 + 1_010)
        self.assertEqual((flow.level_db, flow.heard_db), (-13.0, -14.5))
        # 1.2 dB under the level with 1.5 dB steps: the gain's 0.3 dB and no whole step fit under it, so the tap is at
        # the level and raises it by a third toward the system's top (R5), never 1.8 dB to 0.6 dB past the level.
        flow = leading(gain=-0.3, level=-15.1, db=-16.0, pct=pct_of(-16.0), inc=1.5)
        actions, said = flow.key_up(T0 + 1_000)
        perform(flow, actions, T0 + 1_010)
        self.assertEqual((said, flow.gain_db), ('raised', 0.0))
        self.assertGreater(flow.heard_db, -15.1 + 3.0, 'it raises the level instead')
        self.assertAlmostEqual(flow.level_db, flow.heard_db, places=12)

    def test_a_taps_set_whose_wait_ends_at_follow_raises_the_level_at_the_first_known_reading(self):
        # The second review of #356 (finding 3): a tap at the level came back 'unknown', then the page swapped itself
        # (follow()). The first known reading shows the tap's part landed: that raises the level, and the next lead
        # entry keeps it while the new page's store still holds the level from before. Dropped, the level stayed
        # 7 dB under what played and came off at the next pause.
        db0 = db_of(40)
        flow = leading(gain=0.0, level=db0, db=db0, pct=40.0)
        tap = of(F.SetWindows, flow.key_up(T0 + 1_000)[0])[0]
        flow.set_result(tap, 'unknown', None, None, T0 + 1_010)
        flow.follow(T0 + 1_020)
        done = flow.reading(tap.target_db, pct_of(tap.target_db), False, T0 + 1_200)
        self.assertEqual(logs('level', done), [{'from_db': db0, 'to_db': tap.target_db, 'by': 'tap'}])
        flow.page(True, dict(MOMENT), 0.0, True, T0 + 1_300)
        flow.adopt({'appliedGainDb': 0.0, 'store': {'levels': {'spk': db0}}}, T0 + 1_300)
        self.assertEqual((flow.level_db, flow.heard_db), (tap.target_db, tap.target_db))

    def test_a_tap_right_after_a_hand_raise(self):
        # A raise over the level: heard is at the level the raise will set, so the tap is at the level and raises it
        # from there (#354): the gain's 6 dB at once, Windows the rest once it lands.
        flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
        flow.reading(-8.0, 50.5, False, T0 + 1_000)                # heard -14
        actions, said = flow.key_up(T0 + 1_500)
        up = tap_step(-14.0, 0.0)
        self.assertEqual((said, flow.gain_db), ('raised', 0.0))
        self.assertEqual(of(F.SetWindows, actions), [F.SetWindows(-8.0 + up - 6.0, -8.0, 'tap')])
        perform(flow, actions, T0 + 1_510)
        flow.tick(T0 + 5_000)
        self.assertAlmostEqual(flow.level_db, -14.0 + up, places=12)
        self.assertAlmostEqual(flow.heard_db, -14.0 + up, places=12)
        # A raise that stays under a level the drain left behind: the raise keeps the old level (R3), so the tap
        # raises toward it, and neither the settle nor a pause takes the tap back.
        flow = leading(gain=-21.4, level=-8.51, db=db_of(50), pct=50.0)
        flow.reading(db_of(60), 50.5, False, T0 + 1_000)
        heard = db_of(60) - 21.4
        actions, said = flow.key_up(T0 + 1_500)
        self.assertEqual(said, 'raised')
        self.assertEqual(flow.gain_db, -21.4 + tap_up(heard, -8.51))
        tapped = flow.heard_db
        done = actions + flow.tick(T0 + 5_000)
        self.assertEqual([like.source for like in of(F.Like, done)], ['key', 'hand'])
        self.assertEqual((flow.level_db, flow.heard_db), (-8.51, tapped))
        flow.page(False, {**MOMENT, 'playing': False}, flow.gain_db, True, T0 + 6_000)
        flow.tick(T0 + 6_250)
        flow.page(True, dict(MOMENT), flow.gain_db, True, T0 + 6_500)
        self.assertEqual(flow.heard_db, tapped)

    def test_a_tap_while_a_raise_waits_for_its_read_back_plans_from_where_the_raise_put_windows(self):
        # The review of #282 (P1): an up step's set came back 'unknown', and heard is 0.04 dB under the level. Windows
        # is where the step put it, so the tap is at the level; planned from the value read before the step it raised
        # the gain, and the read-back left heard over the level.
        for inc in (0.0, 1.0):
            with self.subTest(inc=inc):
                flow = leading(gain=-6.0, level=-19.96, db=-14.0, pct=pct_of(-14.0), inc=inc)
                flow.tick(T0 + 250)
                report(flow, T0 + 300)
                step = of(F.SetWindows, flow.tick(T0 + 500))[0]
                flow.set_result(step, 'unknown', None, None, T0 + 510)
                # At the level, so the tap raises the level itself (#354), by its gain alone while the step waits:
                # planned from where the step put Windows, heard -20 dB, never from the value read before it.
                gain = flow.gain_db
                actions, said = flow.key_up(T0 + 600)
                self.assertEqual((said, of(F.SetWindows, actions)), ('raised', []))
                self.assertAlmostEqual(flow.gain_db, min(0.0, gain + tap_step(-20.0, 0.0)), places=12)
                flow.reading(step.target_db, pct_of(step.target_db), False, T0 + 700)     # its read-back
                self.assertAlmostEqual(flow.heard_db, step.target_db + flow.gain_db, places=12)
                self.assertGreater(flow.heard_db, -20.0 + F.TAP_MIN_DB - 1e-9)
                self.assertAlmostEqual(flow.level_db, flow.heard_db, places=12)
        # The gain was at 0 dB before the step, so the tap's raise needs Windows too; while the step waits for its
        # read-back the tap has no Windows part, and its gain part is planned from where the step put Windows. The
        # like is the 0.5 dB the gain took, not the 1.1 dB planned (the second review of #285).
        db0 = db_of(40)
        flow = leading(gain=0.0, level=db0 + 3.0, db=db0, pct=40.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        self.assertEqual(step, F.SetWindows(db0 + 0.5, db0, 'step_up'))
        flow.set_result(step, 'unknown', None, None, T0 + 510)
        actions, said = flow.key_up(T0 + 600)
        self.assertEqual((said, of(F.SetWindows, actions)), ('raised', []))
        self.assertEqual(flow.gain_db, 0.0)
        self.assertGreater(tap_up(db0, db0 + 3.0), 1.0)
        self.assertEqual(of(F.Like, actions), [F.Like('key', moment_at(300), 0.5, db0 + 0.5, 0.0, db0 + 0.5)])
        flow.reading(db0 + 0.5, pct_of(db0 + 0.5), False, T0 + 700)
        self.assertEqual((flow.heard_db, flow.gesture), (db0 + 0.5, None))

    def test_a_tap_while_a_taps_windows_part_waits_for_its_read_back(self):
        # The first tap's Windows part came back 'unknown': Windows sits where it put it, so the second tap plans from
        # there, as after an up step (_windows_for_tap). With the gain at 0 dB and no Windows part while the set waits,
        # it has nothing to raise: it says so, with no like (the second review of #285). Once the drain has given the
        # gain a little room, the tap raises that much, planned from where the first tap put Windows.
        flow = leading(gain=0.0, level=-20.0, db=-26.0, pct=pct_of(-26.0))
        tap = of(F.SetWindows, flow.key_up(T0 + 1_000)[0])[0]
        flow.set_result(tap, 'unknown', None, None, T0 + 1_010)
        before = (flow.gain_db, list(flow.raise_times), flow.pending)
        self.assertEqual(flow.key_up(T0 + 1_100), ([], 'no_room'))
        self.assertEqual((flow.gain_db, flow.raise_times, flow.pending), before)
        report(flow, T0 + 20_000)
        drained = flow.tick(T0 + 21_000)
        self.assertEqual(len(logs('drain', drained)), 1)
        actions, said = flow.key_up(T0 + 21_100)
        self.assertEqual((said, of(F.SetWindows, actions), flow.gain_db), ('raised', [], 0.0))
        self.assertEqual(of(F.Like, actions), [F.Like('key', moment_at(1_100), -F.DRAIN_DB, tap.target_db, 0.0,
                                                      tap.target_db)])

    def test_a_taps_windows_part_during_an_open_gesture_shifts_its_start(self):
        flow = leading(gain=0.0, level=-10.0, db=-20.0, pct=30.0)
        flow.reading(-19.7, 30.5, False, T0 + 100)     # the listener nudges Windows up 0.3 dB
        step = of(F.SetWindows, flow.key_up(T0 + 200)[0])[0]
        flow.set_result(step, 'moved', step.target_db, pct_of(step.target_db), T0 + 210)
        self.assertEqual(flow.gesture['start_db'], -20.0 + (step.target_db - step.basis_db))
        self.assertEqual(of(F.Like, flow.tick(T0 + 4_100)), [], "the tap's own Windows move is not a hand raise")
        self.assertEqual(flow.level_db, -10.0)

    def test_a_taps_read_back_during_an_open_gesture_shifts_its_start_by_all_it_moved(self):
        # The fourth review of #282 (probe_tapgesture): a 0.3 dB hand raise opens a gesture, then a tap's Windows part
        # comes back 'unknown' and is read back, then the listener nudges Windows 0.05 dB. The read-back moves the
        # gesture's start by all the tap moved, beyond its target too, so the listener's own net is 0.35 dB: no like.
        db0 = db_of(20)
        for beyond in (0.0, 0.4):
            with self.subTest(beyond=beyond):
                flow = leading(gain=0.0, level=db0 + 3.0, db=db0, pct=20.0)
                flow.reading(db0 + 0.3, pct_of(db0 + 0.3), False, T0 + 1_000)
                tap = of(F.SetWindows, flow.key_up(T0 + 1_500)[0])[0]
                flow.set_result(tap, 'unknown', None, None, T0 + 1_510)
                back = tap.target_db + beyond
                flow.reading(back, pct_of(back), False, T0 + 1_520)
                self.assertAlmostEqual(flow.gesture['start_db'], db0 + back - tap.basis_db, places=12)
                flow.reading(back + 0.05, pct_of(back + 0.05), False, T0 + 2_000)
                done = []
                for t in range(2_250, 7_000, 250):
                    done += flow.tick(T0 + t)
                self.assertEqual((of(F.Like, done), flow.level_db), ([], db0 + 3.0))


class Overshoot(unittest.TestCase):
    """R1 on coarse endpoints: what an up step or a tap gave beyond what was asked comes off the gain, all of it; all a
    down step gave is made up by the gain, as far as its room to 0 dB goes. None of it is the listener's."""

    def test_an_up_step_that_gives_more_lowers_the_gain_by_the_excess(self):
        flow = leading(db=-14.25, pct=40.0, level=-20.25, inc=0.75)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        self.assertEqual(step, F.SetWindows(-13.5, -14.25, 'step_up'))
        flow.set_result(step, 'moved', -13.25, 41.0, T0 + 510)    # the endpoint went to its next step: +1.0
        self.assertEqual(flow.gain_db, -7.0)
        self.assertEqual(flow.heard_db, -20.25)
        self.assertEqual((flow.pending, flow.gesture), (None, None))

    def test_a_tap_whose_windows_part_overshoots(self):
        flow = leading(gain=0.0, level=-20.0, db=-26.0, pct=40.0, inc=1.0)
        step = of(F.SetWindows, flow.key_up(T0 + 1_000)[0])[0]
        flow.set_result(step, 'moved', -23.5, 42.0, T0 + 1_010)   # asked -24.0
        self.assertEqual(flow.gain_db, -0.5)
        self.assertEqual(flow.heard_db, -24.0)
        self.assertIsNone(flow.gesture)
        self.assertEqual(flow.eff_inc_db, 0.0, "only the return's steps teach the endpoint's step")

    def test_an_up_overshoot_beyond_one_increment_still_comes_off_the_gain(self):
        # An endpoint that rounds to whole percent and reports no increment: asked +0.5 dB, it gave +1.0. Booking the
        # extra 0.5 dB as the listener's would leave the music louder with nobody touching anything.
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'moved', -13.0, 42.0, T0 + 510)
        self.assertEqual((flow.gain_db, flow.heard_db), (-7.0, -20.0))
        self.assertEqual((flow.pending, flow.gesture), (None, None))
        flow = leading(gain=0.0, level=-20.0, db=-26.0, pct=40.0)
        step = of(F.SetWindows, flow.key_up(T0 + 1_000)[0])[0]
        flow.set_result(step, 'moved', step.target_db + 0.4, pct_of(step.target_db + 0.4), T0 + 1_010)
        self.assertAlmostEqual(flow.gain_db, -0.4, places=12)
        self.assertAlmostEqual(flow.heard_db, step.target_db, places=12)
        self.assertIsNone(flow.gesture)

    def test_a_down_step_rounded_further_down_is_made_up_by_the_gain(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        self.assertEqual(step, F.SetWindows(-8.0, -7.5, 'step_down'))
        flow.set_result(step, 'moved', -9.5, 55.0, T0 + 260)      # 2.0 dB instead of 0.5
        self.assertEqual((flow.gain_db, flow.heard_db, flow.windows_db), (-4.0, -13.5, -9.5))
        self.assertIsNone(flow.gesture, "the flow's own move is not the listener's lowering")
        flow.tick(T0 + 4_260)
        self.assertEqual(flow.level_db, -13.5)

    def test_beyond_the_gains_room_a_down_step_only_gets_quieter(self):
        flow = leading(gain=-0.4, level=-7.9, db=-7.5, pct=60.0)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        self.assertEqual(step, F.SetWindows(-7.9, -7.5, 'step_down'))
        actions = flow.set_result(step, 'moved', -8.5, 57.0, T0 + 260)     # 1.0 dB, with 0.4 dB of room
        self.assertEqual((flow.gain_db, flow.heard_db), (0.0, -8.5))
        self.assertEqual(len(logs('quieter', actions)), 1)
        self.assertAlmostEqual(logs('quieter', actions)[0]['by_db'], 0.6, places=12)
        self.assertIsNone(flow.gesture)
        flow.tick(T0 + 4_260)
        self.assertEqual(flow.level_db, -7.9)

    def test_a_down_step_read_back_higher_comes_off_the_gain(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -7.3, 60.5, T0 + 260)
        self.assertAlmostEqual(flow.gain_db, -6.2, places=12)
        self.assertAlmostEqual(flow.heard_db, -13.5, places=12)
        self.assertIsNone(flow.gesture)
        self.assertEqual(flow.stuck, 1, 'a step that moved the wrong way did not follow the ask')


class Hold(unittest.TestCase):
    """R6: holding the key lowers Windows 2 points at most every 75 ms while the keys repeat; it settles like a hand."""

    def test_two_points_at_most_every_75_ms_while_the_lease_lasts(self):
        flow = leading(db=db_of(50), level=db_of(50) - 6.0)
        actions = flow.key_down('h1', T0 + 1_000)
        self.assertEqual(plain(actions), [F.SetWindowsPct(48.0, db_of(50), 'hold')])
        flow.set_result(actions[0], 'moved', db_of(48), 48.0, T0 + 1_000)
        self.assertEqual(flow.gesture['source'], 'key')
        self.assertEqual(flow.gesture['start_db'], db_of(50), "a hold's own move is the listener's: no shift")
        self.assertEqual(plain(flow.key_down('h1', T0 + 1_050)), [], 'too soon')
        step = of(F.SetWindowsPct, flow.tick(T0 + 1_075))
        self.assertEqual(step, [F.SetWindowsPct(46.0, db_of(48), 'hold')])
        flow.set_result(step[0], 'moved', db_of(46), 46.0, T0 + 1_075)
        step = of(F.SetWindowsPct, flow.tick(T0 + 1_200))          # 150 ms after the last repeat: still held
        self.assertEqual(step, [F.SetWindowsPct(44.0, db_of(46), 'hold')])
        flow.set_result(step[0], 'moved', db_of(44), 44.0, T0 + 1_200)
        self.assertEqual(of(F.SetWindowsPct, flow.tick(T0 + 1_275)), [], 'the keys stopped repeating')
        self.assertIsNone(flow.hold)

    def test_a_hold_settles_into_a_lower_level_and_is_no_like(self):
        flow = leading(db=db_of(50), level=db_of(50) - 6.0)
        now, done = T0 + 1_000, []
        for pct in (48.0, 46.0, 44.0):
            step = of(F.SetWindowsPct, flow.key_down('h1', now))[0]
            done += flow.set_result(step, 'moved', db_of(pct), pct, now)
            now += 75
        flow.key_cancel('h1', now)
        self.assertEqual(flow.windows_pct, 44.0, 'nothing is restored')
        done += flow.tick(T0 + 1_150 + 3_999)
        self.assertIsNotNone(flow.gesture)
        done += flow.tick(T0 + 1_150 + 4_000)
        self.assertEqual(flow.level_db, db_of(44) - 6.0)
        self.assertEqual(of(F.Like, done), [])

    def test_a_hold_in_follow_mode_lowers_windows_and_opens_no_gesture(self):
        flow = F.Flow(T0)
        flow.device('spk', db_of(50), 50.0, False, 0.0, T0)
        step = of(F.SetWindowsPct, flow.key_down('h1', T0 + 10))[0]
        self.assertEqual(step, F.SetWindowsPct(48.0, db_of(50), 'hold'))
        flow.set_result(step, 'moved', db_of(48), 48.0, T0 + 10)
        self.assertIsNone(flow.gesture)
        self.assertEqual(flow.windows_pct, 48.0)

    def test_a_hold_cancels_a_pending_up_step_and_keeps_its_lower_gain(self):
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        flow.key_down('h1', T0 + 300)
        self.assertIsNone(flow.pending)
        self.assertEqual(flow.gain_db, -6.5)

    def test_cancel_ends_only_that_hold_and_nothing_at_zero(self):
        flow = leading()
        flow.key_down('h1', T0 + 10)
        self.assertEqual(flow.key_cancel('h2', T0 + 20), [])
        self.assertIsNotNone(flow.hold)
        flow.key_cancel('h1', T0 + 30)
        self.assertIsNone(flow.hold)
        flow = leading(db=-96.0, pct=0.0, level=-102.0)
        self.assertEqual(of(F.SetWindowsPct, flow.key_down('h1', T0 + 10)), [])


class SetResults(unittest.TestCase):
    """What the owner's compare-and-set did: 'changed' means the listener came first; 'failed' rests; 'unknown' waits
    for the read-back, which re-baselines the flow: never the listener's, never louder than planned."""

    def test_changed_is_the_listeners_gesture_and_no_step(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        actions = flow.set_result(step, 'changed', -5.0, 66.0, T0 + 260)
        self.assertEqual((flow.gain_db, flow.pending, flow.windows_db, flow.stuck), (-6.0, None, -5.0, 0))
        self.assertEqual(flow.gesture['start_db'], -7.5)
        self.assertEqual(flow.last_move_at, T0 + 260, 'a refused step still counts for the spacing')
        self.assertIn(F.Publish(), actions)

    def test_a_refused_step_still_spaces_the_next_one(self):
        # The listener's change opened a gesture, and a new baseline for the same device ends it at once: it settles
        # by its record (a raise heard at -11 dB, now the level), so the device clamp leaves the gain. The next step
        # still waits two seconds from the refused one: one step at most every 2 s counts every attempt (R4).
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'changed', -5.0, 66.0, T0 + 260)
        flow.device('spk', -5.0, 66.0, False, 0.0, T0 + 300)
        self.assertEqual((flow.gesture, flow.gain_db, flow.level_db), (None, -6.0, -11.0))
        report(flow, T0 + 400)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 2_259)), [])
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 2_260)), [F.SetWindows(-5.5, -5.0, 'step_down')])

    def test_changed_restores_an_up_steps_gain(self):
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'changed', -12.0, 45.0, T0 + 510)
        self.assertEqual((flow.gain_db, flow.pending), (-6.0, None))
        self.assertEqual(flow.gesture['start_db'], -14.0)

    def test_failed_rests_and_an_up_step_gets_its_gain_back(self):
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'failed', None, None, T0 + 510)
        self.assertEqual((flow.gain_db, flow.pending, flow.rest_until), (-6.0, None, T0 + 30_510))
        self.assertEqual(flow.windows_db, -14.0)

    def test_a_failed_tap_keeps_its_gain_and_does_not_rest(self):
        flow = leading(gain=-1.0, level=-20.0, db=-26.0, pct=40.0)
        step = of(F.SetWindows, flow.key_up(T0 + 1_000)[0])[0]
        flow.set_result(step, 'failed', None, None, T0 + 1_010)
        self.assertEqual((flow.gain_db, flow.windows_db, flow.rest_until), (0.0, -26.0, T0))

    def test_an_unknown_up_step_keeps_its_lower_gain_until_its_read_back(self):
        # The set went through, but its read-back failed. Giving the gain back now would be 0.5 dB louder once the
        # page plays it, and booking the next reading as the listener's would open a gesture.
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 510)
        self.assertEqual((flow.gain_db, flow.windows_db), (-6.5, -14.0))
        report(flow, T0 + 2_600)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 2_750)), [], 'no other set while it waits')
        flow.reading(-13.5, 41.5, False, T0 + 2_800)               # its read-back: at the target
        self.assertEqual((flow.gain_db, flow.heard_db, flow.gesture, flow.pending), (-6.5, -20.0, None, None))
        flow.tick(T0 + 6_800)
        self.assertEqual(flow.level_db, -20.0)

    def test_a_tap_while_an_up_step_waits_for_its_read_back_keeps_the_lower_gain(self):
        # The tap cancels the step and plans from its lowered gain, with Windows where the step put it (-13.5); the
        # read-back must not give the step's gain back on top of the tap's (found by the invariant walks).
        flow = leading(db=-14.0, pct=40.0, level=-12.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 510)
        self.assertEqual(flow.key_up(T0 + 600)[1], 'raised')
        tapped = -6.5 + tap_up(-20.0, -12.0)
        self.assertEqual(flow.gain_db, tapped)
        flow.reading(-14.0, 40.0, False, T0 + 700)                 # its read-back: Windows did not move
        self.assertEqual((flow.gain_db, flow.heard_db, flow.gesture), (tapped, -14.0 + tapped, None))

    def test_an_unknown_down_step_then_its_read_back_keeps_the_level(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 260)
        self.assertEqual((flow.gain_db, flow.windows_db), (-6.0, -7.5))
        report(flow, T0 + 400)
        self.assertEqual(of(F.SetWindows, flow.tick(T0 + 2_500)), [], 'no other set while it waits')
        flow.reading(-8.2, 57.5, False, T0 + 2_600)                # it landed lower than asked
        self.assertAlmostEqual(flow.gain_db, -5.3, places=12)
        self.assertAlmostEqual(flow.heard_db, -13.5, places=12)
        self.assertEqual((flow.gesture, phase(flow)), (None, 'await_apply'))
        flow.tick(T0 + 6_600)
        self.assertEqual(flow.level_db, -13.5)

    def test_an_unknown_tap_then_its_read_back_is_the_taps(self):
        # 0.4 dB beyond the target is less than one percent point here (0.77 dB at 17-22% on this taper): the
        # endpoint's rounding, so the flow's own (the percent must match the dB for the flow to measure a point).
        flow = leading(gain=0.0, level=-20.0, db=-26.0, pct=pct_of(-26.0))
        step = of(F.SetWindows, flow.key_up(T0 + 1_000)[0])[0]
        flow.set_result(step, 'unknown', None, None, T0 + 1_010)
        self.assertEqual(of(F.SetWindowsPct, flow.key_down('h1', T0 + 1_020)), [], 'no hold step while it waits')
        flow.key_cancel('h1', T0 + 1_030)
        flow.reading(step.target_db + 0.4, pct_of(step.target_db + 0.4), False, T0 + 1_100)    # overshot by 0.4
        self.assertAlmostEqual(flow.gain_db, -0.4, places=12)
        self.assertAlmostEqual(flow.heard_db, step.target_db, places=12)
        self.assertIsNone(flow.gesture)

    def test_an_unknown_hold_step_then_its_read_back_is_the_held_keys_lowering(self):
        flow = leading(db=db_of(50), level=db_of(50) - 6.0)
        step = of(F.SetWindowsPct, flow.key_down('h1', T0 + 1_000))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 1_000)
        self.assertEqual(of(F.SetWindowsPct, flow.tick(T0 + 1_075)), [], 'no other set while it waits')
        flow.reading(db_of(48), 48.0, False, T0 + 1_100)
        self.assertEqual((flow.gesture['source'], flow.gesture['start_db']), ('key', db_of(50)))
        # The read-back also says whether Windows is muted now: a lowering made while muted is not heard.
        flow = leading(db=db_of(50), level=db_of(50) - 6.0)
        step = of(F.SetWindowsPct, flow.key_down('h1', T0 + 1_000))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 1_000)
        flow.reading(db_of(48), 48.0, True, T0 + 1_100)
        self.assertEqual((flow.muted, flow.gesture['sounded']), (True, False))

    def test_a_hand_lowering_before_an_unknown_down_steps_read_back_is_left_quieter(self):
        # The review of #282 (P3): a down step's set came back 'unknown', and the listener lowered Windows 2 dB before
        # the read-back. Credited in full, the gain rose by all of it and undid the lowering. The read-back now makes
        # up only what the step asked plus one rounding of the endpoint; the rest is not undone, nor taken for the
        # listener's: heard is just quieter, no gesture opens and the level stays.
        flow = leading(db=-7.5, pct=60.0, level=-13.5, inc=0.25)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        self.assertEqual(step, F.SetWindows(-8.0, -7.5, 'step_down'))
        flow.set_result(step, 'unknown', None, None, T0 + 260)
        actions = flow.reading(-10.0, 51.0, False, T0 + 2_000)
        self.assertEqual(logs('readback', actions), [{'kind': 'step_down', 'windows_db': -10.0}])
        self.assertEqual(logs('quieter', actions), [{'kind': 'step_down', 'by_db': 1.75}])
        self.assertEqual((flow.gain_db, flow.heard_db, flow.gesture), (-5.25, -15.25, None))
        self.assertEqual(flow.eff_inc_db, 0.0, 'a read-back teaches nothing about the endpoint')
        done = flow.tick(T0 + 6_000)
        self.assertEqual((flow.level_db, of(F.Like, done)), (-13.5, []))
        # No increment reported: the rounding is one percent point, measured from the two readings.
        db0 = db_of(60)
        flow = leading(db=db0, pct=60.0, level=db0 - 6.0)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 260)
        db = step.target_db - 2.0
        flow.reading(db, pct_of(db), False, T0 + 2_000)
        point = 2.5 / (60.0 - pct_of(db))
        self.assertAlmostEqual(flow.gain_db, -6.0 + 0.5 + point, places=12)
        self.assertIsNone(flow.gesture)
        flow.tick(T0 + 6_000)
        self.assertEqual(flow.level_db, db0 - 6.0)
        # No percent to measure a point by: at most MAX_INC_FOR_RETURN_DB beyond what was asked.
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 260)
        flow.reading(-10.0, None, False, T0 + 2_000)
        self.assertEqual((flow.gain_db, flow.heard_db, flow.gesture), (-4.5, -14.5, None))

    def test_a_hand_lowering_before_an_unknown_up_steps_read_back_is_left_quieter(self):
        # The review of #282 (P2 and probe_ignored): the step asked 0.5 dB and the listener took some of it back
        # before the read-back. The read-back gives no gain back, so nothing of theirs comes back louder; it is not
        # taken for theirs either: no gesture, and the level stays. The music is just that much quieter.
        for inc, landed in ((0.1, -13.8), (0.0, -14.5), (0.25, -14.2)):
            with self.subTest(inc=inc, landed=landed):
                flow = leading(db=-14.0, pct=40.0, level=-20.0, inc=inc)
                flow.tick(T0 + 250)
                report(flow, T0 + 300)
                step = of(F.SetWindows, flow.tick(T0 + 500))[0]
                self.assertEqual(step, F.SetWindows(-13.5, -14.0, 'step_up'))
                flow.set_result(step, 'unknown', None, None, T0 + 510)
                actions = flow.reading(landed, pct_of(landed), False, T0 + 600)
                self.assertEqual((flow.gain_db, flow.gesture, flow.pending), (-6.5, None, None))
                self.assertAlmostEqual(flow.heard_db, landed - 6.5, places=12)
                done = actions + flow.tick(T0 + 4_600)
                self.assertEqual((flow.level_db, of(F.Like, done)), (-20.0, []))

    def test_an_unknown_up_step_the_endpoint_ignored_gives_no_gain_back(self):
        # The read-back shows Windows where it was. The endpoint may have ignored the set, or the listener may have
        # taken the step back: the read-back cannot tell, so it gives nothing back (no automatic rise) and opens no
        # gesture (no sunk level). The music is 0.5 dB quieter until the next step or tap.
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 510)
        flow.reading(-14.0, 40.0, False, T0 + 600)
        self.assertEqual((flow.gain_db, flow.heard_db, flow.gesture, flow.stuck), (-6.5, -20.5, None, 1))
        flow.tick(T0 + 4_600)
        self.assertEqual(flow.level_db, -20.0)

    def test_an_unknown_down_step_that_moved_part_of_the_way(self):
        # A down step's read-back between where it was and where it asked is a partial move: the gain makes up what
        # Windows gave, and no gesture opens. Booked as the listener's raise it would make the music louder.
        flow = leading(db=-7.5, pct=60.0, level=-13.5, inc=0.1)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 260)
        flow.reading(-7.7, 59.5, False, T0 + 400)
        self.assertAlmostEqual(flow.gain_db, -5.8, places=12)
        self.assertAlmostEqual(flow.heard_db, -13.5, places=12)
        self.assertIsNone(flow.gesture)

    def test_an_up_step_read_back_short_gets_no_gain_back_but_moved_does(self):
        # 'moved' says the endpoint alone put Windows there: the gain comes back by what Windows did not give. A
        # read-back cannot say it: what is missing may be the listener's lowering, so nothing comes back.
        for outcome, gain in (('moved', -6.25), ('unknown', -6.5)):
            with self.subTest(outcome=outcome):
                flow = leading(db=-14.0, pct=40.0, level=-20.0, inc=0.25)
                flow.tick(T0 + 250)
                report(flow, T0 + 300)
                step = of(F.SetWindows, flow.tick(T0 + 500))[0]
                if outcome == 'moved':
                    flow.set_result(step, 'moved', -13.75, 40.5, T0 + 510)
                else:
                    flow.set_result(step, 'unknown', None, None, T0 + 510)
                    flow.reading(-13.75, 40.5, False, T0 + 600)
                self.assertAlmostEqual(flow.gain_db, gain, places=12)
                self.assertIsNone(flow.gesture)

    def test_follow_while_a_set_waits_for_its_read_back_credits_nothing(self):
        # The lead ends while an up step's set waits for its read-back. The next reading only tracks Windows: there
        # is no gain to credit it to, and the owner thread must not fail on it.
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 510)
        flow.follow(T0 + 600)
        try:
            actions = flow.reading(-13.5, 41.5, False, T0 + 700)
        except Exception as error:      # the owner thread must survive any input
            self.fail(f'a reading in follow mode after an unknown set failed: {error!r}')
        self.assertEqual((flow.windows_db, flow.gain_db, flow.readback, flow.gesture), (-13.5, None, None, None))
        self.assertEqual(logs('readback', actions), [])
        flow.page(True, dict(MOMENT), -6.5, True, T0 + 800)
        flow.adopt({'appliedGainDb': -6.5, 'store': {'levels': {'spk': -20.0}}}, T0 + 800)
        self.assertEqual((flow.gain_db, flow.heard_db, flow.level_db), (-6.5, -20.0, -20.0))

    def test_a_device_change_or_an_unknown_reading_ends_the_wait(self):
        for end in ('device', 'unknown reading'):
            with self.subTest(end):
                flow = leading(db=-7.5, pct=60.0, level=-13.5)
                step = of(F.SetWindows, flow.tick(T0 + 250))[0]
                flow.set_result(step, 'unknown', None, None, T0 + 260)
                if end == 'device':
                    flow.device('spk', -8.0, 58.5, False, 0.0, T0 + 300)
                else:
                    flow.reading(None, None, False, T0 + 300)
                    flow.reading(-8.0, 58.5, False, T0 + 400)       # a new baseline, not the step's read-back
                self.assertIsNone(flow.readback)
                self.assertEqual((flow.gain_db, flow.windows_db, flow.gesture), (-6.0, -8.0, None))

    def test_the_first_known_reading_after_windows_was_unknown_clamps(self):
        # The fourth review of #282 (probe_new B and B2): a raise came back 'unknown' and the owner's read-back failed
        # too, so the wait ended with Windows unknown. The next reading only tracked Windows, and what the raise gave
        # beyond its target stayed over the level while the music played. That reading now clamps (R7), as a device
        # change does: it is a new baseline, not the listener's change.
        db0 = db_of(10)
        flow = leading(gain=0.0, level=db0 + 2.0, db=db0, pct=10.0)
        tap = of(F.SetWindows, flow.key_up(T0 + 1_000)[0])[0]
        flow.set_result(tap, 'unknown', None, None, T0 + 1_010)
        flow.reading(None, None, False, T0 + 1_020)
        self.assertAlmostEqual(tap.target_db, db0 + 2.0, places=12)   # a third under 1 dB: all the way (#354)
        landed = db_of(math.ceil(pct_of(tap.target_db)) + 1)             # whole percent, overshooting
        self.assertGreater(landed - tap.target_db, 1.0)
        done = flow.reading(landed, pct_of(landed), False, T0 + 5_000)
        self.assertAlmostEqual(flow.heard_db, db0 + 2.0, places=12)
        self.assertEqual((flow.gesture, logs('clamp', done)[0]['why']), (None, 'windows known'))
        db0 = db_of(30)
        flow = leading(gain=-6.0, level=db0 - 6.0, db=db0, pct=30.0)
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 510)
        flow.reading(None, None, False, T0 + 520)
        landed = db_of(math.ceil(pct_of(step.target_db)) + 1)
        flow.reading(landed, pct_of(landed), False, T0 + 5_000)
        self.assertAlmostEqual(flow.heard_db, db0 - 6.0, places=12)
        done = []
        for t in range(5_250, 20_000, 250):
            done += flow.tick(T0 + t)
            report(flow, T0 + t)
        self.assertLessEqual(flow.heard_db, db0 - 6.0 + 1e-9)
        self.assertEqual((of(F.Like, done), flow.level_db), ([], db0 - 6.0))
        # A device with no reading, then a reading of the same device: Windows rose while the flow could not see it.
        flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
        flow.device('spk', None, None, False, 0.0, T0 + 100)
        flow.reading(-7.0, pct_of(-7.0), False, T0 + 200)
        self.assertEqual((flow.gain_db, flow.heard_db, flow.gesture), (-9.0, -16.0, None))
        # Below the level the new baseline changes nothing.
        flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
        flow.reading(None, None, False, T0 + 100)
        flow.reading(-12.0, pct_of(-12.0), False, T0 + 200)
        self.assertEqual((flow.gain_db, flow.heard_db), (-6.0, -18.0))
        # The new baseline takes the reading's mute state and percent, whichever the failed read said (the fifth
        # review of #282): a stale mute or no percent would count the music as silent, or as heard while muted.
        for failed, now_muted in ((False, True), (True, False)):
            with self.subTest(failed_read_muted=failed, muted=now_muted):
                flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
                flow.reading(None, None, failed, T0 + 100)
                self.assertEqual((flow.muted, flow.windows_pct), (failed, None))
                flow.reading(-11.0, 46.0, now_muted, T0 + 200)
                self.assertEqual((flow.muted, flow.windows_pct, flow.audible), (now_muted, 46.0, not now_muted))

    def test_a_read_back_beyond_a_raise_on_a_coarse_endpoint_comes_off_the_gain(self):
        # The third review of #282 (probe_overshoot): an endpoint that reports a fine increment but lands on whole
        # percent, or one with 2% steps and no increment. A tap's or an up step's read-back went further than the
        # rounding the flow allowed, and the rest was booked as the listener's raise: louder music, a false hand like
        # and a raised level with nobody touching anything. Now all beyond the target comes off the gain.
        db0 = db_of(10)
        for inc, grid in ((0.03125, 1), (0.0, 2)):
            with self.subTest(kind='tap', inc=inc, grid=grid):
                flow = leading(gain=0.0, level=db0 + 2.0, db=db0, pct=10.0, inc=inc)
                actions, said = flow.key_up(T0 + 1_000)
                tap = of(F.SetWindows, actions)[0]
                flow.set_result(tap, 'unknown', None, None, T0 + 1_010)
                pct = float(grid * math.ceil(pct_of(tap.target_db) / grid))
                done = flow.reading(db_of(pct), pct, False, T0 + 1_020)
                self.assertGreater(db_of(pct) - tap.target_db, 0.5, 'it went well beyond what the tap asked')
                self.assertAlmostEqual(flow.heard_db, tap.target_db, places=12)
                self.assertIsNone(flow.gesture)
                # The tap's own like comes with its read-back, of the part it asked, never of what went beyond.
                self.assertEqual(of(F.Like, done), [F.Like('key', moment_at(1_000), tap.target_db - tap.basis_db,
                                                           tap.target_db, 0.0, tap.target_db)])
                done = flow.tick(T0 + 5_100)
                self.assertEqual((of(F.Like, done), flow.level_db), ([], db0 + 2.0))
        db0 = db_of(40)
        for inc, grid in ((0.03125, 1), (0.0, 2)):
            with self.subTest(kind='step_up', inc=inc, grid=grid):
                flow = leading(gain=-6.0, level=db0 - 6.0, db=db0, pct=40.0, inc=inc)
                flow.tick(T0 + 250)
                report(flow, T0 + 300)
                step = of(F.SetWindows, flow.tick(T0 + 500))[0]
                flow.set_result(step, 'unknown', None, None, T0 + 510)
                pct = float(grid * math.ceil(pct_of(step.target_db) / grid))
                done = flow.reading(db_of(pct), pct, False, T0 + 520)
                self.assertAlmostEqual(flow.heard_db, db0 - 6.0, places=12)
                self.assertEqual((flow.gesture, flow.pending), (None, None))
                done += flow.tick(T0 + 4_600)
                self.assertEqual((of(F.Like, done), flow.level_db), ([], db0 - 6.0))

    def test_a_hand_raise_before_a_down_steps_read_back_is_taken_off_the_gain(self):
        # Windows read back above where the step started: heard ends no higher than before the step. A raise the
        # listener made in that window is not seen as theirs (the accepted cost of the read-back rule).
        db0 = db_of(60)
        flow = leading(db=db0, pct=60.0, level=db0 - 6.0, inc=0.25)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 260)
        flow.reading(step.target_db + 1.0, pct_of(step.target_db + 1.0), False, T0 + 300)
        self.assertAlmostEqual(flow.gain_db, -6.5, places=12)
        self.assertAlmostEqual(flow.heard_db, db0 - 6.0, places=12)
        self.assertIsNone(flow.gesture)
        flow.tick(T0 + 4_400)
        self.assertEqual(flow.level_db, db0 - 6.0)

    def test_a_steps_read_back_also_says_whether_windows_is_muted(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 260)
        flow.reading(-8.0, 58.5, True, T0 + 300)
        self.assertEqual((flow.muted, flow.audible, flow.gesture), (True, False, None))

    def test_a_page_swap_while_a_set_waits_for_its_read_back(self):
        # The third review of #282 (probe_wait_swap): an up step's set came back 'unknown', then the page swapped in
        # place. follow() ends the wait, so the new lead entry clamps with the owner's fresh reading: heard is at the
        # level, not 0.5 dB over it because the new page plays the gain from before the step.
        flow = leading(gain=-6.0, level=-20.0, db=-14.0, pct=pct_of(-14.0))
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 510)
        flow.follow(T0 + 600)
        self.assertEqual((flow.readback, flow.windows_db), (None, None), 'Windows is unknown until it is read')
        flow.reading(step.target_db, pct_of(step.target_db), False, T0 + 610)       # the owner's read-back
        flow.page(True, dict(MOMENT), -6.0, True, T0 + 700)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': -20.0}}}, T0 + 700)
        self.assertEqual((flow.heard_db, flow.gain_db, flow.gesture), (-20.0, -6.5, None))
        # A read-back that comes only after the new lead entry (the owner did not read at once) is no listener's
        # change either: Windows was unknown, so no gesture opens, no like and no level. The lead entry could not
        # clamp without Windows, so that reading does (R7): heard is at the level at once, not 0.5 dB over it until
        # the next silence (the fourth review of #282).
        flow = leading(gain=-6.0, level=-20.0, db=-14.0, pct=pct_of(-14.0))
        flow.tick(T0 + 250)
        report(flow, T0 + 300)
        step = of(F.SetWindows, flow.tick(T0 + 500))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 510)
        flow.follow(T0 + 600)
        flow.page(True, dict(MOMENT), -6.0, True, T0 + 700)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': -20.0}}}, T0 + 700)
        done = flow.reading(step.target_db, pct_of(step.target_db), False, T0 + 800)
        self.assertEqual((flow.heard_db, flow.gain_db, flow.gesture), (-20.0, -6.5, None))
        done += flow.tick(T0 + 4_900)
        self.assertEqual((of(F.Like, done), flow.level_db), ([], -20.0))

    def test_a_read_back_after_a_page_swaps_lead_entry_keeps_heard_from_before_the_swap(self):
        # The ninth review of #282 (probe9 PA): 1.306 dB of older excess at 70% while the music plays, a down step's set
        # comes back 'unknown', and the page swaps itself in place before the owner reads Windows again (a slow
        # reacquire): follow() ends the wait with Windows unknown, as a failed re-read does, then the new page's lead
        # entry at the same gain, then the read-back. Its clamp took 0.806 dB of older excess off while the music
        # played. While the music may sound, that reading keeps heard as the flow planned it (the step's target with
        # the gain): only the step's own lowering stays off (follow() ended the wait before the gain made it up: an
        # accepted cost), and the excess comes off at the next pause, never heard. The same with the new page's hello
        # report right before its lead entry, or right after it (the tenth review of #282: that report ended the
        # swap's heard, and the 0.806 dB came off again). A read-back that says Windows is muted is silence: it clamps
        # to the level at once.
        for case in ('adopt, read-back', 'report, adopt, read-back', 'adopt, report, read-back', 'muted read-back'):
            with self.subTest(case=case):
                flow, t = older_excess(70.0)
                level = flow.level_db
                step, t = next_step(flow, t, 'step_down')
                heard, gain, want = flow.heard_db, flow.gain_db, step.basis_db - step.target_db
                self.assertAlmostEqual(heard - level, 1.306, places=3)
                self.assertAlmostEqual(want, F.MOVE_STEP_DB, places=12)
                flow.set_result(step, 'unknown', None, None, t)
                flow.follow(t + 5)
                self.assertEqual((flow.readback, flow.windows_db), (None, None))
                if case == 'report, adopt, read-back':
                    flow.page(True, dict(MOMENT), gain, True, t + 10)
                done = flow.adopt({'appliedGainDb': gain, 'store': {'levels': dict(flow.levels)}}, t + 10)
                if case == 'adopt, report, read-back':
                    done += flow.page(True, dict(MOMENT), gain, True, t + 10)
                done += flow.reading(step.target_db, pct_of(step.target_db), case == 'muted read-back', t + 20)
                if case == 'muted read-back':
                    self.assertEqual([c['why'] for c in logs('clamp', done)], ['windows known'])
                    self.assertAlmostEqual(flow.heard_db, level, places=12)
                    continue
                self.assertEqual((logs('clamp', done), flow.gain_db, flow.gesture), ([], gain, None))
                self.assertAlmostEqual(flow.heard_db, heard - want, places=12)
                flow.page(False, dict(MOMENT), gain, True, t + 400)
                done = flow.tick(t + 500)
                self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
                self.assertAlmostEqual(flow.heard_db, level, places=12)

    def test_a_late_read_back_after_follow_with_a_paused_hello_clamps_to_the_level_at_once(self):
        # The eleventh review of #282: follow() ended a down step's wait, the new page's lead entry kept heard as the
        # flow planned it (the swap's heard), and its hello right after adopt() says the music is paused. The read-back
        # then clamps to the level at once: the music is known silent, so heard as planned is not kept. Kept unless
        # Windows was muted, it waited for the next tick.
        flow, t = older_excess(70.0)
        level = flow.level_db
        step, t = next_step(flow, t, 'step_down')
        gain = flow.gain_db
        flow.set_result(step, 'unknown', None, None, t)
        flow.follow(t + 5)
        done = flow.adopt({'appliedGainDb': gain, 'store': {'levels': dict(flow.levels)}}, t + 10)
        self.assertEqual((logs('clamp', done), flow.gain_db), ([], gain))
        flow.page(False, {**MOMENT, 'playing': False}, gain, True, t + 10)
        done = flow.reading(step.target_db, pct_of(step.target_db), False, t + 20)
        self.assertEqual([c['why'] for c in logs('clamp', done)], ['windows known'])
        self.assertAlmostEqual(flow.heard_db, level, places=12)

    def test_a_page_swap_while_an_up_steps_set_waits_for_its_read_back_is_never_an_audible_drop(self):
        # The tenth review of #282 (PU, PU2, PU3): 1.306 dB of older excess at 30% while the music plays, a return up
        # step's set comes back 'unknown' (its gain went down first, and the page plays that), and the page swaps
        # itself in place before the owner reads Windows again. Heard as the flow planned it is the step's target with
        # the lowered gain: heard before the step. Taken from the step's start, 0.5 dB came off at the read-back (PU),
        # at the lead entry when the read-back came while following (PU2), and 1.306 dB with the hello's report right
        # after adopt() (PU3). Now nothing comes off, in either order of the hello, and the excess comes off at the
        # next pause, never heard.
        for case in ('adopt, read-back', 'hello, adopt, read-back', 'adopt, hello, read-back', 'read-back, adopt'):
            with self.subTest(case=case):
                flow, t = older_excess(30.0)
                level = flow.level_db
                step, t = next_step(flow, t, 'step_up')
                gain = flow.gain_db
                planned = step.target_db + gain
                self.assertAlmostEqual(planned - level, 1.306, places=3)
                flow.set_result(step, 'unknown', None, None, t)
                done = flow.follow(t + 5)
                if case == 'read-back, adopt':
                    done += flow.reading(step.target_db, pct_of(step.target_db), False, t + 8)
                if case.startswith('hello'):
                    done += flow.page(True, dict(MOMENT), gain, True, t + 10)
                done += flow.adopt({'appliedGainDb': gain, 'store': {'levels': dict(flow.levels)}}, t + 10)
                if case.startswith('adopt, hello'):
                    done += flow.page(True, dict(MOMENT), gain, True, t + 10)
                if case != 'read-back, adopt':
                    done += flow.reading(step.target_db, pct_of(step.target_db), False, t + 20)
                self.assertEqual([c for c in logs('clamp', done) if c['from_db'] - c['to_db'] > 1e-9], [])
                self.assertAlmostEqual(flow.heard_db, planned, places=9)
                self.assertEqual((flow.gesture, flow.level_db), (None, level))
                flow.page(False, dict(MOMENT), flow.gain_db, True, t + 400)
                done = flow.tick(t + 500)
                self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
                self.assertAlmostEqual(flow.heard_db, level, places=9)

    def test_a_louder_new_page_while_a_down_steps_set_waits_for_its_read_back_comes_off_at_lead_entry(self):
        # The tenth review of #282. PL (probe10b): probe9 PA with a new page that plays 0.4 dB louder. Heard before the
        # swap was taken from the down step's start, one step too high, and the louder page stayed 0.4 dB over what
        # was really heard. PG (probe10c): heard at the level, a new page 6 dB louder; with no Windows to clamp with,
        # the lead entry took nothing off, and heard sat 5.5 dB over the level until the read-back. Now the lead entry
        # clamps with the step's target, Windows as the flow planned it: only what the new page adds over both heard
        # before the swap and the level comes off, at once, in either order of the hello, and the read-back takes
        # nothing more. The step's own lowering is not made up (an accepted cost).
        for name, pct, louder in (('PL', 70.0, 0.4), ('PG', 70.0, 6.0)):
            for order in ('hello, adopt', 'adopt, hello'):
                with self.subTest(name=name, order=order):
                    if name == 'PL':
                        flow, t = older_excess(pct)
                    else:
                        flow, t = leading(gain=-12.0, level=db_of(pct) - 12.0, db=db_of(pct), pct=pct), T0
                    level = flow.level_db
                    step, t = next_step(flow, t, 'step_down')
                    gain = flow.gain_db
                    real = step.target_db + gain            # Windows went down; the gain has not made it up yet
                    flow.set_result(step, 'unknown', None, None, t)
                    done = flow.follow(t + 5)
                    if order == 'hello, adopt':
                        done += flow.page(True, dict(MOMENT), gain + louder, True, t + 10)
                    done += flow.adopt({'appliedGainDb': gain + louder, 'store': {'levels': dict(flow.levels)}}, t + 10)
                    if order == 'adopt, hello':
                        done += flow.page(True, dict(MOMENT), gain + louder, True, t + 10)
                    self.assertEqual([c['why'] for c in logs('clamp', done) if c['from_db'] - c['to_db'] > 1e-9],
                                     ['lead entry'])
                    expect = real if name == 'PL' else level
                    self.assertAlmostEqual(step.target_db + flow.gain_db, expect, places=9)
                    for now in range(t + 250, t + 2_001, 250):
                        done = flow.tick(now)
                        self.assertEqual(logs('clamp', done), [])
                    done = flow.reading(step.target_db, pct_of(step.target_db), False, t + 2_000)
                    self.assertEqual([c for c in logs('clamp', done) if c['from_db'] - c['to_db'] > 1e-9], [])
                    self.assertAlmostEqual(flow.heard_db, expect, places=9)

    def test_a_page_swap_while_an_up_step_waits_for_the_page_gives_its_gain_back_first(self):
        # The tenth review of #282 (probe10 PW): a return up step lowered the gain and waits for the page to play it,
        # and the page swaps itself in place before the old page played it. Heard before the swap is the old page's,
        # with the gain from before the step: that gain goes back first, as at the step's deadline, so a new page that
        # plays it keeps it, and older excess comes off at the next pause (PW-a: 0.5 dB came off at the lead entry
        # while the music played). A new page that plays the published lowered gain (it took it from the store) keeps
        # that, and the music ends one step quieter, never louder (PW-b with older excess, PW-d at the level): the flow
        # cannot tell that the old page never played it. That is the accepted cost left; an owner that passes the
        # gain from before the step at the lead entry avoids it.
        for name, excess, plays in (('PW-a', True, 'old'), ('PW-b', True, 'lowered'), ('PW-c', False, 'old'),
                                    ('PW-d', False, 'lowered')):
            with self.subTest(name):
                if excess:
                    flow, t = older_excess(30.0)
                else:
                    flow, t = leading(gain=-6.0, level=db_of(30) - 6.0, db=db_of(30), pct=30.0), T0
                level = flow.level_db
                while True:
                    t += 250
                    old = flow.gain_db
                    actions = flow.tick(t)
                    if flow.pending is not None and flow.pending['kind'] == 'up':
                        break                       # the gain went down; the old page has not played it yet
                    perform(flow, actions, t)
                    report(flow, t)
                lowered, want, windows = flow.gain_db, flow.pending['want'], flow.windows_db
                self.assertAlmostEqual(old - lowered, want, places=12)
                before = windows + old                # what the old page plays
                flow.follow(t + 5)
                new = old if plays == 'old' else lowered
                flow.page(True, dict(MOMENT), new, True, t + 10)
                done = flow.adopt({'appliedGainDb': new, 'store': {'levels': dict(flow.levels)}}, t + 10)
                self.assertEqual([c for c in logs('clamp', done) if c['from_db'] - c['to_db'] > 1e-9], [])
                self.assertAlmostEqual(flow.heard_db, before if plays == 'old' else before - want, places=9)
                self.assertLessEqual(flow.heard_db, before + 1e-9)
                flow.page(False, dict(MOMENT), flow.gain_db, True, t + 400)
                flow.tick(t + 500)
                self.assertAlmostEqual(flow.heard_db, min(level, before if plays == 'old' else before - want), places=9)

    def test_changed_takes_the_mute_state_read_with_it(self):
        # The third review of #284: between the step's basis and its set the listener muted and lowered Windows. The
        # 'changed' result carries muted; judged with the flow's older 'not muted', the lowering set the level.
        flow = leading(db=-10.0, pct=52.0, level=-16.0, inc=0.75)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        self.assertEqual(step, F.SetWindows(-10.75, -10.0, 'step_down'))
        flow.set_result(step, 'changed', -16.0, 35.0, T0 + 260, muted=True)
        flow.reading(-16.0, 35.0, True, T0 + 300)
        self.assertEqual((flow.muted, flow.gesture['sounded']), (True, False))
        flow.tick(T0 + 4_300)
        self.assertEqual(flow.level_db, -16.0, 'a change made while muted is not heard')
        # The mirror: a hold step taken while muted, and the listener unmuted and raised Windows before its set.
        flow = leading(db=-10.0, pct=50.0, level=-16.0, muted=True)
        hold = of(F.SetWindowsPct, flow.key_down('h1', T0 + 1_000))[0]
        flow.key_cancel('h1', T0 + 1_010)
        flow.set_result(hold, 'changed', -8.0, 57.0, T0 + 1_020, muted=False)
        done = flow.tick(T0 + 5_100)
        self.assertEqual([like.source for like in of(F.Like, done)], ['hand'])
        self.assertEqual(flow.level_db, -14.0)
        # None keeps the mute state the flow had.
        flow = leading(db=-10.0, pct=52.0, level=-16.0, inc=0.75)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'changed', -12.0, 47.0, T0 + 260)
        self.assertEqual((flow.muted, flow.gesture['sounded']), (False, True))


class LeadEntry(unittest.TestCase):
    """adopt: lead entry from the active page's report; the page's localStorage is the one store."""

    def test_an_old_store_gives_the_gain_and_the_current_devices_level(self):
        flow = F.Flow(T0)
        flow.device('spk', -10.0, 50.0, False, 0.0, T0)
        flow.page(True, dict(MOMENT), None, True, T0)
        actions = flow.adopt({'appliedGainDb': None, 'store': {'gainDb': -7.5, 'ceilingDb': -14.0}}, T0 + 5)
        self.assertEqual(plain(actions), [F.Publish()])
        self.assertTrue(flow.lead)
        self.assertEqual((flow.gain_db, flow.applied_db, flow.levels), (-7.5, None, {'spk': -14.0}))
        self.assertEqual((flow.raise_times, flow.last_drain_at), ([], T0 + 5))

    def test_the_gain_the_page_plays_wins_and_stays_between_minus_40_and_0(self):
        for applied, gain in ((-9.0, -9.0), (3.0, 0.0), (-55.0, -40.0), (None, -7.5), (True, -7.5)):
            with self.subTest(applied=applied):
                flow = F.Flow(T0)
                flow.adopt({'appliedGainDb': applied, 'store': {'gainDb': -7.5}}, T0)
                self.assertEqual(flow.gain_db, gain)

    def test_nan_missing_and_wrong_values_are_ignored(self):
        nan = float('nan')
        flow = F.Flow(T0)
        flow.device('spk', -10.0, 50.0, False, 0.0, T0)
        flow.page(True, dict(MOMENT), None, True, T0)
        store = {'gainDb': nan, 'ceilingDb': float('inf'),
                 'levels': {'spk': nan, 'hp': -12.0, 'tv': 'loud', 'pc': True},
                 'raiseTimes': [T0 - 5, nan, 'x', None, True], 'lastDrainAt': nan}
        flow.adopt({'appliedGainDb': nan, 'store': store}, T0 + 50)
        self.assertEqual(flow.gain_db, 0.0)
        self.assertEqual(flow.levels, {'hp': -12.0})
        self.assertEqual(flow.raise_times, [T0 - 5])
        self.assertEqual(flow.last_drain_at, T0 + 50)
        for report_ in ({}, {'store': None}, {'appliedGainDb': 'x', 'store': []}, None):
            with self.subTest(report=report_):
                flow = F.Flow(T0)
                flow.adopt(report_, T0)
                self.assertEqual((flow.gain_db, flow.levels, flow.raise_times, flow.last_drain_at),
                                 (0.0, {}, [], T0))
        flow = F.Flow(T0)
        flow.adopt({'store': {'raiseTimes': 5, 'levels': [1], 'lastDrainAt': T0 + 1}}, T0)
        self.assertEqual((flow.raise_times, flow.levels, flow.last_drain_at), ([], {}, T0))

    def test_the_store_carries_raises_and_the_drain_time(self):
        flow = F.Flow(T0)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'raiseTimes': [T0 - 2_000], 'lastDrainAt': T0 - 500}}, T0)
        self.assertEqual((flow.raise_times, flow.last_drain_at), ([T0 - 2_000], T0 - 500))

    def test_times_from_a_clock_that_restarted_are_not_flow_time(self):
        # The store outlived a reboot: its times lie ahead of the new clock. A raise time there would slow the drain
        # (R2) until the clock reached it, and a drain time there would stop the drain; both start afresh.
        flow = F.Flow(T0)
        flow.adopt({'appliedGainDb': -6.0,
                    'store': {'raiseTimes': [T0 - 2_000, T0 + 1, T0 + 86_400_000], 'lastDrainAt': T0 + 1}}, T0)
        self.assertEqual((flow.raise_times, flow.last_drain_at), ([T0 - 2_000], T0))

    def test_adopt_again_while_leading_is_never_louder(self):
        flow = leading()
        flow.adopt({'appliedGainDb': -4.0, 'store': {'levels': {'spk': -3.0, 'hp': -9.0}}}, T0 + 100)
        self.assertEqual(flow.gain_db, -6.0)
        self.assertEqual(flow.levels, {'spk': -16.0, 'hp': -9.0})
        flow.adopt({'appliedGainDb': -8.0, 'store': {}}, T0 + 200)
        self.assertEqual(flow.gain_db, -8.0)
        # Heard well under the level, so the lead entry clamp cannot hide a re-adopt that takes the louder gain.
        flow = leading(gain=-6.0, level=-10.0, db=-10.0)
        flow.adopt({'appliedGainDb': -4.0, 'store': {}}, T0 + 100)
        self.assertEqual((flow.gain_db, flow.heard_db), (-6.0, -16.0))

    def test_a_re_adopt_settles_an_open_gesture_first_and_never_drops_it(self):
        flow = leading()
        flow.reading(-8.0, 52.0, False, T0 + 500)                  # +2 dB while it sounds
        done = flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': -16.0}}}, T0 + 1_000)
        self.assertEqual([like.net_db for like in of(F.Like, done)], [2.0])
        self.assertEqual((flow.level_db, flow.heard_db), (-14.0, -14.0), "the flow's own level wins over the store")

    def test_a_re_adopt_clamps_only_to_a_level_the_flow_had_none_for(self):
        # The store fills only a device the flow has no level for, and the clamp brings heard down to that level: at
        # once while the music is paused, and while it may sound at the next pause, by the silence clamp, never heard
        # (a re-adopt while the music may sound keeps heard just before it; the eighth review of #282).
        for sounding in (False, True):
            with self.subTest(sounding=sounding):
                flow = leading(level=None, sounding=sounding)      # no level yet for this device
                done = flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': -20.0}}}, T0 + 100)
                self.assertEqual(flow.level_db, -20.0)
                if sounding:
                    self.assertEqual((flow.gain_db, flow.heard_db, logs('clamp', done)), (-6.0, -16.0, []))
                    flow.page(False, dict(MOMENT), -6.0, True, T0 + 200)
                    done = flow.tick(T0 + 250)
                    self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
                self.assertEqual((flow.level_db, flow.gain_db, flow.heard_db), (-20.0, -10.0, -20.0))

    def test_a_re_adopt_while_the_music_may_sound_is_never_an_audible_drop(self):
        # The eighth review of #282 (probe_swap_more P2): 1.306 dB of older excess while the music plays, then a page
        # swap that reaches the flow as a re-adopt (no follow() first: the new page's report came first, or the old
        # page's leaving message was lost). The lead entry clamp took the excess off at once while the music played.
        # While the music may sound, heard just before the re-adopt stays, also while a failed read left Windows
        # unknown and from a new page that plays louder (its gain is never taken); the excess comes off at the next
        # pause, by the silence clamp, which is never heard.
        for gap in (False, True):
            for case in ('same gain', 'report first', 'louder page'):
                with self.subTest(gap=gap, case=case):
                    flow, t = older_excess(50.0)
                    level, heard, db, gain = flow.level_db, flow.heard_db, flow.windows_db, flow.gain_db
                    self.assertAlmostEqual(heard, -15.025, places=3)
                    done = flow.reading(None, None, False, t + 10) if gap else []
                    applied = gain + (4.0 if case == 'louder page' else 0.0)
                    if case == 'report first':
                        done += flow.page(True, dict(MOMENT), applied, True, t + 20)
                    done += flow.adopt({'appliedGainDb': applied, 'store': {'levels': dict(flow.levels)}}, t + 30)
                    self.assertEqual((flow.gain_db, logs('clamp', done)), (gain, []))
                    if gap:
                        done = flow.reading(db, pct_of(db), False, t + 300)
                        self.assertEqual(logs('clamp', done), [])
                    self.assertAlmostEqual(flow.heard_db, heard, places=12)
                    flow.page(False, dict(MOMENT), flow.gain_db, True, t + 400)
                    done = flow.tick(t + 500)
                    self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
                    self.assertAlmostEqual(flow.heard_db, level, places=12)
        # While the music is known silent nothing of the clamp is heard, so a re-adopt clamps to the level at once:
        # the page paused, Windows muted, or Windows under 2% (here with a store that fills a lower level).
        for case in ('paused', 'muted'):
            with self.subTest(case=case):
                flow, t = older_excess(50.0)
                level, db, pct, gain = flow.level_db, flow.windows_db, flow.windows_pct, flow.gain_db
                if case == 'paused':
                    flow.page(False, dict(MOMENT), gain, True, t + 10)
                else:
                    flow.reading(db, pct, True, t + 10)
                done = flow.adopt({'appliedGainDb': gain, 'store': {}}, t + 30)
                self.assertEqual([c['why'] for c in logs('clamp', done)], ['lead entry'])
                self.assertAlmostEqual(flow.heard_db, level, places=12)
        with self.subTest(case='under 2%'):
            flow = leading(gain=-6.0, level=None, db=db_of(1.9), pct=1.9)
            done = flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': -70.0}}}, T0 + 100)
            self.assertEqual([c['why'] for c in logs('clamp', done)], ['lead entry'])
            self.assertAlmostEqual(flow.heard_db, -70.0, places=12)

    def test_a_re_adopt_while_a_down_steps_set_waits_for_its_read_back_is_never_an_audible_drop(self):
        # The eleventh review of #282 (probe11b): older excess at 70% while the music plays, a down step's set comes
        # back 'unknown', and another page takes over at the same gain (a re-adopt) before the read-back, which the
        # owner may defer after nested 'unknown' sets. Heard just before the re-adopt was taken by the set's target,
        # while the clamp measures by Windows as read (still the step's start): one step low, and the clamp took 0.45
        # and 0.5 dB of older excess off while the music played. Measured as the clamp measures, nothing comes off;
        # the read-back makes the step up to heard before it, and the excess comes off at the next pause.
        for raises in (1, 3):
            with self.subTest(raises=raises):
                flow, t = older_excess(70.0, raises)
                level = flow.level_db
                step, t = next_step(flow, t, 'step_down')
                gain, basis = flow.gain_db, step.basis_db
                flow.set_result(step, 'unknown', None, None, t)
                true = step.target_db + gain              # the set went through; the gain makes it up at the read-back
                done = flow.adopt({'appliedGainDb': gain, 'store': {'levels': dict(flow.levels)}}, t + 50)
                self.assertEqual([c for c in logs('clamp', done) if c['from_db'] - c['to_db'] > 1e-9], [])
                self.assertAlmostEqual(step.target_db + flow.gain_db, true, places=9)
                flow.reading(step.target_db, pct_of(step.target_db), False, t + 100)          # the late read-back
                self.assertAlmostEqual(flow.heard_db, basis + gain, places=9)
                self.assertGreater(flow.heard_db, level + 0.4)
                flow.page(False, dict(MOMENT), flow.gain_db, True, t + 400)
                done = flow.tick(t + 500)
                self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
                self.assertAlmostEqual(flow.heard_db, level, places=9)

    def test_adopt_clears_gesture_pending_hold_stuck_and_rest(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -7.5, 60.0, T0 + 250)       # the endpoint ignored it: stuck 1
        step = of(F.SetWindows, flow.tick(T0 + 2_250))[0]
        flow.set_result(step, 'failed', None, None, T0 + 2_250)    # a rest
        flow.reading(-7.0, 61.0, False, T0 + 2_300)
        flow.key_down('h1', T0 + 2_400)
        self.assertEqual((flow.stuck, flow.rest_until), (1, T0 + 32_250))
        self.assertIsNotNone(flow.gesture)
        self.assertIsNotNone(flow.hold)
        flow.adopt({'appliedGainDb': -6.0, 'store': {}}, T0 + 2_500)
        self.assertEqual((flow.gesture, flow.pending, flow.hold, flow.stuck, flow.rest_until),
                         (None, None, None, 0, T0 + 2_500))


    def test_a_restart_under_a_sounding_page_keeps_heard_as_the_page_last_played_it(self):
        # The second review of #285 (worker_restart, p2_worker_restart): the worker restarts while a track plays, and
        # the new flow's first lead entry clamped the sounding page to the stored level, so older excess (a hand raise
        # under RAISE_DB, or one the restart cut off before it settled) came off while the music played. The owner says
        # this lead entry follows a restart; the page's store holds the Windows dB and the device the earlier flow
        # last published. While Windows still reads that value on that device and the music may sound, heard as the
        # page last played it stays until the page's first report, in either order of the hello, and the excess
        # comes off at the next pause, never heard.
        db0 = db_of(50)
        level, played = db0 - 6.0, -5.55
        store = {'levels': {'spk': level}, 'gainDb': played, 'windowsDb': db0, 'deviceId': 'spk', 'raiseTimes': [],
                 'lastDrainAt': T0}

        def restart(order, windows=db0, applied=played, sounding=True, muted=False, restarted=True, store=store):
            flow = F.Flow(T0)
            flow.device('spk', windows, pct_of(windows), muted, 0.0, T0)
            done = []
            if order == 'hello, adopt':
                done += flow.page(sounding, dict(MOMENT), applied, True, T0 + 10)
            done += flow.adopt({'appliedGainDb': applied, 'store': store}, T0 + 10, restarted=restarted)
            if order == 'adopt, hello':
                done += flow.page(sounding, dict(MOMENT), applied, True, T0 + 10)
            return flow, done

        for order in ('hello, adopt', 'adopt, hello'):
            with self.subTest(order=order):
                flow, done = restart(order)
                self.assertEqual(logs('clamp', done), [])
                self.assertEqual((flow.gain_db, flow.level_db), (played, level))
                self.assertAlmostEqual(flow.heard_db - level, 0.45, places=12)
                done = []
                for now in range(T0 + 250, T0 + 2_001, 250):
                    done += flow.tick(now) + report(flow, now)
                self.assertEqual(logs('clamp', done), [])
                self.assertAlmostEqual(flow.heard_db - level, 0.45, places=12)
                flow.page(False, dict(MOMENT), flow.gain_db, True, T0 + 2_100)
                done = flow.tick(T0 + 2_250)
                self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
                self.assertAlmostEqual(flow.heard_db, level, places=12)
        # A hello right after the lead entry that says the music does not sound: the next tick clamps, never heard.
        flow, done = restart('adopt, hello', sounding=False)
        self.assertEqual(logs('clamp', done), [])
        done = flow.tick(T0 + 250)
        self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
        self.assertAlmostEqual(flow.heard_db, level, places=12)
        # Otherwise the lead entry clamps to the level as before, even while the music sounds.
        cases = {'not a restart (the default)': dict(restarted=False),
                 'Windows moved since the store (raised while nobody led)': dict(windows=db0 + 0.02),
                 'the store names another device': dict(store=dict(store, deviceId='hp')),
                 'the store names no Windows dB': dict(store={k: v for k, v in store.items() if k != 'windowsDb'}),
                 'the hello says the music does not sound': dict(sounding=False),
                 'muted': dict(muted=True),
                 'the page reports no applied gain': dict(applied=None)}
        for name, kw in cases.items():
            with self.subTest(name):
                flow, done = restart('hello, adopt', **kw)
                self.assertEqual([c['why'] for c in logs('clamp', done)], ['lead entry'])
                self.assertAlmostEqual(flow.heard_db, level, places=12)


    def test_a_restart_counts_only_at_a_lead_entry_from_follow_mode(self):
        # The eleventh review of #282: `restarted` says this lead entry is the first of a new Flow, so at a re-adopt it
        # never counts. The flow has no level for the device yet and no report has come; a re-adopt brings the store's
        # lower level with restarted=True. While the music is not known to sound, a re-adopt clamps to the level at
        # once; taken as a restart, heard as the page last played it stayed over that level.
        db0 = db_of(50)
        flow = F.Flow(T0)
        flow.device('spk', db0, 50.0, False, 0.0, T0)
        flow.adopt({'appliedGainDb': -6.0, 'store': {}}, T0 + 10)
        self.assertEqual((flow.lead, flow.level_db), (True, None))
        store = {'levels': {'spk': db0 - 8.0}, 'gainDb': -6.0, 'windowsDb': db0, 'deviceId': 'spk'}
        done = flow.adopt({'appliedGainDb': -6.0, 'store': store}, T0 + 20, restarted=True)
        self.assertEqual([c['why'] for c in logs('clamp', done)], ['lead entry'])
        self.assertAlmostEqual(flow.heard_db, db0 - 8.0, places=12)

    def test_a_restart_right_after_a_raise_made_in_silence_keeps_nothing_of_it(self):
        # The eleventh review of #282 (probe11 R1): the music pauses, the listener raises Windows from 30% to 60%, and
        # the worker restarts before the next tick, while the music plays again. The reading's Publish carried the
        # raise unclamped, the page stored it, and the restart kept it as heard as the page last played it: 9.8 dB
        # over the level. The raise's own reading clamps it now, so the store holds the clamped gain.
        db0 = db_of(30)
        flow = leading(gain=-6.0, level=db0 - 6.0, db=db0, pct=30.0)
        flow.page(False, {**MOMENT, 'playing': False}, -6.0, True, T0 + 100)
        done = flow.reading(db_of(60), 60.0, False, T0 + 200)
        self.assertIn(F.Publish(), done)
        st = flow.state()
        self.assertAlmostEqual(st['windowsDb'] + st['gainDb'], db0 - 6.0, places=12)
        store = {'levels': dict(st['levels']), 'gainDb': st['gainDb'], 'windowsDb': st['windowsDb'],
                 'deviceId': st['deviceId'], 'raiseTimes': [], 'lastDrainAt': T0}
        for order in ('hello, adopt', 'adopt, hello'):
            with self.subTest(order=order):
                new = F.Flow(T0 + 3_000)
                new.device('spk', db_of(60), 60.0, False, 0.0, T0 + 3_000)
                if order == 'hello, adopt':
                    new.page(True, dict(MOMENT), st['gainDb'], True, T0 + 3_010)
                new.adopt({'appliedGainDb': st['gainDb'], 'store': store}, T0 + 3_010, restarted=True)
                if order == 'adopt, hello':
                    new.page(True, dict(MOMENT), st['gainDb'], True, T0 + 3_010)
                self.assertAlmostEqual(new.heard_db, db0 - 6.0, places=12)

class FollowMode(unittest.TestCase):
    """follow: an old page runs its own flow, so this one forgets its gain and only tracks Windows."""

    def test_follow_forgets_the_gain_and_keeps_levels_raises_and_windows(self):
        flow = leading(raises=(T0 - 1,))
        flow.reading(-10.02, 49.9, False, T0 + 50)                 # a gesture too small to set anything
        actions = flow.follow(T0 + 100)
        self.assertEqual(plain(actions), [F.Publish()])
        self.assertEqual((flow.lead, flow.gain_db, flow.applied_db), (False, None, None))
        self.assertEqual((flow.gesture, flow.pending, flow.hold, flow.sounding), (None, None, None, False))
        self.assertEqual((flow.levels, flow.raise_times, flow.windows_db), ({'spk': -16.0}, [T0 - 1], -10.02))

    def test_follow_settles_an_open_gesture_so_a_page_swap_keeps_the_raise(self):
        # The page swaps itself in place half a second after a raise made while the music sounded. The raise settles
        # at follow and is published, so the new page's store carries it, and lead entry does not drop it.
        flow = leading()
        flow.reading(-8.0, 52.0, False, T0 + 500)
        done = flow.follow(T0 + 1_000)
        self.assertEqual([(like.source, like.net_db) for like in of(F.Like, done)], [('hand', 2.0)])
        self.assertEqual((flow.level_db, flow.raise_times), (-14.0, [T0 + 1_000]))
        self.assertLess(done.index(F.Publish()), len(done))
        flow.page(True, dict(MOMENT), -6.0, True, T0 + 1_200)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': dict(flow.levels)}}, T0 + 1_200)
        self.assertEqual(flow.heard_db, -14.0, 'no drop at the new page')

    def test_lead_entry_keeps_a_level_follow_just_settled_over_an_older_store(self):
        # The review of #282 (probe_b): a raise from 50% to 60% while the music plays, then the page swaps itself in
        # place. follow() settles the raise and publishes it, but the new page's store was written before that. Taking
        # the store's older level would drop heard 2.7 dB at once, while the music plays.
        raised = db_of(60) - 6.0
        for stored, level in ((db_of(50) - 6.0, raised), (raised, raised), (-20.0, -20.0)):
            with self.subTest(stored=stored):
                flow = leading(gain=-6.0, level=db_of(50) - 6.0, db=db_of(50), pct=50.0)
                flow.reading(db_of(60), 60.0, False, T0 + 1_000)
                flow.follow(T0 + 2_000)
                self.assertEqual(flow.level_db, raised)
                flow.page(True, dict(MOMENT), -6.0, True, T0 + 2_300)
                flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': stored}}}, T0 + 2_300)
                # A store with another value is newer still: another page's own flow set it while this one followed.
                # While the music may sound, the swap keeps heard as it was just before it (the seventh review of
                # #282), so a lower level comes at the next pause, by the silence clamp.
                self.assertEqual(flow.level_db, level)
                self.assertAlmostEqual(flow.heard_db, raised, places=12)
                flow.page(False, dict(MOMENT), flow.gain_db, True, T0 + 2_400)
                flow.tick(T0 + 2_500)
                self.assertAlmostEqual(flow.heard_db, min(level, raised), places=12)
        # Only for the next lead entry.
        flow = leading(gain=-6.0, level=db_of(50) - 6.0, db=db_of(50), pct=50.0)
        flow.reading(db_of(60), 60.0, False, T0 + 1_000)
        flow.follow(T0 + 2_000)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': raised}}}, T0 + 2_300)
        flow.follow(T0 + 3_000)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': db_of(50) - 6.0}}}, T0 + 3_300)
        self.assertEqual(flow.level_db, db_of(50) - 6.0)

    def test_a_second_follow_keeps_the_settled_level_for_the_next_lead_entry(self):
        # The third review of #282 (probe_follow): follow() called again while following wiped what the first call
        # settled, and the next lead entry took the store's older level: heard dropped 2.7 dB while the music played.
        raised = db_of(60) - 6.0
        flow = leading(gain=-6.0, level=db_of(50) - 6.0, db=db_of(50), pct=50.0)
        flow.reading(db_of(60), 60.0, False, T0 + 1_000)
        flow.follow(T0 + 2_000)
        flow.follow(T0 + 2_100)
        flow.page(True, dict(MOMENT), -6.0, True, T0 + 2_300)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': db_of(50) - 6.0}}}, T0 + 2_300)
        self.assertEqual((flow.level_db, flow.heard_db), (raised, raised))

    def test_the_settled_level_stays_after_a_device_change_while_following(self):
        # The level follow() settled is that device's, whichever device is current at the next lead entry.
        raised = db_of(60) - 6.0
        flow = leading(gain=-6.0, level=db_of(50) - 6.0, db=db_of(50), pct=50.0)
        flow.reading(db_of(60), 60.0, False, T0 + 1_000)
        flow.follow(T0 + 2_000)
        flow.device('hp', -20.0, 30.0, False, 0.0, T0 + 2_100)
        flow.page(True, dict(MOMENT), -6.0, True, T0 + 2_300)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': db_of(50) - 6.0, 'hp': -26.0}}}, T0 + 2_300)
        self.assertEqual(flow.levels, {'spk': raised, 'hp': -26.0})

    def test_a_store_value_for_a_device_follow_settled_from_none_is_newer(self):
        # The fourth review of #282 (probe_new C, seeds 91319 and 96071): follow() settled a first level for 'spk'
        # where there was none. A store whose own ceilingDb or '' level gives 'spk' a level holds a value for it, so
        # that value is newer (another page's flow set it) and wins; only a store with nothing at all for 'spk' leaves
        # follow's level. A stored '' level still moves to 'spk' and is not left behind for the next new device.
        def settled_from_none():
            flow = leading(gain=-6.0, level=None, db=db_of(40), pct=40.0, sounding=False)
            flow.reading(db_of(45), 45.0, False, T0 + 500)              # a move in silence opens the gesture
            flow.page(True, dict(MOMENT), -6.0, True, T0 + 600)
            flow.reading(db_of(60), 60.0, False, T0 + 700)              # a raise while the music sounds
            flow.follow(T0 + 1_000)
            self.assertEqual(flow.level_db, db_of(60) - 6.0)
            flow.page(True, dict(MOMENT), -6.0, True, T0 + 2_000)
            return flow
        for store, levels in (({'gainDb': -6.0, 'ceilingDb': -30.0}, {'spk': -30.0}),
                              ({'gainDb': -6.0, 'levels': {}, 'ceilingDb': -30.0}, {'spk': -30.0}),
                              ({'levels': {'': -25.0}}, {'spk': -25.0}),
                              ({'levels': {}}, {'spk': db_of(60) - 6.0})):
            with self.subTest(store=store):
                flow = settled_from_none()
                flow.adopt({'appliedGainDb': -6.0, 'store': store}, T0 + 2_000)
                self.assertEqual(flow.levels, levels)
                # While the music may sound, the swap keeps heard as it was just before it (the seventh review of
                # #282); at the next pause the silence clamp brings it to the store's level.
                self.assertAlmostEqual(flow.heard_db, db_of(60) - 6.0, places=12)
                flow.page(False, dict(MOMENT), flow.gain_db, True, T0 + 2_100)
                flow.tick(T0 + 2_200)
                self.assertLessEqual(flow.heard_db, flow.level_db + 1e-9)

    def test_a_level_settled_before_the_device_was_known_goes_to_the_device(self):
        # follow() settled the '' level (no device yet); the device became known while following, and the new page's
        # store still holds the '' level from before the settle. The settled level goes to the current device.
        flow = F.Flow(T0)
        flow.page(True, dict(MOMENT), -6.0, True, T0)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'': -16.0}}}, T0)
        flow.reading(db_of(50), 50.0, False, T0 + 100)
        flow.reading(db_of(60), 60.0, False, T0 + 500)                  # a raise while the music sounds
        flow.follow(T0 + 1_000)
        self.assertEqual(flow.levels, {'': db_of(60) - 6.0})
        flow.device('spk', db_of(60), 60.0, False, 0.0, T0 + 1_100)
        flow.page(True, dict(MOMENT), -6.0, True, T0 + 1_200)
        flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'': -16.0}}}, T0 + 1_200)
        self.assertEqual(flow.levels, {'spk': db_of(60) - 6.0})

    def test_an_in_place_page_swap_is_never_an_audible_drop(self):
        # The seventh review of #282 (probe_swap): 1.306 dB of older excess while the music plays, then the page swaps
        # itself in place (an auto_web deploy): follow(), then the new page's lead entry with the same gain and the
        # store holding the level, its first report before or after it, with Windows known or during a failed read.
        # The lead entry clamp took the excess off at once while the music played. While the music may sound, heard
        # just before the swap stays (also at a tick or a failed read before the first report); the excess comes off
        # at the next pause, by the silence clamp, which is never heard.
        for gap in (False, True):
            for order in ('adopt first', 'adopt, tick, report', 'adopt, failed read, report', 'page first'):
                with self.subTest(gap=gap, order=order):
                    flow, t = older_excess(50.0)
                    level, heard, db, gain = flow.level_db, flow.heard_db, flow.windows_db, flow.gain_db
                    self.assertAlmostEqual(heard, -15.025, places=3)
                    done = flow.reading(None, None, False, t + 10) if gap else []
                    done += flow.follow(t + 20)
                    swap = {'appliedGainDb': gain, 'store': {'levels': dict(flow.levels)}}
                    if order == 'page first':
                        done += flow.page(True, dict(MOMENT), gain, True, t + 30)
                        done += flow.adopt(swap, t + 30)
                    else:
                        done += flow.adopt(swap, t + 30)
                        if order == 'adopt, tick, report':
                            done += flow.tick(t + 100)
                        elif order == 'adopt, failed read, report':
                            done += flow.reading(None, None, False, t + 100)
                        done += flow.page(True, dict(MOMENT), gain, True, t + 150)
                    self.assertEqual((flow.gain_db, logs('clamp', done)), (gain, []))
                    done = flow.reading(db, pct_of(db), False, t + 300)
                    self.assertAlmostEqual(flow.heard_db, heard, places=12)
                    self.assertLess(max((c['from_db'] - c['to_db'] for c in logs('clamp', done)), default=0.0), 1e-9)
                    flow.page(False, dict(MOMENT), flow.gain_db, True, t + 400)
                    done = flow.tick(t + 500)
                    self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
                    self.assertAlmostEqual(flow.heard_db, level, places=12)

    def test_a_page_swap_while_the_music_is_silent_clamps_to_the_level(self):
        # While the music is known silent nothing of the clamp is heard, so lead entry clamps to the level: the music
        # paused before follow(), Windows was muted, or the new page's report before its lead entry says that it does
        # not sound. A device change while following leaves no heard to keep: the old device's is no measure of the
        # new one. A new page that plays 4 dB louder while the music may sound comes down to heard before the swap.
        for case in ('paused', 'muted', 'new page paused', 'device', 'louder'):
            with self.subTest(case=case):
                flow, t = older_excess(50.0)
                level, heard, gain = flow.level_db, flow.heard_db, flow.gain_db
                db, pct = flow.windows_db, flow.windows_pct
                if case == 'paused':
                    flow.page(False, dict(MOMENT), gain, True, t + 10)
                elif case == 'muted':
                    flow.reading(db, pct, True, t + 10)
                flow.follow(t + 20)
                applied, levels = gain + (4.0 if case == 'louder' else 0.0), dict(flow.levels)
                if case == 'new page paused':
                    flow.page(False, dict(MOMENT), applied, True, t + 25)
                elif case == 'device':
                    levels['hp'] = level - 6.0
                    flow.device('hp', db, pct, False, 0.0, t + 25)
                done = flow.adopt({'appliedGainDb': applied, 'store': {'levels': levels}}, t + 30)
                self.assertEqual([c['why'] for c in logs('clamp', done)], ['lead entry'])
                self.assertAlmostEqual(flow.heard_db, {'louder': heard, 'device': level - 6.0}.get(case, level),
                                       places=12)

    def test_a_page_swap_ends_with_the_first_report_after_the_lead_entry_or_15_s_without_one(self):
        # Heard before the swap is kept only until the new page's first report after its lead entry: after it, a
        # re-adopt while the music sounds keeps heard just before it, as any re-adopt does (the eighth review of
        # #282), and the excess comes off at the next pause. With no report at all, the music counts as silent 15 s
        # after the last one (SOUNDING_STALE_MS), and the excess comes off then, by the silence clamp.
        flow, t = older_excess(50.0)
        level, heard, gain = flow.level_db, flow.heard_db, flow.gain_db
        flow.follow(t + 20)
        flow.adopt({'appliedGainDb': gain, 'store': {'levels': dict(flow.levels)}}, t + 30)
        report(flow, t + 40)
        done = flow.adopt({'appliedGainDb': gain, 'store': {}}, t + 50)
        self.assertEqual((flow.gain_db, logs('clamp', done)), (gain, []))
        self.assertAlmostEqual(flow.heard_db, heard, places=12)
        flow.page(False, dict(MOMENT), gain, True, t + 60)
        done = flow.tick(t + 250)
        self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
        self.assertAlmostEqual(flow.heard_db, level, places=12)
        flow, t = older_excess(50.0)
        level, heard, gain = flow.level_db, flow.heard_db, flow.gain_db
        flow.follow(t + 20)
        done = flow.adopt({'appliedGainDb': gain, 'store': {'levels': dict(flow.levels)}}, t + 30)
        for now in range(t + 250, t + F.SOUNDING_STALE_MS, 250):
            done += flow.tick(now)
        self.assertEqual((flow.gain_db, logs('clamp', done)), (gain, []))
        self.assertAlmostEqual(flow.heard_db, heard, places=12)
        done = flow.tick(t + F.SOUNDING_STALE_MS)
        self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
        self.assertAlmostEqual(flow.heard_db, level, places=12)

    def test_a_page_swap_ends_15_s_after_follow_without_a_lead_entry_whatever_reports_come(self):
        # The eighth review of #282 (probe_s_life P3): heard before the swap belongs to an in-place swap. With no lead
        # entry 15 s (SOUNDING_STALE_MS) after follow(), it ends, also while the page goes on reporting in follow mode.
        # Kept through ten minutes of reports while following, it left the older excess on at the next lead entry, and
        # the rule that Windows raised while nobody led comes off at once held only for the raise. The next lead entry
        # clamps to the level then, even while the page reports that it sounds.
        def follow_for(ms, reports=True, raised=0.0):
            flow, t = older_excess(50.0)
            level, heard, gain, db = flow.level_db, flow.heard_db, flow.gain_db, flow.windows_db
            flow.follow(t + 10)
            for now in range(t + 250, t + ms + 1, 250):
                flow.tick(now)
                if reports and (now - t) % 5_000 == 0:
                    flow.page(True, dict(MOMENT), gain, True, now)
            if raised:
                flow.reading(db + raised, pct_of(db + raised), False, t + ms + 1)
            done = flow.adopt({'appliedGainDb': gain, 'store': {'levels': dict(flow.levels)}}, t + ms + 10)
            return flow, done, level, heard
        for reports in (True, False):
            with self.subTest(minutes=10, reports=reports):
                flow, done, level, heard = follow_for(600_000, reports, raised=2.0)
                self.assertEqual([c['why'] for c in logs('clamp', done)], ['lead entry'])
                self.assertAlmostEqual(logs('clamp', done)[0]['from_db'] - logs('clamp', done)[0]['to_db'], 3.306,
                                       places=3)
                self.assertAlmostEqual(flow.heard_db, level, places=12)
        with self.subTest('a lead entry within 15 s of follow keeps heard'):
            flow, done, level, heard = follow_for(15_000)
            self.assertTrue(flow.sounding)
            self.assertEqual(logs('clamp', done), [])
            self.assertAlmostEqual(flow.heard_db, heard, places=12)
        with self.subTest('the first tick 15 s after follow ends it'):
            flow, done, level, heard = follow_for(15_250)
            self.assertTrue(flow.sounding)
            self.assertEqual([c['why'] for c in logs('clamp', done)], ['lead entry'])
            self.assertAlmostEqual(flow.heard_db, level, places=12)

    def test_a_raise_during_a_page_swap_waits_for_the_first_report(self):
        # The eighth review of #282 (probe_swap_more P1): the music plays on at 30% through a swap; after the new
        # page's lead entry and before its first report the listener raises Windows to 40%. Nobody knows yet whether
        # the music sounds, so the raise waits for that report: no silence clamp takes it off meanwhile and the gesture
        # does not settle. Taken as made in silence, it was lost (no like) and the next tick took 3.8 dB off while the
        # music played. A first report that says the music sounds makes it one like and the level -19.657, all the
        # listener set; one that says it does not, or none before the swap ends (15 s with no report), leaves it made
        # in silence: no level, and the silence clamp takes it off, never heard. A raise made while muted, or a change
        # of lead before the report, counts as made in silence too; a raise under RAISE_DB is never taken off while
        # the music may sound, only at the next silence. A failed read inside the gesture changes nothing: the first
        # known reading is its next change (R3), and the clamp there keeps it as well.
        db0, db40 = db_of(30), db_of(40)
        level0 = db0 - 6.0
        cases = ('sounds', 'silent', 'no report', 'late report', 'muted, then sounds', 'small raise',
                 'raise while muted', 're-adopt first', 'across a failed read')
        for case in cases:
            with self.subTest(case=case):
                flow = leading(gain=-6.0, level=level0, db=db0, pct=30.0)
                flow.follow(T0 + 10)
                done = flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': dict(flow.levels)}}, T0 + 20)
                to = db0 + 0.4 if case == 'small raise' else db40
                if case == 'raise while muted':
                    done += flow.reading(db0, 30.0, True, T0 + 50)
                if case == 'across a failed read':
                    done += flow.reading(db_of(35), 35.0, False, T0 + 50)
                    done += flow.reading(None, None, False, T0 + 80)
                done += flow.reading(to, pct_of(to), case == 'raise while muted', T0 + 100)
                # A raise made while muted is made in silence: its reading clamps it (the eleventh review of #282).
                self.assertEqual(flow.gesture['sounded'], False)
                self.assertAlmostEqual(flow.gain_db, level0 - to if case == 'raise while muted' else -6.0, places=12)
                if case == 'muted, then sounds':
                    done += flow.reading(to, pct_of(to), True, T0 + 150)
                if case == 're-adopt first':
                    done += flow.adopt({'appliedGainDb': -6.0, 'store': {}}, T0 + 200)
                    self.assertIsNone(flow.gesture)
                done += flow.tick(T0 + 250)
                if case in ('muted, then sounds', 'raise while muted'):
                    done += flow.reading(to, pct_of(to), False, T0 + 280)
                if case == 'raise while muted':
                    # Made in silence: the clamp takes it off at once, never heard.
                    self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
                    self.assertAlmostEqual(flow.heard_db, level0, places=12)
                else:
                    self.assertEqual(logs('clamp', done), [], 'a clamp before the first report would be heard')
                    self.assertAlmostEqual(flow.heard_db, to - 6.0, places=12)
                first = {'silent': None, 'no report': None, 'late report': T0 + 5_000}.get(case, T0 + 300)
                if case == 'silent':
                    done += flow.page(False, dict(MOMENT), -6.0, True, T0 + 300)
                reported = False
                for now in range(T0 + 500, T0 + 15_501, 250):
                    if first is not None and not reported and now > first:
                        done += report(flow, first)
                        reported = True
                        # The first report says the music sounds: what the listener set during the swap while not
                        # muted is heard, and nothing comes off at that moment.
                        self.assertAlmostEqual(flow.heard_db, level0 if case == 'raise while muted' else to - 6.0,
                                               places=12)
                    acts = flow.tick(now)
                    perform(flow, acts, now)
                    done += acts
                    if case == 'no report' and now == T0 + F.SOUNDING_STALE_MS:
                        # The swap ends with no report: the change was made in silence, and the music counts as
                        # silent now (R7), so the clamp is never heard.
                        self.assertEqual([c['why'] for c in logs('clamp', acts)], ['silence'])
                        self.assertIsNone(flow.gesture)
                        self.assertAlmostEqual(flow.heard_db, level0, places=12)
                    if case == 'silent' and now == T0 + 500:
                        self.assertEqual([c['why'] for c in logs('clamp', acts)], ['silence'])
                        self.assertAlmostEqual(flow.heard_db, level0, places=12)
                    elif case in ('no report', 'late report') and not reported and now < T0 + F.SOUNDING_STALE_MS:
                        self.assertIsNotNone(flow.gesture, 'it waits for the first report')
                    if reported:
                        report(flow, now)
                if case == 'no report':
                    done += report(flow, now + 100)
                likes = of(F.Like, done)
                if case in ('sounds', 'late report', 'muted, then sounds', 'across a failed read'):
                    self.assertEqual([(like.source, round(like.net_db, 3), round(like.heard_db, 3)) for like in likes],
                                     [('hand', 4.288, -19.657)])
                    self.assertAlmostEqual(flow.level_db, db40 - 6.0, places=12)
                    self.assertAlmostEqual(flow.level_db, -19.657, places=3)
                    self.assertEqual(logs('clamp', done), [])
                else:
                    self.assertEqual((likes, flow.level_db), ([], level0))
                    if case in ('small raise', 're-adopt first'):
                        # What the listener set while the music may have sounded comes off only at a silence (the
                        # drain and a return step may have taken part of it off by then, never heard).
                        self.assertEqual(logs('clamp', done), [])
                        flow.page(False, dict(MOMENT), flow.gain_db, True, now + 200)
                        done += flow.tick(now + 250)
                    else:
                        self.assertEqual({c['why'] for c in logs('clamp', done)}, {'silence'})
                    self.assertLessEqual({c['why'] for c in logs('clamp', done)}, {'silence'})
                    self.assertLessEqual(flow.windows_db + flow.gain_db, level0 + 1e-9)

    def test_the_new_pages_hello_right_at_its_lead_entry_leaves_no_change_waiting(self):
        # The ninth review of #282 (probe9b PS): a change made after the new page's lead entry and before its first
        # report waits for that report, and a report that says the music sounds makes it sounded, even when the new
        # page was in fact paused while the listener made it (an accepted cost: the flow cannot tell the two apart). The
        # owner closes that window: it passes the sounding state of the new page's hello with page() right at adopt(),
        # just before it or right after it. Then a raise from 30% to 40% made just after the lead entry never waits.
        # While the music sounds it is heard at once, so it survives a pause before it settles (one like, the level
        # -19.657); while the music is silent it is made in silence (no like, no level, and the next tick's silence
        # clamp takes it off, never heard).
        db0, db40 = db_of(30), db_of(40)
        level0 = db0 - 6.0
        for order in ('page, adopt', 'adopt, page'):
            for sounds in (True, False):
                with self.subTest(order=order, sounds=sounds):
                    flow = leading(gain=-6.0, level=level0, db=db0, pct=30.0)
                    flow.follow(T0 + 10)
                    done = []
                    if order == 'page, adopt':
                        done += flow.page(sounds, dict(MOMENT), -6.0, True, T0 + 20)
                    done += flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': dict(flow.levels)}}, T0 + 20)
                    if order == 'adopt, page':
                        done += flow.page(sounds, dict(MOMENT), -6.0, True, T0 + 20)
                    self.assertEqual(flow.sounding, sounds)
                    done += flow.reading(db40, pct_of(db40), False, T0 + 21)
                    self.assertIsNone(flow.gesture['maybe'], 'no change waits for a report')
                    self.assertEqual(flow.gesture['sounded'], sounds)
                    done += flow.page(False, dict(MOMENT), -6.0, True, T0 + 1_000)
                    for now in range(T0 + 1_250, T0 + 6_001, 250):
                        done += flow.tick(now)
                    self.assertIsNone(flow.gesture)
                    likes = [(like.source, round(like.net_db, 3), round(like.heard_db, 3)) for like in of(F.Like, done)]
                    if sounds:
                        self.assertEqual((likes, logs('clamp', done)), ([('hand', 4.288, -19.657)], []))
                        self.assertAlmostEqual(flow.level_db, db40 - 6.0, places=12)
                    else:
                        self.assertEqual((likes, flow.level_db), ([], level0))
                        self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
                    self.assertAlmostEqual(flow.heard_db, flow.level_db, places=12)

    def test_the_page_swaps_heard_counts_only_while_the_music_may_sound_at_each_clamp(self):
        # The eighth review of #282: heard before the swap stays only while the music may sound. With 1.306 dB of older
        # excess and follow() while the music plays, a mute makes the clamp at lead entry, at a tick, at a failed read
        # (which says muted) and when the first report says the music sounds take heard fully to the level, never
        # heard. Muted at follow() and unmuted while following, nothing was heard to keep. Windows under 2% at
        # follow() is silence too: nothing to keep at the next lead entry, whose store gives a lower level.
        for case in ('lead entry', 'tick', 'failed read', 'starts sounding', 'muted at follow'):
            with self.subTest(case=case):
                flow, t = older_excess(50.0)
                level, gain, db, pct = flow.level_db, flow.gain_db, flow.windows_db, flow.windows_pct
                swap = {'appliedGainDb': gain, 'store': {'levels': dict(flow.levels)}}
                if case == 'muted at follow':
                    flow.reading(db, pct, True, t + 5)
                flow.follow(t + 10)
                if case in ('lead entry', 'muted at follow'):
                    flow.reading(db, pct, case == 'lead entry', t + 15)
                done = flow.adopt(swap, t + 20)
                if case in ('tick', 'starts sounding'):
                    self.assertEqual(logs('clamp', done), [])
                    flow.reading(db, pct, True, t + 30)
                    done = flow.tick(t + 250) if case == 'tick' else flow.page(True, dict(MOMENT), gain, True, t + 40)
                elif case == 'failed read':
                    self.assertEqual(logs('clamp', done), [])
                    done = flow.reading(None, None, True, t + 30)
                why = {'tick': 'silence', 'failed read': 'silence', 'starts sounding': 'starts sounding'}
                self.assertEqual([c['why'] for c in logs('clamp', done)], [why.get(case, 'lead entry')])
                self.assertAlmostEqual(db + flow.gain_db, level, places=12)
        with self.subTest(case='under 2% at follow'):
            flow = leading(gain=-6.0, level=None, db=db_of(1.9), pct=1.9)
            flow.follow(T0 + 10)
            done = flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': {'spk': -70.0}}}, T0 + 20)
            self.assertEqual([c['why'] for c in logs('clamp', done)], ['lead entry'])
            self.assertAlmostEqual(flow.heard_db, -70.0, places=12)

    def test_after_follow_the_next_lead_entry_waits_for_a_new_report(self):
        flow = leading(gain=-10.0)
        flow.follow(T0 + 100)
        flow.adopt({'appliedGainDb': -10.0, 'store': {'levels': {'spk': -16.0}}}, T0 + 200)
        self.assertFalse(flow.sounding, "the old page's report does not count")
        self.assertEqual(flow.key_up(T0 + 300), ([], 'silent'))
        flow.tick(T0 + 10_200)
        self.assertEqual(flow.gain_db, -10.0, 'no drain while nothing sounds')

    def test_only_readings_are_tracked(self):
        flow = F.Flow(T0)
        flow.device('spk', -10.0, 50.0, False, 0.0, T0)
        flow.page(True, dict(MOMENT), -6.0, True, T0)
        self.assertEqual(plain(flow.reading(-5.0, 60.0, False, T0 + 10)), [F.Publish()])
        self.assertIsNone(flow.gesture)
        self.assertEqual(plain(flow.tick(T0 + 20_000)), [])
        self.assertEqual((flow.levels, flow.gain_db, flow.raise_times), ({}, None, []))


class Readings(unittest.TestCase):
    """reading and page: what the flow learns about Windows and the page."""

    def test_mute_alone_is_not_a_gesture(self):
        flow = leading()
        self.assertEqual(plain(flow.reading(-10.0, 50.0, True, T0 + 100)), [F.Publish()])
        self.assertIsNone(flow.gesture)
        self.assertTrue(flow.muted)
        self.assertFalse(flow.audible)

    def test_less_than_a_hundredth_is_no_change(self):
        flow = leading()
        self.assertEqual(plain(flow.reading(-10.005, 50.0, False, T0 + 100)), [F.Publish()])
        self.assertIsNone(flow.gesture)

    def test_a_change_drops_an_up_step_still_waiting_for_the_page(self):
        flow = leading(db=-14.0, pct=40.0, level=-20.0)
        flow.tick(T0 + 250)
        flow.reading(-13.0, 42.0, False, T0 + 300)
        self.assertIsNone(flow.pending)
        self.assertEqual(flow.gain_db, -6.5)
        self.assertEqual(flow.gesture['start_db'], -14.0)

    def test_an_unknown_reading_clears_the_pending_step_and_keeps_the_gesture(self):
        flow = leading(db=-7.5, pct=60.0, level=-13.5)
        step = of(F.SetWindows, flow.tick(T0 + 250))[0]
        flow.set_result(step, 'moved', -8.0, 58.5, T0 + 260)       # waiting for the page to play the higher gain
        flow.reading(-9.0, 55.0, False, T0 + 300)
        self.assertEqual(flow.state()['pending'], 'down')
        gesture = dict(flow.gesture)
        flow.reading(None, None, False, T0 + 400)
        self.assertEqual((flow.pending, flow.windows_db, flow.windows_pct), (None, None, None))
        self.assertEqual(flow.gesture, gesture, 'a failed read is no change (the fifth review of #282)')
        self.assertEqual(flow.gain_db, -5.5)

    def test_the_page_stops_counting_as_sounding_15_s_after_its_last_report(self):
        flow = leading()
        flow.reading(-9.7, 51.0, False, T0 + 100)      # a raise too small to set the level: heard 0.3 dB over it
        flow.tick(T0 + 14_999)
        self.assertTrue(flow.sounding)
        self.assertEqual((flow.level_db, flow.gain_db), (-16.0, -6.0 + F.DRAIN_DB))
        actions = flow.tick(T0 + 15_000)
        self.assertFalse(flow.sounding)
        self.assertAlmostEqual(flow.heard_db, -16.0, places=12, msg='then the silence clamp')
        self.assertIn(F.Publish(), actions)

    def test_state_has_the_published_fields(self):
        flow = leading()
        self.assertEqual(flow.state(), {
            'lead': True, 'gainDb': -6.0, 'levelDb': -16.0, 'levels': {'spk': -16.0}, 'raiseTimes': [],
            'lastDrainAt': T0, 'windowsDb': -10.0, 'windowsPct': 50.0, 'muted': False, 'deviceId': 'spk',
            'sounding': True, 'audible': True, 'routed': True, 'gesture': False, 'pending': None})


class FailedReads(unittest.TestCase):
    """reading(None): Windows is unknown for a while (a COM error on the same device). A failed read is no change: an
    open gesture stays, and the first finite reading after it clamps (R7) with the level that gesture will set."""

    def drag(self, fail_at):
        """The listener drags Windows 30% -> 40% while the music sounds, one reading every 200 ms; the read before
        reading number fail_at fails (probe_failread of the fifth review of #282)."""
        db0 = db_of(30)
        flow = leading(gain=-6.0, level=db0 - 6.0, db=db0, pct=30.0)
        done = []
        for i, pct in enumerate((32, 34, 36, 38, 40)):
            t = T0 + 200 * (i + 1)
            if fail_at == i:
                gesture = dict(flow.gesture)
                done += flow.reading(None, None, False, t - 50)
                self.assertEqual((flow.gesture, flow.windows_db, flow.gain_db), (gesture, None, -6.0))
            done += flow.reading(db_of(pct), float(pct), False, t)
            self.assertAlmostEqual(flow.heard_db, db_of(pct) - 6.0, places=12, msg=f'a drop at the {pct}% reading')
        return flow, done

    def test_a_failed_read_inside_a_hand_raise_takes_nothing_back(self):
        # The failed read dropped the gesture, so the clamp at the next reading took the listener's raise back to the
        # old level, audibly: from 36% the drag counted only from there (level -22.375), and a failure before the 40%
        # reading gave no like at all. The flow makes no Windows set while Windows is unknown, so all that moved is
        # the listener's: the next reading is the gesture's next change, and the level is all they set, -19.657.
        for fail_at in (None, 2, 4):
            with self.subTest(fail_at=fail_at):
                flow, done = self.drag(fail_at)
                self.assertLess(max((c['from_db'] - c['to_db'] for c in logs('clamp', done)), default=0.0), 1e-12)
                for t in range(1_250, 6_000, 250):
                    done += flow.tick(T0 + t)
                    report(flow, T0 + t)
                likes = of(F.Like, done)
                self.assertEqual([like.source for like in likes], ['hand'])
                self.assertAlmostEqual(likes[0].net_db, db_of(40) - db_of(30), places=12)
                self.assertAlmostEqual(likes[0].heard_db, db_of(40) - 6.0, places=12)
                self.assertAlmostEqual(flow.level_db, db_of(40) - 6.0, places=12)
                self.assertAlmostEqual(flow.level_db, -19.657, places=3)

    def test_a_change_after_a_failed_read_made_in_silence_is_clamped_at_once(self):
        # The gesture goes on at the first reading after the failed read, but the music stopped before it: the change
        # is not heard, so it does not go into the gesture's record, and the clamp at that reading (R7) holds heard to
        # the level the gesture will set from its sounded raise. That raise stays.
        db0 = db_of(30)
        flow = leading(gain=-6.0, level=db0 - 6.0, db=db0, pct=30.0)
        flow.reading(db_of(34), 34.0, False, T0 + 200)
        flow.reading(None, None, False, T0 + 300)
        flow.page(False, dict(MOMENT), -6.0, True, T0 + 350)
        done = flow.reading(db_of(38), 38.0, False, T0 + 400)
        self.assertEqual(flow.gesture['last_at'], T0 + 400)
        self.assertAlmostEqual(flow.gesture['heard']['heard_db'], db_of(34) - 6.0, places=12)
        self.assertAlmostEqual(flow.heard_db, db_of(34) - 6.0, places=12)
        self.assertEqual([c['why'] for c in logs('clamp', done)], ['windows known'])
        done += flow.tick(T0 + 4_400)
        self.assertEqual([like.source for like in of(F.Like, done)], ['hand'])
        self.assertAlmostEqual(flow.level_db, db_of(34) - 6.0, places=12)

    def test_a_raise_seen_in_silence_never_sounds_when_the_music_starts_while_windows_is_unknown(self):
        # The sixth review of #282 (probe_silent_gap): the music pauses, the listener raises Windows 6 dB, and the
        # next read fails before any tick, so the silence clamp never ran. The music started 6 dB over the level and
        # stayed there until the next reading dropped it while it played. The raise's own reading clamps it now and
        # publishes the lower gain (the eleventh review of #282), so the failed read after it has nothing left to take.
        # What sat over the level while the music sounded (0.3 dB, too small to set it) and no tick took off since the
        # pause, the failed read clamps at once, with the last Windows known, before the music starts.
        for case in ('raise', 'raise, failed read', 'older excess, failed read'):
            with self.subTest(case=case):
                flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=pct_of(-10.0))
                if case.startswith('older'):
                    flow.reading(-9.7, pct_of(-9.7), False, T0 + 50)                 # heard -15.7, sounded
                flow.page(False, dict(MOMENT), -6.0, True, T0 + 100)
                back = -9.7 if case.startswith('older') else -4.0
                if case.startswith('raise'):
                    done = flow.reading(-4.0, pct_of(-4.0), False, T0 + 150)
                    self.assertEqual([(c['why'], c['from_db'], c['to_db']) for c in logs('clamp', done)],
                                     [('silence', -6.0, -12.0)])
                    self.assertIn(F.Publish(), done)
                if 'failed' in case:
                    done = flow.reading(None, None, False, T0 + 160)
                    clamped = [(c['why'], c['from_db'], round(c['to_db'], 9)) for c in logs('clamp', done)]
                    self.assertEqual(clamped, [] if case.startswith('raise') else [('silence', -6.0, -6.3)])
                    if clamped:
                        self.assertIn(F.Publish(), done)
                for t in (250, 500, 750):
                    flow.tick(T0 + t)
                flow.page(True, dict(MOMENT), flow.gain_db, True, T0 + 800)
                self.assertAlmostEqual(back + flow.gain_db, -16.0, places=12, msg='the music starts at the level')
                gain = flow.gain_db
                for t in range(1_000, 4_000, 250):
                    flow.tick(T0 + t)
                    report(flow, T0 + t)
                self.assertEqual(flow.gain_db, gain)
                done = flow.reading(back, pct_of(back), False, T0 + 4_100)
                self.assertEqual(logs('clamp', done), [])
                self.assertAlmostEqual(flow.heard_db, -16.0, places=12)

    def test_a_failed_read_takes_its_mute_state_first_and_clamps_while_muted(self):
        # The same raise made while Windows is muted, and the unmute comes with the first known reading, before any
        # tick: the raise's own reading clamps it (the eleventh review of #282), and the failed read keeps it so.
        flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=pct_of(-10.0))
        flow.reading(-10.0, pct_of(-10.0), True, T0 + 100)
        flow.reading(-4.0, pct_of(-4.0), True, T0 + 150)
        flow.reading(None, None, True, T0 + 160)
        self.assertEqual(flow.gain_db, -12.0)
        flow.reading(-4.0, pct_of(-4.0), False, T0 + 200)
        self.assertEqual((flow.heard_db, flow.audible), (-16.0, True))
        # A failed read that says muted while the music sounded: its mute state counts first, so the clamp takes off
        # what sat over the level (0.3 dB, too small to set it) while nothing is heard, not when the music is back.
        flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
        flow.reading(-9.7, pct_of(-9.7), False, T0 + 200)
        done = flow.reading(None, None, True, T0 + 300)
        self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
        flow.reading(-9.7, pct_of(-9.7), False, T0 + 400)
        self.assertAlmostEqual(flow.heard_db, -16.0, places=12)

    def test_a_failed_read_keeps_the_last_mute_state_known(self):
        # The seventh review of #282 (probe_muted_adapter): #284's adapter sends a failed read as reading(None, None,
        # False), since GetMute fails with the volume read. The listener raises Windows 6 dB while it is muted, the next
        # read fails before any tick, and the unmuted reading comes 300 ms or 20 s later. Taken as an unmute, the
        # failed read let the raise count as heard: nothing clamped it, and the music came back 6 dB over the level
        # and stayed there until the next pause. A failed read knows nothing about mute: the flow stays muted. The
        # raise's own reading clamps it now (the eleventh review of #282), and the music comes back at the level. With
        # 0.3 dB over the level from a sounded raise, then a mute, the failed read before any tick is the silence that
        # takes it off; taken as an unmute, it stayed after the unmute.
        for gap_ms in (300, 20_000):
            for case in ('raise while muted', 'older excess, then a mute'):
                with self.subTest(gap_ms=gap_ms, case=case):
                    flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=pct_of(-10.0))
                    if case == 'raise while muted':
                        flow.reading(-10.0, pct_of(-10.0), True, T0 + 100)
                        done = flow.reading(-4.0, pct_of(-4.0), True, T0 + 150)
                        back, clamped = -4.0, [('silence', -6.0, -12.0)]
                    else:
                        flow.reading(-9.7, pct_of(-9.7), False, T0 + 100)
                        done = flow.reading(-9.7, pct_of(-9.7), True, T0 + 150)
                        back, clamped = -9.7, []
                    self.assertEqual([(c['why'], c['from_db'], c['to_db']) for c in logs('clamp', done)], clamped)
                    done = flow.reading(None, None, False, T0 + 160)
                    self.assertEqual([(c['why'], c['from_db'], round(c['to_db'], 9)) for c in logs('clamp', done)],
                                     [] if clamped else [('silence', -6.0, -6.3)])
                    t = T0 + 160
                    while t < T0 + 160 + gap_ms - 250:
                        t += 250
                        flow.tick(t)
                        report(flow, t)
                    self.assertEqual(flow.muted, True)
                    self.assertAlmostEqual(back + flow.gain_db, -16.0, places=12)
                    t = T0 + 160 + gap_ms
                    flow.reading(back, pct_of(back), False, t)
                    self.assertEqual((flow.muted, flow.audible), (False, True))
                    self.assertAlmostEqual(flow.heard_db, -16.0, places=12)
                    heard = []
                    for t in range(t + 250, t + 10_250, 250):
                        flow.tick(t)
                        report(flow, t)
                        heard.append(flow.heard_db)
                    self.assertLessEqual(max(heard), -16.0 + 1e-12)

    def test_music_that_starts_while_windows_is_unknown_is_clamped_with_the_last_windows_known(self):
        # 0.3 dB up while the music sounds (too small to set the level), then a failed read: no clamp, the music may
        # be heard. Then it pauses and starts again while Windows is still unknown. R7 holds heard to the level by the
        # last Windows known when it starts, and at every tick while the flow knows it is silent, so the page has the
        # lower gain before it plays.
        for tick in (False, True):
            with self.subTest(tick_in_the_pause=tick):
                flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
                flow.reading(-9.7, pct_of(-9.7), False, T0 + 200)
                done = flow.reading(None, None, False, T0 + 300)
                self.assertEqual((flow.gain_db, logs('clamp', done)), (-6.0, []))
                flow.page(False, dict(MOMENT), -6.0, True, T0 + 350)
                if tick:
                    done = flow.tick(T0 + 500)
                    self.assertEqual([c['why'] for c in logs('clamp', done)], ['silence'])
                    self.assertIn(F.Publish(), done)
                    self.assertAlmostEqual(flow.gain_db, -6.3, places=12)
                done = flow.page(True, dict(MOMENT), flow.gain_db, True, T0 + 600)
                self.assertEqual([c['why'] for c in logs('clamp', done)], [] if tick else ['starts sounding'])
                self.assertAlmostEqual(flow.gain_db, -6.3, places=12)
                flow.reading(-9.7, pct_of(-9.7), False, T0 + 700)
                self.assertAlmostEqual(flow.heard_db, -16.0, places=12)
        # While the music may sound, a tick in the gap clamps nothing: it would be heard.
        flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
        flow.reading(-9.7, pct_of(-9.7), False, T0 + 200)
        flow.reading(None, None, False, T0 + 300)
        done = flow.tick(T0 + 500)
        self.assertEqual((flow.gain_db, logs('clamp', done)), (-6.0, []))

    def test_lead_entry_while_windows_is_unknown_clamps_with_the_last_windows_known(self):
        # A page takes over while a failed read left Windows unknown, and it plays a gain 4 dB louder than the level
        # by the last Windows known. Without a clamp at lead entry it played on until the next reading, and since that
        # reading takes off only what rose while Windows was unknown, it kept playing louder than the level.
        flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
        flow.follow(T0 + 100)
        flow.reading(None, None, False, T0 + 200)
        done = flow.adopt({'appliedGainDb': -2.0, 'store': {'levels': {'spk': -16.0}}}, T0 + 300)
        self.assertEqual((flow.gain_db, [c['why'] for c in logs('clamp', done)]), (-6.0, ['lead entry']))
        flow.page(True, dict(MOMENT), -2.0, True, T0 + 310)
        done = flow.reading(-10.0, 50.0, False, T0 + 400)
        self.assertEqual((flow.heard_db, logs('clamp', done)), (-16.0, []))

    def test_a_page_that_reports_before_its_lead_entry_while_windows_is_unknown_is_clamped(self):
        # The seventh review of #282 (probe_m22): the contract lets page() come before adopt(). A failed read, the page
        # gives up the lead, and the new page reports that it sounds, playing -2 dB, 4 dB louder than the level by the
        # last Windows known, before it takes the lead. The clamp at lead entry still uses the last Windows known:
        # skipped because the page already sounded, the page played 4 dB over the level, and the first known reading
        # kept that (heard with the gain now).
        flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
        flow.reading(None, None, False, T0 + 100)
        flow.follow(T0 + 200)
        flow.page(True, dict(MOMENT), -2.0, True, T0 + 250)
        done = flow.adopt({'appliedGainDb': -2.0, 'store': {'levels': {'spk': -16.0}}}, T0 + 300)
        self.assertEqual((flow.gain_db, [c['why'] for c in logs('clamp', done)]), (-6.0, ['lead entry']))
        done = flow.reading(-10.0, 50.0, False, T0 + 5_000)
        self.assertEqual((flow.heard_db, logs('clamp', done)), (-16.0, []))

    def test_a_device_change_forgets_the_last_windows_known(self):
        # A failed read on the speakers, then headphones with no reading yet. The speakers' last Windows is no measure
        # of the headphones: the first reading there clamps to their own level.
        flow = leading(gain=-6.0, db=-10.0, pct=50.0, levels={'spk': -16.0, 'hp': -30.0})
        flow.reading(None, None, False, T0 + 100)
        flow.device('hp', None, None, False, 0.0, T0 + 200)
        flow.reading(-10.0, 50.0, False, T0 + 300)
        self.assertEqual(flow.heard_db, -30.0)

    def returned(self):
        """Level -60 dB set quietly, then Windows raised to 90% in silence with the gain stopped at its -40 dB floor;
        the return brings Windows down to 58% while the music sounds and raises the gain, so heard stays 18 dB over
        the level with the gain above its floor (probe_floor of the sixth review of #282)."""
        flow = leading(gain=-40.0, level=-60.0, db=db_of(90), pct=90.0)
        t = 0
        while flow.windows_pct > 60:
            t += 250
            for action in flow.tick(T0 + t):
                if isinstance(action, F.SetWindows):
                    flow.set_result(action, 'moved', action.target_db, pct_of(action.target_db), T0 + t)
            report(flow, T0 + t)
        self.assertAlmostEqual(flow.gain_db, -33.587, places=3)
        self.assertAlmostEqual(flow.heard_db, -41.657, places=3)
        return flow, T0 + t

    def test_the_first_known_reading_takes_off_only_what_rose_while_windows_was_unknown(self):
        # The fifth round's clamp at the first known reading took off all that sat over the level: here 6.4 dB while
        # the music played, with no gesture open and nothing moved. Older excess is the silence clamp's (never heard);
        # the first known reading takes off only what rose while Windows was unknown.
        flow, t = self.returned()
        gain, heard, db, pct = flow.gain_db, flow.heard_db, flow.windows_db, flow.windows_pct
        flow.reading(None, None, False, t + 10)
        done = flow.reading(db, pct, False, t + 20)
        self.assertEqual((flow.gain_db, logs('clamp', done), flow.sounding), (gain, [], True))
        # The listener raises Windows 3 dB while it is unknown: exactly that comes off, back to heard before the gap.
        flow, t = self.returned()
        gain, heard, db = flow.gain_db, flow.heard_db, flow.windows_db
        flow.reading(None, None, False, t + 10)
        done = flow.reading(db + 3.0, pct_of(db + 3.0), False, t + 20)
        self.assertAlmostEqual(flow.gain_db, gain - 3.0, places=12)
        self.assertAlmostEqual(flow.heard_db, heard, places=12)
        self.assertEqual([c['why'] for c in logs('clamp', done)], ['windows known'])
        # Heard 2 dB under the level, then 4 dB up while Windows is unknown: only the 2 dB over the level come off.
        flow = leading(gain=-6.0, level=-16.0, db=-12.0, pct=pct_of(-12.0))
        flow.reading(None, None, False, T0 + 100)
        flow.reading(-8.0, pct_of(-8.0), False, T0 + 200)
        self.assertEqual((flow.gain_db, flow.heard_db), (-8.0, -16.0))
        # 0.3 dB up while the music sounds (too small to set the level), a failed read, the same reading: nothing
        # rose while Windows was unknown, so nothing is taken back while the music plays.
        flow = leading(gain=-6.0, level=-16.0, db=-10.0, pct=50.0)
        flow.reading(-9.7, pct_of(-9.7), False, T0 + 200)
        flow.reading(None, None, False, T0 + 300)
        done = flow.reading(-9.7, pct_of(-9.7), False, T0 + 400)
        self.assertEqual((flow.gain_db, logs('clamp', done)), (-6.0, []))

    def test_the_flows_own_unseen_set_stays_as_planned_at_the_first_known_reading(self):
        # The seventh review of #282 (probe_own_up): 1.306 dB of older excess, then a return step_up whose set comes
        # back 'unknown' and whose re-read fails. Nothing moved but the flow's own step, yet the first known reading
        # took 0.5 dB off while the music played: heard at the last Windows known (the step's basis) counted the step's
        # own raise as risen. Heard as the flow planned it (the set's target with the gain now) stays.
        for failed in (False, True):
            with self.subTest(re_read_failed=failed):
                flow, t = older_excess(30.0)
                step, t = next_step(flow, t, 'step_up')
                planned = step.target_db + flow.gain_db
                self.assertAlmostEqual(planned, -22.639, places=3)
                flow.set_result(step, 'unknown', None, None, t)
                if failed:
                    flow.reading(None, None, False, t + 1)
                done = flow.reading(step.target_db, pct_of(step.target_db), False, t + 251)
                self.assertAlmostEqual(flow.heard_db, planned, places=9)
                self.assertLess(max((c['from_db'] - c['to_db'] for c in logs('clamp', done)), default=0.0), 1e-9)
        # A lowering is planned at its target with the gain it has (its read-back would have made it up). Where the set
        # went through, the first known reading takes nothing off; where it did not happen, the clamp takes the step
        # off the older excess. Heard ends as the flow planned it either way, still over the level.
        for landed in ('target', 'basis'):
            with self.subTest(landed=landed):
                flow, t = older_excess(70.0)
                level = flow.level_db
                step, t = next_step(flow, t, 'step_down')
                before, want = flow.heard_db, step.basis_db - step.target_db
                self.assertAlmostEqual(want, 0.5, places=12)
                flow.set_result(step, 'unknown', None, None, t)
                flow.reading(None, None, False, t + 1)
                db = step.target_db if landed == 'target' else step.basis_db
                done = flow.reading(db, pct_of(db), False, t + 251)
                self.assertAlmostEqual(flow.heard_db, before - want, places=9)
                self.assertAlmostEqual(flow.heard_db - level, 0.806, places=3)
                taken = sum(c['from_db'] - c['to_db'] for c in logs('clamp', done))
                self.assertAlmostEqual(taken, 0.0 if landed == 'target' else want, places=9)

    def test_a_second_failed_read_does_not_clamp_while_the_music_may_sound(self):
        # The seventh review of #282 (probe_m22, M1): 1.306 dB of older excess, then two failed reads while the music
        # sounds. Once Windows is unknown, a failed read clamps only while the flow knows the music is silent (not
        # sounding, or muted): here it may be heard, so heard by the last Windows known stays.
        flow, t = older_excess(50.0)
        gain, heard = flow.gain_db, flow.heard_db
        self.assertAlmostEqual(heard, -15.025, places=3)
        done = flow.reading(None, None, False, t + 10)
        done += flow.reading(None, None, False, t + 260)
        self.assertEqual((flow.gain_db, logs('clamp', done), flow.sounding, flow.muted), (gain, [], True, False))

    def test_a_gesture_stays_open_while_windows_is_unknown(self):
        # The sixth review of #282 (probe P7): a drag 30% -> 34% while the music sounds, then the read fails for 6 s
        # (or 3 minutes) while the listener goes on to 40%. The gesture settled by its record in the gap, so the first
        # reading was a new baseline and the clamp took 2.4 dB of the listener's raise back while the music played.
        # Now no gesture settles while Windows is unknown: the first known reading is its next change, nothing is
        # taken back, and the gesture settles SETTLE_MS after that reading with all the listener set.
        db0 = db_of(30)
        for gap_ms in (6_000, 180_000):
            with self.subTest(gap_ms=gap_ms):
                flow = leading(gain=-6.0, level=db0 - 6.0, db=db0, pct=30.0)
                done = []
                for i, pct in enumerate((32, 34)):
                    done += flow.reading(db_of(pct), float(pct), False, T0 + 200 * (i + 1))
                gesture = dict(flow.gesture)
                done += flow.reading(None, None, False, T0 + 500)
                for t in range(750, 500 + gap_ms, 250):
                    done += flow.tick(T0 + t)
                    report(flow, T0 + t)
                # Nothing settles, nothing is clamped, and the level waits for the gesture (it is not published yet).
                self.assertEqual((flow.gesture, flow.gain_db, flow.level_db), (gesture, -6.0, db0 - 6.0))
                self.assertEqual((logs('settle', done), logs('clamp', done)), ([], []))
                t = 500 + gap_ms
                done += flow.reading(db_of(40), 40.0, False, T0 + t)
                self.assertEqual((logs('clamp', done), flow.gesture['last_at']), ([], T0 + t))
                self.assertAlmostEqual(flow.heard_db, db_of(40) - 6.0, places=12)
                self.assertAlmostEqual(flow.heard_db, -19.657, places=3)
                done += flow.tick(T0 + t + F.SETTLE_MS - 1)
                self.assertIsNotNone(flow.gesture)
                done += flow.tick(T0 + t + F.SETTLE_MS)
                self.assertIsNone(flow.gesture)
                hand = [like for like in of(F.Like, done) if like.source == 'hand']
                self.assertEqual(len(hand), 1)
                self.assertAlmostEqual(hand[0].net_db, db_of(40) - db0, places=12)
                self.assertAlmostEqual(flow.level_db, db_of(40) - 6.0, places=12)
        # A gesture with no sounded change stays open through the gap too; a device change ends it (by its record:
        # nothing), and the settle still logs, with no net while Windows is unknown.
        flow = leading(gain=-6.0, level=db0 - 6.0, db=db0, pct=30.0, sounding=False)
        flow.reading(db_of(34), 34.0, False, T0 + 200)
        flow.reading(None, None, False, T0 + 300)
        done = flow.tick(T0 + 4_200)
        self.assertIsNotNone(flow.gesture)
        done += flow.device('spk', None, None, False, 0.0, T0 + 4_300)
        self.assertEqual((flow.gesture, flow.level_db, of(F.Like, done)), (None, db0 - 6.0, []))
        self.assertEqual(logs('settle', done), [{'why': 'device', 'sounded': False, 'net_db': None}])

    def test_a_re_adopt_while_windows_is_unknown_settles_the_open_gesture(self):
        # The seventh review of #282 (probe_m22, M19c): a raise 30% -> 40% while the music sounds, a failed read, then
        # another page takes over while the flow leads. The re-adopt settles the gesture by its record, as follow()
        # and device() do: one like, the level all the listener set, and no clamp. Left open, the raise was lost and
        # the lead entry clamp took 4.288 dB off while the music played.
        db0 = db_of(30)
        flow = leading(gain=-6.0, level=db0 - 6.0, db=db0, pct=30.0)
        flow.reading(db_of(40), 40.0, False, T0 + 200)
        flow.reading(None, None, False, T0 + 300)
        done = flow.adopt({'appliedGainDb': -6.0, 'store': {'levels': dict(flow.levels)}}, T0 + 400)
        self.assertIsNone(flow.gesture)
        done += flow.reading(db_of(40), 40.0, False, T0 + 600)
        self.assertEqual([like.source for like in of(F.Like, done)], ['hand'])
        self.assertAlmostEqual(flow.level_db, db_of(40) - 6.0, places=12)
        self.assertAlmostEqual(flow.level_db, -19.657, places=3)
        self.assertAlmostEqual(flow.heard_db, db_of(40) - 6.0, places=12)
        self.assertEqual(logs('clamp', done), [])

    def test_a_taps_unseen_set_inside_a_gesture_is_not_the_listeners(self):
        # A tap during a hand raise came back 'unknown' and the owner's re-read failed too. The tap's own Windows move
        # went through unseen, so the next reading is a new baseline: the gesture's start moves by all that moved
        # meanwhile, as at a tap's read-back, the gesture neither goes on nor takes a record, and the clamp holds
        # heard to the level that gesture will set. Counted as the listener's, the tap's move (3 dB beyond its target
        # here) would raise the level: louder music with nobody touching Windows.
        # A second failed read before the finite one (COM failing through a re-acquire back-off) keeps the first one's
        # own flag (probe P1 of the sixth review of #282): taken as a plain failure, the tap's 3 dB overshoot would
        # become the listener's raise and the level would rise to -12.610 dB.
        db0 = db_of(30)
        level = db0 + 4.0
        for failures in (1, 2):
            with self.subTest(failures=failures):
                flow = leading(gain=-0.5, level=level, db=db0, pct=30.0)
                flow.reading(db_of(34), 34.0, False, T0 + 200)
                gesture = dict(flow.gesture)
                self.assertAlmostEqual(gesture['heard']['net_db'], db_of(34) - db0, places=12)
                actions, said = flow.key_up(T0 + 300)
                tap = of(F.SetWindows, actions)[0]
                self.assertEqual((said, tap.basis_db, flow.gain_db), ('raised', db_of(34), 0.0))
                flow.set_result(tap, 'unknown', None, None, T0 + 310)
                flow.reading(None, None, False, T0 + 320)
                if failures == 2:
                    flow.reading(None, None, False, T0 + 570)
                landed = tap.target_db + 3.0
                done = flow.reading(landed, pct_of(landed), False, T0 + 820)
                self.assertAlmostEqual(flow.gesture['start_db'], db0 + (landed - db_of(34)), places=12)
                self.assertEqual({k: v for k, v in flow.gesture.items() if k != 'start_db'},
                                 {k: v for k, v in gesture.items() if k != 'start_db'})
                self.assertAlmostEqual(flow.heard_db, level, places=12)
                self.assertEqual([c['why'] for c in logs('clamp', done)], ['windows known'])
                for t in range(1_000, 5_250, 250):
                    done += flow.tick(T0 + t)
                    report(flow, T0 + t)
                hand = [like for like in of(F.Like, done) if like.source == 'hand']
                self.assertEqual(len(hand), 1)
                self.assertAlmostEqual(hand[0].net_db, db_of(34) - db0, places=12)
                self.assertEqual(flow.level_db, level)
                self.assertLessEqual(flow.heard_db, level)
        # The start moves the other way too (probe P2): the listener lowered Windows 3 dB below the tap's basis in the
        # set's unseen window. Left at the old start, that lowering would count in the gesture's next sounded change.
        flow = leading(gain=-0.5, level=level, db=db0, pct=30.0)
        flow.reading(db_of(34), 34.0, False, T0 + 200)
        tap = of(F.SetWindows, flow.key_up(T0 + 300)[0])[0]
        flow.set_result(tap, 'unknown', None, None, T0 + 310)
        flow.reading(None, None, False, T0 + 320)
        low = db_of(34) - 3.0
        done = flow.reading(low, pct_of(low), False, T0 + 600)
        self.assertAlmostEqual(flow.gesture['start_db'], db0 - 3.0, places=12)
        self.assertEqual(flow.gesture['last_at'], T0 + 200)
        self.assertEqual(logs('clamp', done), [])
        flow.reading(low + 1.0, pct_of(low + 1.0), False, T0 + 800)       # the listener's next change, sounded
        self.assertAlmostEqual(flow.gesture['heard']['net_db'], 1.0 + db_of(34) - db0, places=12)

    def test_a_hold_steps_failed_re_read_inside_its_gesture_is_the_held_keys_lowering(self):
        # A hold step is the listener's own lowering (R6). Its set came back 'unknown' and the re-read failed: the
        # next reading is the held key's gesture going on, as the hold step's read-back would be (the accepted
        # exception), so the level is what is heard after it.
        flow = leading(db=db_of(50), level=db_of(50) - 6.0)
        step = of(F.SetWindowsPct, flow.key_down('h1', T0 + 1_000))[0]
        flow.set_result(step, 'moved', db_of(48), 48.0, T0 + 1_000)
        step = of(F.SetWindowsPct, flow.key_down('h1', T0 + 1_075))[0]
        flow.set_result(step, 'unknown', None, None, T0 + 1_075)
        flow.reading(None, None, False, T0 + 1_080)
        flow.key_cancel('h1', T0 + 1_100)
        done = flow.reading(db_of(46), 46.0, False, T0 + 1_300)
        self.assertEqual((flow.gesture['last_at'], flow.gesture['start_db']), (T0 + 1_300, db_of(50)))
        self.assertAlmostEqual(flow.gesture['heard']['heard_db'], db_of(46) - 6.0, places=12)
        self.assertEqual(logs('clamp', done), [])
        done += flow.tick(T0 + 5_300)
        self.assertAlmostEqual(flow.level_db, db_of(46) - 6.0, places=12)
        self.assertEqual(of(F.Like, done), [])

    def test_a_first_hold_steps_failed_re_read_sets_no_level(self):
        # The accepted cost (the sixth review of #282, probe P4): the first hold step comes back 'unknown' and its
        # re-read fails, so no gesture is open yet and the next reading is a new baseline. The held key's lowering
        # sets no level: the music is only quieter than the level (by the step, 0.6 dB here), never louder. With its
        # read-back the same step sets the level to what is heard. (51% -> 49% stays inside the home band.)
        level = db_of(51) - 6.0
        for failed in (False, True):
            with self.subTest(re_read_failed=failed):
                flow = leading(db=db_of(51), pct=51.0, level=level)
                step = of(F.SetWindowsPct, flow.key_down('h1', T0 + 1_000))[0]
                flow.set_result(step, 'unknown', None, None, T0 + 1_000)
                flow.reading(None if failed else db_of(49), None if failed else 49.0, False, T0 + 1_005)
                flow.key_cancel('h1', T0 + 1_100)
                done = flow.reading(db_of(49), 49.0, False, T0 + 1_300)
                for t in range(1_500, 6_000, 250):
                    done += flow.tick(T0 + t)
                    report(flow, T0 + t)
                self.assertAlmostEqual(flow.heard_db, db_of(49) - 6.0, places=12)
                self.assertAlmostEqual(flow.level_db, level if failed else db_of(49) - 6.0, places=12)
                self.assertEqual(of(F.Like, done), [])

    def test_an_up_steps_unseen_set_then_a_louder_new_page_comes_off_at_lead_entry(self):
        # The tenth review of #282 (probe10d PGU): a return up step's set comes back 'unknown' and its re-read fails
        # too, so Windows is unknown with the step's start as the last Windows known and its target as where it went.
        # Then the page swaps in place (the hello before or after adopt()), or another page re-adopts, and the new page
        # plays 3 dB louder. The lead entry clamped by the step's start, took the step's own raise for older excess,
        # and left the louder page 0.5 dB over the level until the next silence. Now every clamp while Windows is
        # unknown uses the target, Windows as the flow planned it (as the first known reading already did), and so does
        # heard before the swap: the page's extra comes off at once, and with older excess and the same gain nothing
        # comes off (it goes at the next pause, never heard).
        for excess in (False, True):
            for variant in ('hello, adopt', 'adopt, hello', 're-adopt'):
                for louder in (0.0, 3.0):
                    with self.subTest(excess=excess, variant=variant, louder=louder):
                        if excess:
                            flow, t = older_excess(30.0)
                        else:
                            flow, t = leading(gain=-6.0, level=db_of(30) - 6.0, db=db_of(30), pct=30.0), T0
                        level = flow.level_db
                        step, t = next_step(flow, t, 'step_up')
                        gain = flow.gain_db
                        planned = step.target_db + gain      # Windows went up; the page plays the lowered gain
                        self.assertAlmostEqual(planned - level, 1.306 if excess else 0.0, places=3)
                        flow.set_result(step, 'unknown', None, None, t)
                        flow.reading(None, None, False, t + 1)
                        new = gain + louder
                        done = []
                        if variant == 're-adopt':
                            done += flow.adopt({'appliedGainDb': new, 'store': {'levels': dict(flow.levels)}}, t + 10)
                            done += flow.page(True, dict(MOMENT), new, True, t + 10)
                        else:
                            done += flow.follow(t + 5)
                            if variant == 'hello, adopt':
                                done += flow.page(True, dict(MOMENT), new, True, t + 10)
                            done += flow.adopt({'appliedGainDb': new, 'store': {'levels': dict(flow.levels)}}, t + 10)
                            if variant == 'adopt, hello':
                                done += flow.page(True, dict(MOMENT), new, True, t + 10)
                        self.assertAlmostEqual(step.target_db + flow.gain_db, planned, places=9)
                        cuts = [c for c in logs('clamp', done) if c['from_db'] - c['to_db'] > 1e-9]
                        self.assertEqual(len(cuts), 1 if louder and variant != 're-adopt' else 0)
                        done = flow.reading(step.target_db, pct_of(step.target_db), False, t + 300)
                        self.assertEqual([c for c in logs('clamp', done) if c['from_db'] - c['to_db'] > 1e-9], [])
                        self.assertAlmostEqual(flow.heard_db, planned, places=9)
                        flow.page(False, dict(MOMENT), flow.gain_db, True, t + 400)
                        flow.tick(t + 500)
                        self.assertAlmostEqual(flow.heard_db, level, places=9)


class Moment(unittest.TestCase):
    """A like names the moment its raise began: the page's last moment, moved on while the track plays."""

    def test_the_moment_moves_on_while_the_track_plays(self):
        flow = leading(gain=-10.0)
        flow.page(True, {'videoId': 'b', 'queue_id': 9, 'pos': 0.1, 'at': 5, 'playing': True}, -10.0, True, T0 + 1_000)
        actions, _ = flow.key_up(T0 + 1_200)
        self.assertEqual(of(F.Like, actions)[0].moment, {'videoId': 'b', 'queue_id': 9, 'pos': 0.3, 'at': 5,
                                                         'playing': True})

    def test_a_paused_moment_stays_and_no_moment_is_none(self):
        flow = leading(sounding=False)
        flow.page(False, {'videoId': 'b', 'queue_id': 9, 'pos': 40.0, 'at': 5, 'playing': False}, -6.0, True, T0 + 10)
        flow.reading(-9.0, 50.5, False, T0 + 3_000)
        self.assertEqual(flow.gesture['moment']['pos'], 40.0)
        flow = leading(gain=-10.0)
        flow.page(True, None, -10.0, True, T0 + 10)
        self.assertIsNone(of(F.Like, flow.key_up(T0 + 20)[0])[0].moment)


class FlyoutRegressions(unittest.TestCase):
    """Ported from draft PR #276 (tests/page/test_player.cjs testVolumeGestures): an old keys.py that still presses
    Volume Up then Volume Down around a tap (2 points each way) must never reset the level or record a like."""

    @staticmethod
    def start(pct, gain, level):
        return leading(gain=gain, level=level, db=db_of(pct), pct=pct)

    def test_a_tap_with_the_flyout_read_after_it_keeps_the_level(self):
        flow = self.start(50.0, -11.0, -8.51)
        actions, said = flow.key_up(T0 + 1_000)
        self.assertEqual((said, of(F.SetWindows, actions)), ('raised', []))
        done = list(actions)
        done += flow.reading(db_of(52), 52.0, False, T0 + 1_200)
        done += flow.reading(db_of(50), 50.0, False, T0 + 1_400)
        done += flow.tick(T0 + 5_400)
        self.assertEqual(flow.level_db, -8.51)
        self.assertEqual(len(of(F.Like, done)), 1, 'one tap is one like')
        heard = flow.heard_db
        flow.key_up(T0 + 6_000)
        self.assertGreater(flow.heard_db - heard, 2.0, 'the next tap still brings it up')

    def test_a_tap_read_in_the_middle_of_the_flyout_keeps_the_level(self):
        flow = self.start(50.0, -11.0, -8.51)
        done = flow.reading(db_of(52), 52.0, False, T0 + 1_000)
        done += flow.key_up(T0 + 1_100)[0]
        done += flow.reading(db_of(50), 50.0, False, T0 + 1_300)
        done += flow.tick(T0 + 5_300)
        self.assertEqual(flow.level_db, -8.51)
        self.assertEqual(len(of(F.Like, done)), 1)

    def test_the_taps_windows_step_inside_the_flyout_is_not_the_hand(self):
        flow = self.start(30.0, 0.0, -6.0)             # the gain is full, so the tap moves Windows
        done = flow.reading(db_of(32), 32.0, False, T0 + 1_000)
        actions, _ = flow.key_up(T0 + 1_100)
        done += actions
        steps = of(F.SetWindows, actions)
        self.assertEqual(len(steps), 1, 'the gain has no room, so Windows takes the tap')
        step = steps[0]
        after_pct = pct_of(step.target_db)
        done += flow.set_result(step, 'moved', step.target_db, after_pct, T0 + 1_100)
        done += flow.reading(db_of(after_pct - 2), after_pct - 2, False, T0 + 1_300)
        done += flow.tick(T0 + 5_300)
        self.assertEqual(flow.level_db, -6.0)
        self.assertEqual(len(of(F.Like, done)), 1, 'one tap, one like')
        self.assertLess(flow.heard_db, -6.0)

    def test_the_clipped_flyout_at_100_percent(self):
        # At 100% Volume Up is clipped, so the flyout leaves Windows 2 points (0.3 dB) lower. The tap itself does
        # nothing at the system's top, Windows 100% with the gain at 0 dB (#354). Draft PR #276 kept the level at 0 dB here because it applied RAISE_DB to lowerings;
        # R3 (the owner 2026-12-30, #104) makes a net lowering of 0.05 dB or more the level, so the level follows the
        # 0.3 dB Windows really lost and never stays above what is heard. It is still no like and no raise.
        flow = self.start(100.0, 0.0, 0.0)
        self.assertEqual(flow.key_up(T0 + 1_000), ([], 'no_room'))
        done = flow.reading(db_of(98), 98.0, False, T0 + 1_200)
        done += flow.tick(T0 + 5_200)
        self.assertEqual(of(F.Like, done), [])
        self.assertEqual(flow.raise_times, [])
        self.assertEqual(flow.level_db, db_of(98))
        self.assertEqual(flow.level_db, flow.heard_db)

    def test_a_long_drag_is_one_like_at_the_moment_it_began(self):
        flow = self.start(30.0, -6.0, db_of(30) - 6.0)
        db, now, done = db_of(30), T0 + 1_000, []
        for i in range(20):
            db, now = db + 0.3, now + 150
            done += flow.reading(db, pct_of(db), False, now)
            if i == 0:
                flow.page(True, {'videoId': 'next', 'queue_id': 8, 'pos': 61.0, 'at': 0, 'playing': True}, -6.0, True,
                          now)
        done += flow.tick(now + 3_999)
        self.assertEqual(of(F.Like, done), [], 'nothing while they are still at it')
        likes = of(F.Like, flow.tick(now + 4_000))
        self.assertEqual([like.moment for like in likes], [moment_at(1_150)])
        self.assertEqual(flow.raise_times, [now + 4_000], 'the drain slows by one raise')
        self.assertEqual(flow.level_db, db + -6.0, 'what they hear after the drag is their level')


if __name__ == "__main__":
    unittest.main()
