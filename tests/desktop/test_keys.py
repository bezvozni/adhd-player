"""Player keys without AutoHotkey (desktop/windows/hotkeys/keys.py): the key logic, driven by fake key events."""
import itertools
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from desktop.windows.hotkeys import keys as K

Q, P = K.DEFAULTS              # the default volume / skip keys (left Ctrl, right Ctrl)
ESC, A = 0x1B, 0x41
OLD = {"ok": True}             # what a worker without the volume module answers (every worker before #285)
NEW = {"ok": True, "volume": "owner", "said": "raised"}
LATER = object()               # Rig answer: the reply waits until the test calls Rig.answer_now()


class Rig:
    """The key logic with a fake worker, a fake Windows volume, a fake corner label and a fake real keyboard."""

    def __init__(self, volume=50, keys=K.DEFAULTS, answer=OLD):
        self.level, self.sent, self.bodies, self.shown, self.saved = volume, [], [], [], []
        self.window, self.sets, self.times, self.lines, self.waiting = [], [], [], [], []
        self.answer = answer   # the worker's answer to a command that wants one; a function of the body, or LATER
        self.real = set()      # the keys the real keyboard holds now (GetAsyncKeyState)
        self.k = K.Keys(keys, send=self.send, volume=lambda: self.level, set_volume=self.set,
                        show=lambda t, f: self.shown.append(t), hide=lambda: self.shown.append(None),
                        save=self.saved.append, held=self.real.__contains__, hold_ids=itertools.count(1),
                        log=self.lines.append,
                        peek=lambda: self.window.append("peek"), unpeek=lambda: self.window.append("unpeek"))
        self.now = 0

    def send(self, body, reply=None):
        self.bodies.append(body)
        self.sent.append(body["cmd"])
        self.times.append(self.now)
        if reply is not None:
            answer = self.answer(body) if callable(self.answer) else self.answer
            self.waiting.append((body, reply)) if answer is LATER else reply(answer)

    def answer_now(self, answer, hold=None):
        """Answer the commands still waiting (only those of one hold, when given)."""
        for body, reply in [w for w in self.waiting if hold is None or w[0].get("hold") == hold]:
            reply(answer)
            self.waiting.remove((body, reply))

    def set(self, level):
        self.sets.append(level)
        self.level = level
        return level

    def down(self, vk):
        self.real.add(vk)
        self.k.key_down(vk, self.now)

    def up(self, vk):
        self.real.discard(vk)
        self.k.key_up(vk, self.now)

    def press(self, vk, hold=50, step=30):
        self.down(vk)
        self.run(hold, step)
        self.up(vk)

    def run(self, ms, step=30):
        for _ in range(ms // step):
            self.now += step
            self.k.tick(self.now)

    def voldowns(self):
        return [b for b in self.bodies if b["cmd"] == "voldown"]


class KeyLogic(unittest.TestCase):
    def test_skip_tap_and_hold_to_pause(self):
        r = Rig()
        r.press(P)
        self.assertEqual(r.sent, ["altx"])
        r.press(P, hold=700)                   # pause on the right key: hold the next-track key
        self.assertEqual(r.sent, ["altx", "pausetoggle"])

    def test_a_volume_tap_sends_volup_and_nothing_else(self):
        """#278: no Windows volume key presses (they moved the volume), no volume setter: only the command."""
        for answer in (NEW, OLD, None, K.REFUSED):
            r = Rig(volume=50, answer=answer)
            r.press(Q)
            r.run(1000)
            self.assertEqual(r.bodies, [{"cmd": "volup"}], answer)
            self.assertEqual((r.level, r.sets), (50, []), answer)

    def test_the_keys_press_no_keys_of_their_own(self):
        """The flyout came from Volume Up and Volume Down presses in run(), which no unit test drives (#278)."""
        source = Path(K.__file__).read_text(encoding="utf-8")
        for call in ("keybd_event", "SendInput"):
            self.assertNotIn(call, source)

    def test_the_corner_label_says_what_the_worker_answered_for_0_6_s(self):
        cases = [({"ok": True, "volume": "owner", "said": "raised"}, "Громче"),
                 ({"ok": True, "volume": "owner", "said": "at_level"}, "Это твой уровень"),
                 ({"ok": True, "volume": "owner", "said": "silent"}, "Музыка не играет"),
                 ({"ok": True, "volume": "owner", "said": "no_level"}, "Громче"),
                 ({"ok": True, "volume": "owner", "said": "forwarded"}, "Громче"),
                 ({"ok": True, "volume": "owner", "said": ["odd"]}, "Громче"),
                 (OLD, "Громче"),                                  # an older worker: no 'said'
                 ({"error": "no player page open"}, "Громче"),
                 (K.REFUSED, "Музыка не играет")]                  # no worker, so no music from the player
        for answer, text in cases:
            r = Rig(answer=answer)
            r.press(Q)
            r.run(30)                                              # the answer is read on the next tick
            self.assertEqual(r.shown, [text], answer)
            r.run(540)
            self.assertEqual(r.shown, [text], answer)
            r.run(60)                                              # 0.6 s after it showed
            self.assertEqual(r.shown, [text, None], answer)

    def test_no_label_without_an_answer_and_none_over_a_hold(self):
        r = Rig(answer=None)                                       # a timeout: nothing to say
        r.press(Q)
        r.run(1000)
        self.assertEqual(r.shown, [])
        r = Rig(answer=lambda body: LATER if body["cmd"] == "volup" else NEW)
        r.press(Q)
        r.down(Q)
        r.run(600)                                                 # the tap's answer comes during the next hold
        r.answer_now(NEW)
        r.run(100)
        self.assertEqual(r.shown, ["Тише"])
        r.up(Q)
        r.run(1000)
        self.assertEqual(r.shown, ["Тише", None])

    def test_a_press_of_0_4_s_is_a_tap(self):
        r = Rig(answer=OLD)
        r.press(Q, hold=400, step=10)
        r.run(1000)
        self.assertEqual(r.sent, ["volup"])
        self.assertEqual((r.level, r.sets), (50, []))

    def test_the_hold_starts_at_0_5_s(self):
        """The owner 2026-12-30: 0.5 s instead of 0.3 s, so a slow tap still raises."""
        self.assertEqual((K.LOWER_AFTER_MS, K.LOWER_EVERY_MS), (500, 75))
        r = Rig(answer=NEW)
        r.down(Q)
        r.run(490, step=10)
        self.assertEqual((r.sent, r.shown), ([], []))
        r.run(10, step=10)
        self.assertEqual(r.bodies, [{"cmd": "voldown", "hold": 1, "n": 1}])
        self.assertEqual(r.shown, ["Тише"])

    def test_a_hold_sends_voldown_every_75_ms_and_volcancel_on_release(self):
        r = Rig(answer=NEW)
        r.down(Q)
        r.run(800, step=5)
        self.assertEqual(r.voldowns(), [{"cmd": "voldown", "hold": 1, "n": n} for n in range(1, 6)])
        self.assertEqual(r.times, [500, 575, 650, 725, 800])
        r.up(Q)
        self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 1})
        self.assertEqual(r.shown, ["Тише", None])
        r.run(500)
        self.assertEqual(r.sent, ["voldown"] * 5 + ["volcancel"])
        self.assertEqual((r.level, r.sets), (50, []))              # the worker's volume module lowers, not the keys
        r.press(Q, hold=600)                                       # the next hold has an id of its own
        self.assertEqual({b["hold"] for b in r.bodies[6:]}, {2})
        self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 2})

    def test_hold_volume_lowers_windows_itself_with_an_older_worker(self):
        """Every worker before the volume module (#285) answers without "volume": "owner"; with no page open it
        answers 409. The keys then lower Windows themselves, as before, after one voldown that told them so."""
        for answer in (OLD, {"error": "no player page open"}):
            r = Rig(volume=50, answer=answer)
            r.down(Q)
            r.run(500, step=5)
            self.assertEqual(r.bodies, [{"cmd": "voldown", "hold": 1, "n": 1}])
            r.run(5, step=5)                                       # the answer is read: the first step at once
            self.assertEqual(r.sets, [48])
            r.run(225, step=5)
            self.assertEqual(r.sets, [48, 46, 44, 42])
            r.up(Q)
            self.assertEqual(r.sent, ["voldown", "volcancel"])
            r.run(500)
            self.assertEqual(r.level, 42)
            self.assertIn("hold: the worker has no volume module; the keys lower Windows themselves", r.lines)

    def test_hold_volume_lowers_windows_itself_when_no_worker_listens(self):
        r = Rig(volume=50, answer=K.REFUSED)
        r.press(Q, hold=900)
        self.assertLess(r.level, 45)
        self.assertEqual(r.sent, ["voldown", "volcancel"])
        self.assertIn("hold: no worker answers; the keys lower Windows themselves", r.lines)

    def test_a_timeout_never_makes_the_keys_lower_windows(self):
        r = Rig(volume=50, answer=None)
        r.press(Q, hold=1200)
        self.assertEqual((r.level, r.sets), (50, []))
        self.assertGreater(len(r.voldowns()), 5)                   # the hold goes on telling the worker
        self.assertEqual(r.sent[-1], "volcancel")

    def test_an_answer_that_comes_late_decides_then(self):
        r = Rig(volume=50, answer=LATER)
        r.down(Q)
        r.run(800)
        self.assertEqual(r.sets, [])
        self.assertEqual([b["n"] for b in r.voldowns()], [1, 2, 3, 4])
        r.answer_now(OLD)                                          # four late answers from an older worker
        r.run(30)
        self.assertEqual(r.sets, [48])
        r.up(Q)
        self.assertEqual(r.sent[-1], "volcancel")

    def test_an_answer_for_a_hold_that_has_ended_changes_nothing(self):
        r = Rig(volume=50, answer=LATER)
        r.press(Q, hold=700)                                       # the first hold's answers wait
        r.run(300)
        r.down(Q)
        r.run(700)
        r.answer_now(OLD, hold=1)                                  # they come during the second hold
        r.run(300)
        self.assertEqual(r.sets, [])
        r.answer_now(OLD, hold=2)
        r.run(30)
        self.assertEqual(r.sets, [48])
        r.up(Q)
        self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 2})

    def test_another_key_during_a_hold_stops_it(self):
        for answer in (NEW, OLD):
            r = Rig(volume=50, answer=answer)
            r.down(Q)
            r.run(600)
            level, count = r.level, len(r.bodies)
            r.down(A)
            self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 1})
            r.run(300)
            r.up(A)
            r.run(300)                                             # the volume key still down: no new hold
            r.up(Q)
            r.run(300)
            self.assertEqual(len(r.bodies), count + 1, answer)
            self.assertEqual(r.level, level)
            self.assertEqual(r.shown[-1], None)

    def test_auto_repeat_is_one_press(self):
        r = Rig()
        for t in range(5):
            r.k.key_down(P, t * 10)
        r.k.key_up(P, 60)
        self.assertEqual(r.sent, ["altx"])

    def test_the_helper_hands_over_a_tap_a_hold_and_a_shortcut(self):
        """docs/adr/0008: over an administrator window the presses come from the helper instead of Raw Input."""
        r = Rig()
        def key(vk, up=False):
            K.handed_over(r.k, vk, up, r.now)
        key(P), r.run(60), key(P, up=True)
        self.assertEqual(r.sent, ["altx"])
        key(P), r.run(700), key(P, up=True)
        self.assertEqual(r.sent, ["altx", "pausetoggle"])
        for _ in range(2):                              # twice: "another key" must not stay held in between
            key(P), r.run(60), key(0), key(P, up=True)
        self.assertEqual(r.sent, ["altx", "pausetoggle"])
        self.assertEqual(r.k.down, set())

    def test_holding_both_keys_over_an_administrator_window_assigns_nothing(self):
        """The new keys could not be heard there; the next letters typed elsewhere would become the player keys."""
        for first, second, released in itertools.product((True, False), (True, False), ((Q, P), (P, Q))):
            if not (first or second):
                continue
            r = Rig()
            for vk, handed in ((Q, first), (P, second)):
                K.handed_over(r.k, vk, False, 0) if handed else r.k.key_down(vk, 0)
            r.run(4000)
            self.assertFalse(r.k.assigning)
            self.assertEqual(r.window, ["peek"])
            for vk in released:
                K.handed_over(r.k, vk, True, r.now)
                r.run(60)
                self.assertFalse(r.k.assigning, (first, second, released))
            self.assertEqual(r.window, ["peek", "unpeek"])
            r.press(0x48), r.press(0x45)
            self.assertEqual((r.saved, r.sent), ([], []))
            r.press(P)
            self.assertEqual(r.sent, ["altx"])

    def test_a_helper_that_does_not_start_is_tried_ever_more_rarely(self):
        start, tries = K.HelperStart(), []
        for now in range(0, 24 * 3600000, 5000):
            if start.due(now, lambda: True, lambda: None):
                tries.append(now)
        self.assertEqual(tries[:3], [0, 15000, 45000])
        self.assertLess(len(tries), 35)
        self.assertFalse(start.due(now + K.HELPER_REST_MS, lambda: True, lambda: 1))          # it runs
        self.assertTrue(start.due(now + K.HELPER_REST_MS + 15000, lambda: True, lambda: None))   # it has ended: at once
        self.assertFalse(K.HelperStart().due(0, lambda: False, lambda: None))                 # it is turned off

    def test_the_helper_cannot_assign_new_keys(self):
        r = Rig()
        r.k.key_down(Q, 0), r.k.key_down(P, 0), r.run(1600)
        self.assertTrue(r.k.assigning)
        K.handed_over(r.k, 0, False, r.now), K.handed_over(r.k, P, False, r.now)
        self.assertEqual((r.k.assigned, r.saved), ([], []))

    def test_other_keys_do_nothing(self):
        r = Rig()
        r.press(A)
        self.assertEqual((r.sent, r.level), ([], 50))

    def test_both_keys_show_the_window_and_count_down_then_assign_two_keys(self):
        r = Rig()
        r.k.key_down(Q, r.now)
        r.k.key_down(P, r.now)
        self.assertEqual(r.window, ["peek"])                     # shown at once, to look
        r.run(900)
        self.assertTrue(any(t and t.startswith("Переназначение через") for t in r.shown))
        self.assertFalse(r.k.assigning)
        r.run(700)                                               # 1.5 s reached while still held
        self.assertTrue(r.k.assigning)
        r.k.key_up(Q, r.now)
        r.k.key_up(P, r.now)
        for vk in (0x31, 0x32):
            r.press(vk)
        self.assertEqual(r.saved, [(0x31, 0x32)])
        self.assertEqual(r.window, ["peek", "unpeek"])           # the window goes back, the new keys work
        r.press(0x32)
        self.assertEqual(r.sent, ["altx"])

    def test_letting_go_early_and_esc_change_nothing(self):
        r = Rig()
        r.k.key_down(Q, 0); r.k.key_down(P, 0); r.run(300); r.k.key_up(Q, r.now); r.k.key_up(P, r.now)
        self.assertEqual((r.sent, r.level, r.window), ([], 50, ["peek", "unpeek"]))
        r.k.key_down(Q, r.now); r.k.key_down(P, r.now); r.run(1600); r.k.key_up(Q, r.now); r.k.key_up(P, r.now)
        r.press(ESC)
        self.assertEqual(r.saved, [])
        r.press(P)
        self.assertEqual(r.sent, ["altx"])

    def test_settings_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "x_two-keys.txt")
            self.assertEqual(K.load_keys(path), K.DEFAULTS)
            path.write_text("\ufeff20,160", encoding="utf-8")                 # two values (PowerShell BOM)
            self.assertEqual(K.load_keys(path), (20, 160))
            path.write_text("81,80,119", encoding="utf-8")                     # the old separate pause key is ignored
            self.assertEqual(K.load_keys(path), (81, 80))
            K.save_keys(path, (162, 163))
            self.assertEqual(K.load_keys(path), (162, 163))
            path.write_text("5,5", encoding="utf-8")
            self.assertEqual(K.load_keys(path), K.DEFAULTS)


