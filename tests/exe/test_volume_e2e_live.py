"""The volume rules end to end on a real Windows desktop (#283): the exe's own worker and keys at the listener's
integrity level, the real page in a real browser whose sound reaches the runner's sound card, real key presses,
and the real Windows volume read back from Windows' own change events. tests/exe/e2e.py builds the harness and says
why it is built that way.

The rules are the owner's: every automatic change is inaudible and the player is never louder than the listener's
level (2026-12-04, dev/SPEC.md H3); the listener sets the level with the Windows volume, and a raise while the music
plays never lowers it (2026-12-30, #104); a key tap raises toward the level by a third of what is left, never past
it, and at the level raises the level itself toward Windows 100% at full gain (2026-12-08 and 2026-12-31, #354); holding the key lowers
Windows; the player never moves Windows by itself (2026-12-31, #442, docs/adr/0013; dev/volume-flow.md). The
numbers come from the design on #280.

This file landed before the new volume module, so it ran against the page's own volume flow and the old keys first.
Since #285 the worker's volume owner (volume/owner.py) reads and sets the Windows volume, and the page only plays the
gain it publishes; the cases that the page's flow broke (a2, d2, e) lost their marks with it. Since #286 the volume
key only sends commands to the worker and presses no Windows Volume key, and a tap lasts up to 500 ms; the cases that
the old keys broke (b, c, h1, h2) lost theirs with it, so no case is marked. A case that breaks on a known bug again
can be marked with live.known, the issue whose change fixes it and the words of the rule it breaks: only a failure of
that rule then counts as known, a broken precondition or harness is an error, and a marked case that passes fails
the run, so the fix removes its mark (tests/exe/README.md, "Findings").

Each case starts from its own state: the Windows volume set before the page opens, a fresh browser profile, and,
where a case needs one, a stored volume flow as an earlier run of the page would have left it (`start`). Each case
puts the keys file and the Windows volume back and closes its browser; the worker and the keys run for the class.
After every case, tearDown checks the whole case at every change of Windows and of the gain: what was heard never
rose above the listener's level in force, except while the listener's own hand made it louder. A case waits with
`wait`, which reads the page and the level four times a second, so the level in force is known at every moment. Only
a short timed key press (`hold`, and h1's left Ctrl with the wheel) sleeps instead: the keys tell a tap from a long
press by its length, and one slow read inside it would stretch it. Since #443 a long press of the volume key does
nothing (case g).
"""
import math
import os
import time
import unittest

from tests.exe import e2e, live, volume_observer

SETTLE_S = 6.5          # a gesture settles 4 s after its last change, checked at least once a second, plus margin
EVENT_MARGIN_S = 0.03   # the test and the observer read one clock (e2e.clock); Windows calls the observer a moment late
KNOWN_SHARE = 0.9       # what was heard must be known for this share of a checked span, or the check saw too little
READ_IN_PRESS_S = 1.0   # a key press shorter than this is timed by a plain sleep, with no read of the page in it
PRESS_HOLD_S = 0.5      # a press of the volume key this long is no tap (keys.py TAP_MAX_MS, the owner 2026-12-30)

# The words of each rule that a case checks: the rule's assertion carries them, and no other assertion of its case
# does, so a mark of live.known on its case would count only that failure as known.
A2_RULE = "a Windows change that came back moved the listener's level"
B_RULE = "a tap that the gain alone could take moved the Windows volume"
C_RULE = "at the top lowered the Windows volume"
D2_RULE = "a raise by hand lowered the listener's level"
E_RULE = "the music came back louder after a Windows raise in silence"
F_RULE = "the player moved the Windows volume by itself"
G_RULE = "holding the volume key changed the volume"
H1_RULE = "left Ctrl with the mouse wheel lowered the Windows volume"
H2_RULE = "a 0.4 s press of the volume key lowered the Windows volume"


