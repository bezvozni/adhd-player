"""The volume rules end to end on a real Windows desktop (#283): the exe's own worker and keys at the listener's
integrity level, the real page in a real browser whose sound reaches the runner's sound card, real key presses,
and the real Windows volume read back from Windows' own change events. tests/exe/e2e.py builds the harness and says
why it is built that way.

The rules are the owner's: every automatic change is inaudible and the player is never louder than the listener's
level (2026-12-04, dev/SPEC.md H3); the listener sets the level with the Windows volume, and a raise while the music
plays never lowers it (2026-12-30, #104); a key tap raises toward the level by a third of what is left and never
sets it (2026-12-08); holding the key lowers Windows; Windows goes back to 50% unheard (dev/volume-flow.md). The
numbers come from the design on #280.

This file landed before the new volume module, so it ran against the page's own volume flow first. A case that the
page's flow breaks is marked @unittest.expectedFailure with the issue whose change fixes it: #285 (the worker's
volume module owns the Windows volume) or #286 (the volume key only sends commands). A marked case that passes
fails the run, so the fix removes its mark (tests/exe/README.md, "Findings").

Each case starts from its own state: the Windows volume set before the page opens, a fresh browser profile, and,
where a case needs one, a stored volume flow as an earlier run of the page would have left it (`start`). Each case
puts the keys file and the Windows volume back and closes its browser; the worker and the keys run for the class.
"""
import math
import os
import time
import unittest

from tests.exe import e2e, live

SETTLE_S = 6.5          # a gesture settles 4 s after its last change, checked at least once a second, plus margin
EVENT_MARGIN_S = 0.03   # the clocks of the test and the observer are one clock, read at a coarse tick


def start(windows=50, gain=None):
    """The state a case starts from. `windows`: the Windows volume in percent, set before the page opens. `gain`:
    a stored volume flow with this gain in dB and the listener's level at what Windows `windows` plays at full gain,
    so that what is heard starts `-gain` dB below the level. Without `gain` the page starts fresh: full gain, and its
    first look makes what it hears the listener's level."""
    def mark(test):
        test.start = {"windows": windows, "gain": gain}
        return test
    return mark