class KeysFileChanges(unittest.TestCase):
    """The keys reread the file when it changed since they last read or wrote it (#128)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name, "x_two-keys.txt")
        self.file = K.KeysFile(self.path)

    def test_no_change_until_somebody_writes_it(self):
        self.assertEqual(self.file.load(), K.DEFAULTS)
        self.assertFalse(self.file.changed())
        self.path.write_text("124,125", encoding="utf-8")
        self.assertTrue(self.file.changed())
        self.assertEqual(self.file.load(), (124, 125))
        self.assertFalse(self.file.changed())

    def test_our_own_save_is_no_change_and_its_removal_is_one(self):
        self.file.save((124, 125))                       # a reassign
        self.assertFalse(self.file.changed())
        self.path.unlink()                               # gone before the next read: back to the default keys
        self.assertTrue(self.file.changed())
        self.assertEqual(self.file.load(), K.DEFAULTS)

    def test_a_change_waits_for_the_keys_instead_of_being_lost(self):
        self.path.write_text("124,125", encoding="utf-8")
        self.assertTrue(self.file.changed())             # seen while a key is held: not loaded now
        self.assertTrue(self.file.changed())             # still a change at the next read
        self.assertEqual(self.file.load(), (124, 125))

    def test_a_change_made_while_a_key_is_held_is_applied_once_it_is_let_go(self):
        r = Rig()
        r.k.key_down(Q, 0)                                   # the volume key is held
        self.path.write_text("124,125", encoding="utf-8")
        self.assertFalse(K.reload_if_changed(r.k, self.file))
        self.assertFalse(K.reload_if_changed(r.k, self.file))
        r.k.key_up(Q, 100)
        lines = []
        self.assertTrue(K.reload_if_changed(r.k, self.file, lines.append))
        self.assertEqual((r.k.vol, r.k.skip), (124, 125))
        self.assertEqual(lines, ["keys reloaded: volume 0x7c, skip 0x7d"])
        self.assertFalse(K.reload_if_changed(r.k, self.file))

    def test_a_change_waits_for_an_open_reassign(self):
        r = Rig()
        r.k.assigning = True
        self.path.write_text("124,125", encoding="utf-8")
        self.assertFalse(K.reload_if_changed(r.k, self.file))
        r.k.assigning = False
        self.assertTrue(K.reload_if_changed(r.k, self.file))


class Defaults(unittest.TestCase):
    def test_left_ctrl_volume_right_ctrl_skip(self):
        self.assertEqual(K.DEFAULTS, (0xA2, 0xA3))

    def test_sides(self):
        self.assertEqual(K.sided(0x11, 0x1D, 0), 0xA2)
        self.assertEqual(K.sided(0x11, 0x1D, 2), 0xA3)
        self.assertEqual(K.sided(0x10, 0x36, 0), 0xA1)
        self.assertEqual(K.sided(0x41, 0x1E, 0), 0x41)

    def test_shortcut_is_not_a_tap(self):
        r = Rig()
        r.k.key_down(Q, 0); r.k.key_down(0x43, 50); r.k.key_up(0x43, 80); r.k.key_up(Q, 120)   # Ctrl+C
        r.k.key_down(P, 200); r.k.key_down(0x56, 220); r.k.key_up(0x56, 240); r.k.key_up(P, 260)   # right Ctrl+V
        self.assertEqual(r.sent, [])
        self.assertEqual(r.level, 50)

    def test_held_shortcut_does_not_lower(self):
        r = Rig()
        r.k.key_down(Q, 0); r.k.key_down(0x43, 10)
        for t in range(0, 900, 30):
            r.k.tick(t)
        r.k.key_up(0x43, 900); r.k.key_up(Q, 910)
        self.assertEqual(r.level, 50)
        self.assertEqual(r.sent, [])


class Mouse(unittest.TestCase):
    """Raw Input also hears the mouse while the volume key is down: Ctrl+click and Ctrl+wheel are shortcuts (#261)."""

    def test_a_press_is_a_button_going_down_or_the_wheel(self):
        for flags in (0x0001, 0x0004, 0x0010, 0x0040, 0x0100, 0x0400, 0x0800, 0x0401):
            self.assertTrue(K.mouse_pressed(flags), hex(flags))
        for flags in (0, 0x0002, 0x0008, 0x0020, 0x0080, 0x0200):   # a move, a button going up
            self.assertFalse(K.mouse_pressed(flags), hex(flags))

    def test_the_keys_listen_to_the_mouse_only_while_the_volume_key_is_down(self):
        r = Rig()
        self.assertFalse(r.k.wants_mouse())
        r.down(P)
        self.assertFalse(r.k.wants_mouse())
        r.up(P)
        r.down(Q)
        self.assertTrue(r.k.wants_mouse())
        r.up(Q)
        self.assertFalse(r.k.wants_mouse())

    def test_a_mouse_press_cancels_the_tap(self):
        r = Rig()
        r.down(Q)
        r.run(100)
        r.k.mouse(r.now)
        r.run(1000)
        r.up(Q)
        r.run(300)
        self.assertEqual((r.sent, r.level), ([], 50))

    def test_a_mouse_press_during_a_hold_stops_it(self):
        for answer in (NEW, OLD):
            r = Rig(volume=50, answer=answer)
            r.down(Q)
            r.run(700)
            level, count = r.level, len(r.bodies)
            self.assertTrue(r.voldowns())
            r.k.mouse(r.now)
            self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 1})
            r.run(600)
            r.up(Q)
            r.run(300)
            self.assertEqual((len(r.bodies), r.level), (count + 1, level), answer)
            if answer is OLD:
                self.assertLess(level, 50)                         # it did lower until the wheel

    def test_the_mouse_leaves_the_skip_key_as_it_was(self):
        r = Rig()
        r.down(P)
        r.k.mouse(r.now)
        r.run(60)
        r.up(P)
        self.assertEqual(r.sent, ["altx"])