def start(windows=50, gain=None):
    """The state a case starts from. `windows`: the Windows volume in percent, set before the page opens. `gain`:
    a stored volume flow with this gain in dB and the listener's level at what Windows `windows` plays at full gain,
    so that what is heard starts `-gain` dB below the level. Without `gain` the page starts fresh: full gain, and the
    first look (R8) makes what is heard the listener's level."""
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
        # Before the player starts, so that nothing but the observer sees these sets.
        cls.delays = e2e.measure_callback(cls.observer)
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
        cls.check_the_runner()

    @classmethod
    def check_the_runner(cls):
        """Once for the class, what every case needs from the runner: a page in its Edge sounds, the worker names it
        the active page (so the keys' commands reach it), and Windows lists an active msedge.exe audio session on the
        endpoint the observer watches (so the sound reaches the volume that the cases move). A runner where one of
        these fails fails the class once, which tests/exe/run.py retries as one, instead of every case in turn."""
        timeline = e2e.Timeline(f"{cls.__module__}.{cls.__qualname__}.check_the_runner")
        edge = e2e.Edge()
        try:
            page = e2e.Page(edge.port, cls.tracks, timeline=timeline)
            try:
                page.wait_sounding(30)
                sounding_at = e2e.clock()
                pid = page.pid()
                alive = live.wait_until(lambda: (live.api("/api/alive", timeout=3)[1] or {}).get("active") == pid,
                                        10, 0.25)
                if not alive:
                    raise AssertionError(f"the worker does not name the runner's page ({pid}) as the active page: "
                                         f"{live.api('/api/alive')[1]}")
                session = live.wait_until(lambda: cls.observer.session("msedge.exe", sounding_at),
                                          2 * volume_observer.SESSIONS_EVERY_S + 2, 0.25)
                if not session:
                    lines = cls.observer.sessions.poll()[-3:]
                    errors = cls.observer.sessions_errors
                    said = errors.read_text(encoding="utf-8", errors="replace")[-1000:] if errors.exists() else ""
                    raise AssertionError(f"Windows lists no active msedge.exe audio session on "
                                         f"{cls.observer.start.get('name')!r} while the page sounds: {lines}\n{said}")
            finally:
                page.close()
        finally:
            edge.stop()
            timeline.save()                             # its "page" note, also when the page did not open

    def setUp(self):
        begin = getattr(getattr(self, self._testMethodName), "start", {"windows": 50, "gain": None})
        self.timeline = e2e.Timeline(self.id())
        # Saved by a cleanup, which runs after tearDown and also when setUp fails, so that cache/e2e.log and the job
        # log keep how the page opened (the "page" note, which e2e.Page writes) whatever failed after it.
        self.addCleanup(self.timeline.save)
        self.gestures = []                  # spans in which the listener's own hand made it louder (`by_hand`)
        self.silences = []                  # spans in which the case paused the music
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
        self.page = e2e.Page(self.edge.port, self.tracks, store, timeline=self.timeline)
        self.addCleanup(self.page.close)
        self.page.wait_sounding(30)
        self.sounding_at = e2e.clock()
        self.ear = e2e.Ear(self.observer, self.page, self.timeline, delays=self.delays)
        pid = self.page.pid()
        if not live.wait_until(lambda: (live.api("/api/alive", timeout=3)[1] or {}).get("active") == pid, 10, 0.25):
            self.fail(f"the worker does not send the keys' commands to this page ({pid}): {live.api('/api/alive')[1]}")
        # The owner keeps the level it had while it followed, after the last case's page closed: a level alone is no
        # sign that it leads this page yet, and a tap before it does is not this case's tap. So the case waits for the
        # lead first and then for the level: a page with no stored level has none at the lead entry, until the owner's
        # first look (R8) a tick later, and the case's first self.level() would find none.
        self.assertTrue(live.wait_until(lambda: self.ear.leads(pid), 10, 0.25),
                        f"the volume owner does not lead this page ({pid}) audibly. " + self.why())
        self.assertTrue(live.wait_until(lambda: self.ear.level() is not None, 10, 0.25),
                        "the player has no level for the listener. " + self.why())
        self.assertIsNotNone(self.ear.heard(), "nothing is heard although the page plays. " + self.why())
        self.ready_at = e2e.clock()
        self.timeline.note("ready", level_from=self.ear.level_from)

    def tearDown(self):
        self.keyboard.release_all()
        try:
            above, share = self.above_the_level()
        finally:
            self.page.close()
            self.edge.stop()                            # before Windows goes back, which the page would see
            reset = live.reset_keys_file()
            live.set_volume(50)
        self.assertGreaterEqual(share, KNOWN_SHARE, f"what was heard is known for only {share:.0%} of the case "
                                "outside its pauses, so the whole-case check saw too little. " + self.why())
        self.assertEqual(above, [], "what is heard rose above the listener's level, outside their own raises. "
                         + self.why())
        self.assertTrue(reset, "keys.py did not go back to the default keys within 6 s")

    def above_the_level(self):
        """The whole case, from the end of setUp, at every change of Windows and of the gain: the stretches in which
        what was heard rose above the listener's level in force (the owner 2026-12-04: never louder than their
        level), outside `self.gestures`, and the share of the case outside `self.silences` in which what was heard
        is known. Stretches shorter than the two clocks can order are left out."""
        self.ear.level()                                # a reading at the end, for the last stretch
        segments = self.ear.segments(self.ready_at)
        shortest = self.shortest("whole case")
        found = e2e.above_the_level(segments, self.ear.levels, self.gestures, shortest)
        share = e2e.known_share(segments, self.silences)
        unknown = sum(1 for _, _, heard in segments if heard is not None and math.isnan(heard))
        described = [f"{most + 0.05:+.2f} dB above for {(end - start) * 1000:.0f} ms, {start - self.timeline.t0:.3f} s "
                     "into the case" for start, end, most in found]
        self.timeline.note("whole case", changes=len(segments), unknown=unknown, known=round(share, 3),
                           above=described, clock=self.ear.describe_clocks())
        return described, share

    # ---- helpers ----

    def shortest(self, check):
        """Ear.shortest for the check named `check`. A delay too late for the timeline fails the check with the case
        so far, after a note under the check's name, so that cache/e2e.log and the job log's group of every case's
        checks show why the check never ran."""
        try:
            return self.ear.shortest()
        except AssertionError as late:
            self.timeline.note(check, late=str(late), clock=self.ear.describe_clocks())
            raise AssertionError(f"{late}. " + self.why()) from None

    def endpoint_top(self):
        """Windows' 100% in dB, the top of the endpoint's range as the observer read it; None when it did not say."""
        span = (getattr(self.observer, "start", None) or {}).get("range")
        return span[1] if isinstance(span, (list, tuple)) and len(span) > 1 and span[1] is not None else None

    def why(self):
        """The case so far, for a failure message: the harness's readings, Windows' audio sessions, events and
        re-reads, and how well the page's clock is linked to the test's."""
        seen = self.observer.seen(self.timeline.t0)
        sessions = next((line.get("sessions") for line in reversed(self.observer.sessions.poll())
                         if line.get("kind") == "sessions" and line["t"] >= self.timeline.t0), None)
        clocks = self.ear.describe_clocks() if getattr(self, "ear", None) else "no page yet"
        return (f"\nWhat the case saw:\n{self.timeline.tail()}\nAudio sessions during the case: {sessions}\n"
                f"Clocks: {clocks}\nWindows' events and re-reads since the case began: {seen}")

    def heard(self):
        value = self.ear.heard()
        self.assertIsNotNone(value, "no steady reading of what is heard. " + self.why())
        return value

    def level(self):
        value = self.ear.level()
        self.assertIsNotNone(value, "the player lost the listener's level. " + self.why())
        return value

    def tap(self):
        """One quick tap of the volume key; returns (when it went down, when it came up) on e2e.clock()."""
        down = e2e.clock()
        self.keyboard.tap("LCTRL")
        return down, e2e.clock()

    def wait(self, seconds):
        """Wait, reading the page and the level on the way (e2e.Ear.wait)."""
        self.ear.wait(seconds)

    def hold(self, key, seconds):
        """Hold `key` for `seconds`; returns (when it went down, when it came up) on e2e.clock(). A press shorter
        than READ_IN_PRESS_S is timed with a plain sleep: one slow read of the page inside it (wait) would stretch it
        by as long as the read took, and the keys tell a tap from a hold by the press's length. No level settles
        inside so short a press (a gesture settles seconds after its last change), so the reading before it holds
        until the next. A longer press reads on the way."""
        down = e2e.clock()
        self.keyboard.down(key)
        if seconds < READ_IN_PRESS_S:
            time.sleep(seconds)
        else:
            self.wait(seconds)
        self.keyboard.up(key)
        return down, e2e.clock()

    def by_hand(self, *points):
        """The listener's hand on the Windows volume (e2e.hand_steps). Their own raise is louder by their doing until
        it settles, so the whole-case check leaves this span and SETTLE_S after it out. Returns when it began. Its
        sets also measure how late Windows calls the observer (e2e.callback_delays)."""
        begin = e2e.clock()
        sets = e2e.hand_steps(points)
        self.gestures.append((begin, e2e.clock() + SETTLE_S))
        self.wait(0.3)                                  # Windows' last events reach the observer's file
        self.ear.delays.extend(e2e.callback_delays(sets, self.observer.events(begin)))
        return begin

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
            self.wait(0.7)
            heard = self.heard()
            if number == 1:
                # The volume owner plans the tap from what it reads and the gain it publishes, and no Windows Volume
                # key press moves Windows around it any more, so the first tap lands within 0.25 dB of a third of
                # what is left: the readings' error, and a drain step of 0.04 dB that may fall between them.
                wanted = e2e.after_tap(before, level)
                self.assertTrue(wanted - 0.25 <= heard <= wanted + 0.25, f"the first tap took what is heard to "
                                f"{heard:.2f} dB, not a third of what is left up to the level ({wanted:.2f} dB). "
                                + self.why())
            self.assertGreater(heard, before + 0.2, f"tap {number} did not raise what is heard. " + self.why())
            self.assertLessEqual(heard, level + 0.05, f"tap {number} went above the listener's level. " + self.why())

    # After taps, a Windows change that comes back, 2 points up and back with the middle held a second so that any
    # reader sees it, leaves the level: its net is zero (R3 of #280: only a net raise of 0.5 dB or more, or a net
    # lowering, sets it), and taps under the level never set it (R5). Four taps from 12 dB under the level reach it
    # (the fourth third would be under 1 dB, so it goes all the way); a fifth would raise the level (#354). The old keys made such a pair after every tap, a volume-up and a
    # volume-down press for Windows' flyout less than a millisecond apart, and the page's own flow before #285 took a
    # change it read between them for the listener's hand. The keys press no Windows key since #286, so the case
    # makes the change itself.
    @start(windows=50, gain=-12)
    def test_a2_after_taps_a_windows_change_that_comes_back_leaves_the_level(self):
        level = self.level()
        for _ in range(4):
            self.tap()
            self.wait(0.7)
        self.assertAlmostEqual(self.level(), level, delta=0.05, msg="taps under the level moved it. " + self.why())
        begin = self.by_hand((52, 1.0), (50, 0))
        went = [e for e in self.observer.events(begin) if abs(e["scalar"] - 0.52) < 0.006]
        self.assertTrue(went and self.observer.wait_scalar(0.5, 2), "the change by hand did not reach Windows. "
                        + self.why())
        end = e2e.clock() + SETTLE_S
        while e2e.clock() < end:
            self.assertAlmostEqual(self.level(), level, delta=0.05, msg=f"after taps, {A2_RULE}. " + self.why())
            self.wait(0.5)

    # At the level a tap raises the level itself (the owner 2026-12-31, #354): a third of what is left up to Windows
    # 100% at full gain, Windows for all of it here since the gain is already full, and what it made heard is the new
    # level. That raise is the listener's own, so the whole-case check leaves the tap's moment out (`self.gestures`):
    # the page's level reading comes up to a quarter second after Windows lands.
    @start(windows=50)
    def test_a3_a_tap_at_the_level_raises_the_level(self):
        level, heard = self.level(), self.heard()
        self.assertAlmostEqual(heard, level, delta=0.25, msg="the case needs to start at the level. " + self.why())
        before = self.ear.windows()["scalar"]
        down, up = self.tap()
        self.gestures.append((down, up + 2.0))
        self.wait(1.5)
        raised, heard = self.level(), self.heard()
        self.assertGreater(self.ear.windows()["scalar"], before + 0.01, "the tap did not raise Windows. " + self.why())
        self.assertGreater(raised, level + 0.9, f"a tap at the level raised the level by {raised - level:.2f} dB, not "
                           "a third of the way to the top. " + self.why())
        self.assertAlmostEqual(heard, raised, delta=0.25, msg="what the tap made heard is not the new level. "
                               + self.why())

    # ---- (b) and (c) a tap leaves Windows alone ----

    # A tap that the gain alone can take leaves Windows alone: the keys send volup and press no Windows Volume key
    # (#278, #286), and the volume owner raises the gain first (R5). The old keys pressed volume up and volume down for
    # Windows' flyout after every tap, which moved Windows twice (seen on the runner: 52% and back to 50%).
    @start(windows=50, gain=-12)
    def test_b_a_tap_the_gain_can_take_does_not_move_windows(self):
        heard = self.heard()
        down, up = self.tap()
        self.wait(1.2)
        self.assertGreater(self.heard(), heard + 1.0, "the tap did not reach the page. " + self.why())
        self.assertEqual(self.observer.events(down - EVENT_MARGIN_S, up + 1.0), [], B_RULE + ". " + self.why())

    # At 100% Windows and full gain the music is at the level, so a tap raises nothing and lowers nothing (R5): no
    # Windows Volume key press, which at 100% left Windows at 98% with the old keys and set a lower level, and no level
    # moved by the taps.
    @start(windows=100)
    def test_c_at_full_windows_and_full_gain_taps_change_nothing(self):
        level, heard = self.level(), self.heard()
        for number in range(1, 4):
            before = self.ear.windows()["scalar"]
            down, up = self.tap()
            self.wait(0.9)
            self.assertEqual(self.lowered(down, up + 0.85, before - 0.01), [],
                             f"tap {number} {C_RULE}. " + self.why())
            self.assertLessEqual(self.heard(), heard + 0.05, f"tap {number} made it louder. " + self.why())
        self.wait(4.5)
        self.assertAlmostEqual(self.level(), level, delta=0.05, msg="taps at the level moved it. " + self.why())

    # ---- (d) the listener's hand ----

    @start(windows=50)
    def test_d1_a_hand_raise_at_full_gain_sets_the_level(self):
        level = self.level()
        self.by_hand(*e2e.ramp(50, 70))
        raised = self.heard()
        self.wait(SETTLE_S)
        now = self.level()
        self.assertGreater(now, level + 0.5, "a raise by hand did not become the listener's level. " + self.why())
        self.assertAlmostEqual(now, raised, delta=0.15, msg="the new level is not what was heard after the raise. "
                               + self.why())

    # A settled raise makes the level the higher of the old level and what is heard (R3, the owner 2026-12-30, #104),
    # so a raise that cannot reach the old level after the gain has drained leaves it. The page's own flow before #285
    # made what was heard the level in either direction, and lowered it.
    @start(windows=50, gain=-12)
    def test_d2_a_hand_raise_after_the_gain_drained_never_lowers_the_level(self):
        level, heard = self.level(), self.heard()
        self.by_hand(*e2e.ramp(50, 70))
        self.assertGreater(self.heard(), heard + 0.5, "the raise did not reach what is heard. " + self.why())
        self.wait(SETTLE_S)
        self.assertGreaterEqual(self.level(), level - 0.05, D2_RULE + ". " + self.why())

    # ---- (e) silence ----

    # A Windows raise while the music is paused just moves Windows: it sets no level (R3: only a gesture during which
    # the music sounded does), and the gain comes down by it before the music sounds again (R7). The page's own flow
    # before #285 followed Windows in a pause as if the music played, and the music came back louder. Checked at every
    # change from the resuming hold on, so a loud moment as the music starts again counts too.
    @start(windows=50)
    def test_e_a_windows_raise_while_paused_does_not_come_back_louder(self):
        level, heard = self.level(), self.heard()
        # The pause the held skip key made before #544; the key now skims while the page shows, so the pause comes
        # as the same command through the worker (POST /api/cmd, as keys.py posts it).
        pausing = e2e.clock()
        live.api("/api/cmd", {"cmd": "pausetoggle"})
        self.assertTrue(live.wait_until(lambda: not self.page.playing().get("audio"), 3), "the pause did not pause. "
                        + self.why())
        self.by_hand(*e2e.ramp(50, 80))
        self.wait(SETTLE_S)
        resuming = e2e.clock()
        live.api("/api/cmd", {"cmd": "pausetoggle"})
        resumed = live.wait_until(lambda: self.page.playing().get("audio"), 5)
        self.silences.append((pausing, e2e.clock()))    # nothing is meant to sound here
        self.assertTrue(resumed, "the resume did not resume. " + self.why())
        self.wait(3)
        ceiling = max(heard, level)
        segments = self.ear.segments(resuming)
        louder = e2e.runs(segments, lambda a, b, value: value - ceiling - 0.05, self.shortest("after the silence"))
        self.assertEqual(louder, [], f"{E_RULE}: up to {max([m for _, _, m in louder] or [0]) + 0.05:+.2f} dB above "
                         f"what was heard before. " + self.why())
        self.assertLessEqual(self.level(), level + 0.05, "a raise in silence set the listener's level. " + self.why())

    # ---- (f) Windows stays where the listener left it ----

    def assert_windows_stays_and_only_the_drain_is_heard(self, rule=F_RULE, seconds=20):
        """The player never moves the Windows volume by itself (the owner 2026-12-31, #442, docs/adr/0013): with Windows
        far from 50% and the gain under 0 dB, nothing moves Windows while the music plays, and what is heard only
        drains (R2), checked at every change of Windows and of the gain (e2e.steady_problems): never louder than where
        it started, and never quieter than that minus the drain. Where it started is what was heard for most of the
        PERIOD_S before (e2e.steady_before), not one sample. Fails as well when what was heard is not known for most
        of the check, since then there was nothing to check."""
        self.heard()                                    # the page plays and Windows has been read
        self.wait(self.sounding_at + e2e.PERIOD_S - e2e.clock())   # a stretch of sound to start from
        since = e2e.clock()
        windows = self.ear.windows()
        first = e2e.steady_before(self.ear.segments(since - e2e.PERIOD_S, since), since)
        self.assertIsNotNone(first, "what was heard is not known for most of the stretch before the steady check. "
                             + self.why())
        self.wait(seconds)
        segments = self.ear.segments(since)
        shortest = self.shortest("steady")
        share = e2e.known_share(segments)
        problems = e2e.steady_problems(segments, first, since, shortest, self.endpoint_top())
        moves = self.observer.events(since, e2e.clock())
        self.timeline.note("steady", first=round(first, 3), changes=len(segments), known=round(share, 3),
                           problems=problems, windows_moves=len(moves), clock=self.ear.describe_clocks())
        self.assertGreaterEqual(share, KNOWN_SHARE, f"what was heard is known for only {share:.0%} of the steady "
                                "check, so it saw too little. " + self.why())
        self.assertEqual(moves, [], rule + ". " + self.why())
        now = self.ear.windows()
        self.assertAlmostEqual(now["scalar"], windows["scalar"], delta=0.005, msg=rule + ". " + self.why())
        self.assertEqual(problems, [], "what was heard changed by more than the drain: " + "; ".join(problems) + ". "
                         + self.why())

    @start(windows=80, gain=-12)
    def test_f1_windows_above_50_stays_where_it_is(self):
        self.assert_windows_stays_and_only_the_drain_is_heard(F_RULE)

    @start(windows=25)
    def test_f2_windows_below_50_stays_where_it_is(self):
        self.assert_windows_stays_and_only_the_drain_is_heard(F_RULE)

    # ---- (g) holding the key ----

    # The owner 2026-12-31 (#443): the volume key only adds, and the listener lowers with the Windows volume. Held
    # 1.5 s, the key sends nothing: Windows stays, nothing rises, and the level stays. Until #443 a hold lowered
    # Windows 2 points about every 90 ms from 0.5 s on, and the lowering became the level.
    @start(windows=60, gain=-6)
    def test_g_holding_left_ctrl_changes_nothing(self):
        level, heard, before = self.level(), self.heard(), self.ear.windows()["scalar"]
        self.hold("LCTRL", 1.5)
        self.wait(SETTLE_S)
        moved = abs(self.ear.windows()["scalar"] - before) > 0.005
        now = self.heard()
        self.assertFalse(moved or now > heard + 0.05 or now < heard - 0.2 or abs(self.level() - level) > 0.05,
                         G_RULE + f" (Windows {before:.3f} -> {self.ear.windows()['scalar']:.3f}, heard {heard:.2f} -> "
                         f"{now:.2f} dB, level {level:.2f} -> {self.level():.2f} dB). " + self.why())

    # ---- (h) left Ctrl that is not a volume gesture ----

    # Left Ctrl held while the mouse wheel turns is a shortcut, not a volume gesture: the wheel cancels the tap
    # (dev/SPEC.md section 10), so Windows does not go down and nothing rises. The old keys heard no mouse and lowered
    # Windows 2 points every 75 ms from 300 ms on.
    @start(windows=50, gain=-12)
    def test_h1_left_ctrl_with_the_mouse_wheel_does_not_lower(self):
        window = live.open_front_window("e2e neutral window", administrator=False)
        self.addCleanup(live.stop, window)
        x, y = self.mouse.over("e2e neutral window")
        self.assertEqual(self.mouse.owner_at(x, y), window.pid, "the wheel would not turn over the neutral window")
        heard, before = self.heard(), self.ear.windows()["scalar"]
        # Timed with plain sleeps, as a short hold() is: a read of the page here could push the first wheel past
        # the 0.5 s after which the press is no tap.
        down = e2e.clock()
        self.keyboard.down("LCTRL")
        time.sleep(0.1)
        self.mouse.wheel(-1)
        time.sleep(0.6)
        self.mouse.wheel(-1)
        time.sleep(0.5)
        self.keyboard.up("LCTRL")
        up = e2e.clock()
        self.wait(1.2)
        self.assertEqual(self.lowered(down, up + 1.0, before - 0.001), [], H1_RULE + ". " + self.why())
        now = self.heard()
        self.assertGreaterEqual(now, heard - 0.1, "left Ctrl with the mouse wheel made it quieter. " + self.why())
        self.assertLessEqual(now, heard + 0.05, "left Ctrl with the mouse wheel counted as a tap. " + self.why())

    # A 0.4 s press of the volume key is a tap, because a tap lasts up to 500 ms (keys.py TAP_MAX_MS, the owner
    # 2026-12-30): it raises as a tap does and never lowers Windows. The old keys started a hold at 300 ms, so that
    # press took Windows down 4 points and sent no tap.
    @start(windows=50, gain=-12)
    def test_h2_a_slow_tap_of_left_ctrl_is_a_tap_and_does_not_lower(self):
        heard, before = self.heard(), self.ear.windows()["scalar"]
        down, up = self.hold("LCTRL", 0.4)
        # A press the harness stretched past a tap's length tests nothing about a slow tap: an error, never the rule.
        self.assertLess(up - down, PRESS_HOLD_S, f"the harness held left Ctrl for {(up - down) * 1000:.0f} ms instead "
                        f"of 0.4 s, too long for a tap, so the case cannot tell a slow tap. " + self.why())
        self.wait(1.2)
        self.assertEqual(self.lowered(down, up + 1.0, before - 0.001), [], H2_RULE + ". " + self.why())
        self.assertGreater(self.heard(), heard + 1.0, "a 0.4 s press of the volume key did not raise as a tap. "
                           + self.why())

    # ---- (i) the page's code swapped in place ----

    # An update from main swaps the page's code in place (M58) right after the listener raised the Windows volume by
    # hand, before the raise settles. The old generation tells the volume owner that it leaves, and the owner keeps
    # leading, with no change of its own, until the new generation's first report (its hello, 1 s at most); there it
    # follows, which settles the raise, and leads the new generation of the same page again with the gain it plays
    # and the level that raise set (#285; R3's follow-settle memory, R7 at the lead entry). Nothing is dropped: the
    # raise is the listener's level, and what is heard never dips while the code changes hands, beyond the drain.
    @start(windows=50)
    def test_i_a_hand_raise_then_a_page_swap_drops_nothing(self):
        level = self.level()
        begin = self.by_hand(*e2e.ramp(50, 70))
        raised = self.heard()
        self.assertGreater(raised, level + 0.5, "the raise did not reach what is heard. " + self.why())
        since = e2e.clock()                             # the raise is over: from here on nothing may dip
        before = e2e.swap_page(self.page, self.timeline)
        self.addCleanup(e2e.PAGE_FILE.write_bytes, before)     # after tearDown has closed the page
        self.wait(SETTLE_S)
        now = self.level()
        self.assertAlmostEqual(now, raised, delta=0.15, msg="after the page swap the raise by hand is not the "
                               "listener's level. " + self.why())
        drain = e2e.DRAIN_STEP_DB * (1 + math.ceil((e2e.clock() - begin) / e2e.drain_every_s(raised, self.endpoint_top())))
        floor = raised - 0.1 - drain
        dips = e2e.runs(self.ear.segments(since), lambda a, b, value: floor - value, self.shortest("page swap"))
        most = max([m for _, _, m in dips] or [0]) + 0.1 + drain
        self.assertEqual(dips, [], f"what was heard dipped up to {most:.2f} dB under the raise while the page's code "
                         "was swapped. " + self.why())


if __name__ == "__main__":
    unittest.main()