@live.ONLY_ON_CI
class VolumeRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        e2e.require_websocket()
        if not e2e.find_edge():
            raise AssertionError("the runner has no msedge.exe for the end-to-end volume test")
        live.stop_player()
        try:
            os.remove(live.hotkeys_file())          # the default keys: left Ctrl = volume, right Ctrl = next track
        except OSError:
            pass
        live.set_volume(50)
        cls.observer = e2e.Observer()
        cls.addClassCleanup(cls.observer.stop)
        cls.addClassCleanup(live.stop_player)
        ping = e2e.start_player()
        if live.integrity(ping["pid"]) != live.ORDINARY:
            raise AssertionError("the worker does not run at the listener's integrity level")
        time.sleep(2)                                   # the shell and the worker both start the keys; one leaves
        keys = e2e.player_processes("keys.py")
        if not keys or any(live.integrity(pid) != live.ORDINARY for pid in keys):
            raise AssertionError(f"the keys do not run at the listener's integrity level: {keys}")
        cls.keyboard = live.Keyboard()
        cls.addClassCleanup(cls.keyboard.release_all)
        cls.mouse = e2e.Mouse()
        cls.tracks = e2e.Tracks()

    def setUp(self):
        begin = getattr(getattr(self, self._testMethodName), "start", {"windows": 50, "gain": None})
        self.timeline = e2e.Timeline(self.id())
        self.keyboard.release_all()
        self.assertIsNotNone(live.api("/api/ping", timeout=3)[0], "the worker does not answer")
        live.set_volume(begin["windows"])
        windows = self.observer.wait_scalar(begin["windows"] / 100)
        self.assertIsNotNone(windows, f"Windows did not report {begin['windows']}%: {self.observer.latest()}")
        store = None if begin["gain"] is None else {"gainDb": begin["gain"], "ceilingDb": windows["db"]}
        self.timeline.note("start", windows=windows["db"], scalar=windows["scalar"], store=store,
                           endpoint=self.observer.start.get("range"))
        self.edge = e2e.Edge()
        self.addCleanup(self.edge.stop)
        self.page = e2e.Page(self.edge.port, self.tracks, store)
        self.addCleanup(self.page.close)
        self.page.wait_sounding(30)
        self.ear = e2e.Ear(self.observer, self.page, self.timeline)
        pid = self.page.pid()
        if not live.wait_until(lambda: (live.api("/api/alive", timeout=3)[1] or {}).get("active") == pid, 10, 0.25):
            self.fail(f"the worker does not send the keys' commands to this page ({pid}): {live.api('/api/alive')[1]}")
        self.assertIsNotNone(live.wait_until(self.ear.level, 10, 0.25), "the player has no level for the listener. "
                             + self.why())
        self.assertIsNotNone(self.ear.heard(), "nothing is heard although the page plays. " + self.why())
        self.timeline.note("ready", level_from=self.ear.level_from, sessions=(self.observer.last("sessions") or {}))

    def tearDown(self):
        self.keyboard.release_all()
        self.timeline.save()
        self.page.close()
        self.edge.stop()                                # before Windows goes back, which the page would see
        self.assertTrue(live.reset_keys_file(), "keys.py did not go back to the default keys within 6 s")
        live.set_volume(50)

    # ---- helpers ----

    def why(self):
        """The case so far, for a failure message: the harness's readings and Windows' events."""
        events = [{k: line[k] for k in ("t", "scalar", "db", "null_context")}
                  for line in self.observer.events(self.timeline.t0)][-12:]
        return f"\nWhat the case saw:\n{self.timeline.tail()}\nWindows' events since the case began: {events}"

    def heard(self):
        value = self.ear.heard()
        self.assertIsNotNone(value, "no steady reading of what is heard. " + self.why())
        return value

    def level(self):
        value = self.ear.level()
        self.assertIsNotNone(value, "the player lost the listener's level. " + self.why())
        return value

    def tap(self):
        """One quick tap of the volume key; returns (when it went down, when it came up)."""
        down = time.time()
        self.keyboard.tap("LCTRL")
        return down, time.time()

    def hold(self, key, seconds):
        down = time.time()
        self.keyboard.down(key)
        time.sleep(seconds)
        self.keyboard.up(key)
        return down, time.time()

    def lowered(self, since, until, below):
        """Windows' events between `since` and `until` that left the volume below the scalar `below`."""
        return [e for e in self.observer.events(since - EVENT_MARGIN_S, until) if e["scalar"] < below]

    # ---- (a) taps ----

    @start(windows=50, gain=-12)
    def test_a1_taps_raise_what_is_heard_toward_the_listeners_level(self):
        level, heard = self.level(), self.heard()
        self.assertLess(heard, level - 6, "the case needs room below the level. " + self.why())
        for number in range(1, 5):
            before = heard
            self.tap()
            time.sleep(0.7)
            heard = self.heard()
            if number == 1:
                # Up to 0.5 dB short is allowed: today's page may read Windows during the flyout's volume-up press
                # and then raise from there (#286). More than 0.25 dB over would be louder than the rule.
                wanted = e2e.after_tap(before, level)
                self.assertTrue(wanted - 0.5 <= heard <= wanted + 0.25, f"the first tap took what is heard to "
                                f"{heard:.2f} dB, not a third of what is left up to the level ({wanted:.2f} dB). "
                                + self.why())
            self.assertGreater(heard, before + 0.2, f"tap {number} did not raise what is heard. " + self.why())
            self.assertLessEqual(heard, level + 0.05, f"tap {number} went above the listener's level. " + self.why())

    # Known: #285. The keys flash Windows' volume flyout with a volume-up and a volume-down press after every tap, and
    # the page takes any change it reads in between for the listener's hand; four seconds later it makes what is heard
    # after the tap the listener's level. Whether the page reads between the two presses is a race, so this case may
    # pass on a run where it never does.
    @unittest.expectedFailure
    @start(windows=50, gain=-12)
    def test_a2_the_level_holds_after_taps(self):
        level = self.level()
        first = time.time()
        for _ in range(5):
            self.tap()
            time.sleep(0.7)
        end = time.time() + 5.5
        while time.time() < end:
            self.assertAlmostEqual(self.level(), level, delta=0.05,
                                   msg="a tap moved the listener's level (taps never set it). Windows' events during "
                                       f"the taps: {len(self.observer.events(first))}. " + self.why())
            time.sleep(0.5)

    # ---- (b) and (c) a tap leaves Windows alone ----

    # Known: #286. After every tap the keys press volume up and volume down to show Windows' flyout, which moves the
    # Windows volume twice. This assumes the runner's shell acts on those presses; if it does not, the case passes.
    @unittest.expectedFailure
    @start(windows=50, gain=-12)
    def test_b_a_tap_the_gain_can_take_does_not_move_windows(self):
        heard = self.heard()
        down, up = self.tap()
        time.sleep(1.2)
        self.assertGreater(self.heard(), heard + 1.0, "the tap did not reach the page. " + self.why())
        self.assertEqual(self.observer.events(down - EVENT_MARGIN_S, up + 1.0), [],
                         "a tap that the gain alone could take moved the Windows volume. " + self.why())

    # Known: #286. At 100% the flyout's volume-up press does nothing and its volume-down press leaves Windows at 98%,
    # which the page then makes the listener's lower level. Like (b) this needs the runner's shell to act on them.
    # The taps come within a few seconds of the first sound, before the first drain step gives the return to 50%
    # room for a step of its own.
    @unittest.expectedFailure
    @start(windows=100)
    def test_c_at_full_windows_and_full_gain_taps_change_nothing(self):
        level, heard = self.level(), self.heard()
        for number in range(1, 4):
            before = self.ear.windows()["scalar"]
            down, up = self.tap()
            time.sleep(0.9)
            self.assertEqual(self.lowered(down, up + 0.85, before - 0.01), [],
                             f"tap {number} at the top lowered the Windows volume. " + self.why())
            self.assertLessEqual(self.heard(), heard + 0.05, f"tap {number} made it louder. " + self.why())
        time.sleep(4.5)
        self.assertAlmostEqual(self.level(), level, delta=0.05, msg="taps at the level moved it. " + self.why())

    # ---- (d) the listener's hand ----

    @start(windows=50)
    def test_d1_a_hand_raise_at_full_gain_sets_the_level(self):
        level = self.level()
        e2e.hand_ramp(50, 70)
        time.sleep(0.3)
        raised = self.heard()
        time.sleep(SETTLE_S)
        now = self.level()
        self.assertGreater(now, level + 0.5, "a raise by hand did not become the listener's level. " + self.why())
        self.assertAlmostEqual(now, raised, delta=0.15, msg="the new level is not what was heard after the raise. "
                               + self.why())

    # Known: #285. The page makes what is heard when a gesture settles the level, in either direction, so a raise
    # that cannot reach the old level after the gain has drained lowers it.
    @unittest.expectedFailure
    @start(windows=50, gain=-12)
    def test_d2_a_hand_raise_after_the_gain_drained_never_lowers_the_level(self):
        level, heard = self.level(), self.heard()
        e2e.hand_ramp(50, 70)
        time.sleep(0.3)
        self.assertGreater(self.heard(), heard + 0.5, "the raise did not reach what is heard. " + self.why())
        time.sleep(SETTLE_S)
        self.assertGreaterEqual(self.level(), level - 0.05, "a raise by hand lowered the listener's level. "
                                + self.why())

    # ---- (e) silence ----

    # Known: #285. The page follows the Windows volume while the music is paused as if it played: the raise settles
    # as the listener's new level, and the music comes back at it.
    @unittest.expectedFailure
    @start(windows=50)
    def test_e_a_windows_raise_while_paused_does_not_come_back_louder(self):
        level, heard = self.level(), self.heard()
        self.hold("RCTRL", 0.9)                          # a held skip key pauses (PAUSE_HOLD_MS is 600)
        self.assertTrue(live.wait_until(lambda: not self.page.playing().get("audio"), 3), "the hold did not pause. "
                        + self.why())
        e2e.hand_ramp(50, 80)
        time.sleep(SETTLE_S)
        self.hold("RCTRL", 0.9)
        self.assertTrue(live.wait_until(lambda: self.page.playing().get("audio"), 5), "the hold did not resume. "
                        + self.why())
        end, loudest = time.time() + 3, -math.inf
        while time.time() < end:
            loudest = max(loudest, self.ear.heard() or -math.inf)
        self.assertLessEqual(loudest, max(heard, level) + 0.05, "the music came back louder after a Windows raise in "
                             "silence. " + self.why())
        self.assertLessEqual(self.level(), level + 0.05, "a raise in silence set the listener's level. " + self.why())

    # ---- (f) the return to 50% ----

    def assert_the_return_keeps_heard_steady(self, seconds=30):
        """Windows walks toward 50% (0.5 dB every 2 s) while the gain makes up for every step: what is heard never
        rises above where it started. Fails as well when Windows did not come 2 dB closer to 50%, since then there
        was nothing to check."""
        windows, first = self.ear.windows(), self.heard()
        loudest, end = first, time.time() + seconds
        while time.time() < end:
            loudest = max(loudest, self.ear.heard() or -math.inf)
            if abs(self.ear.windows()["scalar"] * 100 - 50) <= 1:
                break
        self.assertLessEqual(loudest, first + 0.05, "a step of the return to 50% was heard as louder. " + self.why())
        now = self.ear.windows()
        closer = abs(now["scalar"] - 0.5) < abs(windows["scalar"] - 0.5)
        self.assertTrue(closer and (abs(now["db"] - windows["db"]) >= 2.0 or abs(now["scalar"] * 100 - 50) <= 1),
                        f"the return to 50% did not bring Windows 2 dB closer within {seconds} s. " + self.why())

    @start(windows=80, gain=-12)
    def test_f1_the_return_from_above_keeps_what_is_heard_steady(self):
        self.assert_the_return_keeps_heard_steady()

    @start(windows=25)
    def test_f2_the_return_from_below_keeps_what_is_heard_steady(self):
        self.assert_the_return_keeps_heard_steady()

    # ---- (g) holding the key ----

    @start(windows=60)
    def test_g_holding_left_ctrl_lowers_windows_and_settles_a_lower_level(self):
        level, before = self.level(), self.ear.windows()["scalar"]
        self.hold("LCTRL", 1.5)
        time.sleep(0.3)
        self.assertLessEqual(self.ear.windows()["scalar"], before - 0.10, "holding the volume key did not lower the "
                             "Windows volume by 10 points or more. " + self.why())
        time.sleep(SETTLE_S - 0.3)
        heard, now = self.heard(), self.level()
        self.assertLess(now, level - 3.0, "the lowering did not become the listener's level. " + self.why())
        self.assertAlmostEqual(now, heard, delta=0.15, msg="the new level is not what is heard. " + self.why())

    # ---- (h) left Ctrl that is not a volume gesture ----

    # Known: #286. The keys see no mouse, so left Ctrl held for the wheel is a hold, and Windows goes down 2 points
    # every 75 ms from 300 ms on.
    @unittest.expectedFailure
    @start(windows=50, gain=-12)
    def test_h1_left_ctrl_with_the_mouse_wheel_does_not_lower(self):
        window = live.open_front_window("e2e neutral window", administrator=False)
        self.addCleanup(live.stop, window)
        x, y = self.mouse.over("e2e neutral window")
        self.assertEqual(self.mouse.owner_at(x, y), window.pid, "the wheel would not turn over the neutral window")
        heard, before = self.heard(), self.ear.windows()["scalar"]
        down = time.time()
        self.keyboard.down("LCTRL")
        time.sleep(0.1)
        self.mouse.wheel(-1)
        time.sleep(0.6)
        self.mouse.wheel(-1)
        time.sleep(0.5)
        self.keyboard.up("LCTRL")
        up = time.time()
        time.sleep(1.2)
        self.assertEqual(self.lowered(down, up + 1.0, before - 0.001), [], "left Ctrl with the mouse wheel lowered "
                         "the Windows volume. " + self.why())
        now = self.heard()
        self.assertGreaterEqual(now, heard - 0.1, "left Ctrl with the mouse wheel made it quieter. " + self.why())
        self.assertLessEqual(now, heard + 0.05, "left Ctrl with the mouse wheel counted as a tap. " + self.why())

    # Known: #286. Today a hold starts at 300 ms, so a 0.4 s press takes Windows down 4 points and sends no tap; the
    # design of #280 starts a hold at 500 ms.
    @unittest.expectedFailure
    @start(windows=50, gain=-12)
    def test_h2_a_slow_tap_of_left_ctrl_is_a_tap_and_does_not_lower(self):
        heard, before = self.heard(), self.ear.windows()["scalar"]
        down, up = self.hold("LCTRL", 0.4)
        time.sleep(1.2)
        self.assertEqual(self.lowered(down, up + 1.0, before - 0.001), [], "a 0.4 s press of the volume key lowered "
                         "the Windows volume. " + self.why())
        self.assertGreater(self.heard(), heard + 1.0, "a 0.4 s press of the volume key did not raise as a tap. "
                           + self.why())


if __name__ == "__main__":
    unittest.main()