class ReleaseNeverCame(unittest.TestCase):
    """#261: Windows delivers no release made over an administrator's window or on the secure desktop. The keys check
    the keys they think are down against the real keyboard on every tick."""

    def lose_release(self, r, vk):
        r.real.discard(vk)                                         # let go where the keys cannot see it

    def test_a_volume_key_with_no_release_is_forgotten_without_a_tap(self):
        r = Rig(answer=OLD)
        r.down(Q)
        r.run(90)
        self.lose_release(r, Q)
        r.run(60)                                                  # two ticks
        self.assertNotIn(Q, r.k.down)
        r.run(2000)
        self.assertEqual((r.sent, r.level, r.shown), ([], 50, []))
        self.assertIn("key 0xa2 forgotten: the keyboard has it up, but its release never came", r.lines)

    def test_a_hold_whose_release_never_came_stops(self):
        for answer in (NEW, OLD):
            r = Rig(volume=50, answer=answer)
            r.down(Q)
            r.run(700)
            self.lose_release(r, Q)
            r.run(60)
            self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 1}, answer)
            level, count = r.level, len(r.bodies)
            r.run(2000)
            self.assertEqual((len(r.bodies), r.level), (count, level), answer)

    def test_one_tick_without_the_key_is_not_yet_a_lost_release(self):
        """A release can reach the keyboard state a moment before its event reaches the keys."""
        r = Rig()
        r.down(Q)
        r.run(60)
        self.lose_release(r, Q)
        r.run(30)
        r.k.key_up(Q, r.now)                                       # the release event, one tick late
        self.assertEqual(r.sent, ["volup"])

    def test_a_skip_tap_while_the_volume_key_is_stuck_skips(self):
        r = Rig()
        r.down(Q)
        r.run(60)
        self.lose_release(r, Q)
        r.run(60)
        r.press(P)
        r.run(2000)
        self.assertEqual((r.sent, r.window, r.k.assigning), (["altx"], [], False))

    def test_a_countdown_stops_when_a_key_is_not_held(self):
        r = Rig()
        r.down(Q)
        r.down(P)
        r.run(300)
        self.lose_release(r, Q)
        r.run(2000)
        self.assertFalse(r.k.assigning)
        self.assertEqual(r.window, ["peek", "unpeek"])
        r.up(P)
        r.press(P)
        self.assertEqual((r.sent, r.saved), (["altx"], []))

    def test_a_stuck_foreign_key_lets_a_changed_keys_file_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "x_two-keys.txt")
            keys_file = K.KeysFile(path)
            r = Rig()
            r.down(0xA4)                                           # left Alt, as after Alt+Tab
            r.run(30)
            self.lose_release(r, 0xA4)
            path.write_text("124,125", encoding="utf-8")
            self.assertFalse(K.reload_if_changed(r.k, keys_file))
            r.run(60)
            self.assertTrue(K.reload_if_changed(r.k, keys_file))
            self.assertEqual((r.k.vol, r.k.skip), (124, 125))

    def test_presses_the_administrator_helper_handed_over_are_not_checked(self):
        """Their releases come from the helper too (docs/adr/0008)."""
        r = Rig(answer=NEW)
        r.real.add(Q)
        K.handed_over(r.k, Q, False, r.now)
        r.run(30)
        r.real.discard(Q)                                          # the keys cannot read it over that window
        r.run(770)
        self.assertEqual([b["n"] for b in r.voldowns()], [1, 2, 3, 4])
        K.handed_over(r.k, Q, True, r.now)
        self.assertEqual(r.sent[-1], "volcancel")

    def test_a_key_the_keyboard_never_showed_down_works_as_before(self):
        """One the real keyboard knows by another code than Raw Input: never forgotten, never broken."""
        r = Rig()
        r.k.key_down(Q, r.now)
        r.run(300)
        r.k.key_up(Q, r.now)
        self.assertEqual(r.sent, ["volup"])


class Post(unittest.TestCase):
    """post(): the worker's answer, a refused connection (no worker) and no answer (a timeout) are told apart."""

    def serve(self, status, body):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_answers(self):
        new = b'{"ok": true, "volume": "owner", "said": "at_level"}'
        self.assertEqual(K.post({"cmd": "volup"}, self.serve(200, new)),
                         {"ok": True, "volume": "owner", "said": "at_level"})
        self.assertEqual(K.post({"cmd": "volup"}, self.serve(200, b'{"ok":true}')), {"ok": True})
        self.assertEqual(K.post({"cmd": "volup"}, self.serve(409, b'{"error":"no player page open"}')),
                         {"error": "no player page open"})
        self.assertEqual(K.post({"cmd": "volup"}, self.serve(200, b"not json")), {})
        self.assertEqual(K.post({"cmd": "volup"}, self.serve(500, b"[1]")), {})

    def test_nothing_listens(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.assertIs(K.post({"cmd": "voldown"}, f"http://127.0.0.1:{port}"), K.REFUSED)

    def test_no_answer_in_time(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)                                            # takes the connection, never answers
            self.assertIsNone(K.post({"cmd": "voldown"}, f"http://127.0.0.1:{s.getsockname()[1]}", timeout=0.2))


if __name__ == "__main__":
    unittest.main()
