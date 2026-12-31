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
COMMAND_LINES = ("tap volume: ", "tap skip: ", "pause: ", "hold volume ", "press skip: ")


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
                        log=self.lines.append, clock=lambda: self.now,
                        peek=lambda: self.window.append("peek"), unpeek=lambda: self.window.append("unpeek"))
        self.now = 0

    @property
    def notes(self):
        """The log lines other than the one line per tap, pause and hold start or end (#340)."""
        return [line for line in self.lines if not line.startswith(COMMAND_LINES)]

    def send(self, body, reply=None):
        self.bodies.append(body)
        self.sent.append(body["cmd"])
        self.times.append(self.now)
        if reply is not None:
            answer = self.answer(body) if callable(self.answer) else self.answer
            self.waiting.append((body, reply)) if answer is LATER else reply(answer)

    def answer_now(self, answer, hold=None, cmd=None):
        """Answer the commands still waiting (only those of one hold, or one command, when given)."""
        for body, reply in [w for w in self.waiting if (hold is None or w[0].get("hold") == hold)
                            and (cmd is None or w[0]["cmd"] == cmd)]:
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

    def hand(self, vk, up=False):
        """What the administrator helper hands over (docs/adr/0008)."""
        K.handed_over(self.k, vk, up, self.now)

    def repeat(self, vk, ms, every=30, handed=True):
        """A held key's auto-repeat for `ms`: a key_down every `every` ms, between the ticks."""
        for _ in range(ms // every):
            self.run(every)
            self.hand(vk) if handed else self.k.key_down(vk, self.now)

    def voldowns(self):
        return [b for b in self.bodies if b["cmd"] == "voldown"]


class KeyLogic(unittest.TestCase):
    def test_skip_tap_and_hold_to_pause(self):
        r = Rig()
        r.press(P)
        self.assertEqual(r.sent, ["altx"])
        r.press(P, hold=700)                   # pause on the right key: hold the next-track key
        self.assertEqual(r.sent, ["altx", "pausetoggle"])

    def test_a_skip_tap_says_when_its_key_went_down(self):
        # #448: the page tells a quick second tap (restore the previous track) by the presses, not by when two late
        # answers arrive back to back (#445): each skip command carries its key-down as wall-clock ms.
        r = Rig()
        r.k.wall = lambda: 1_700_000_000_000 + r.now
        r.now = 1_000
        r.down(P)
        r.now = 1_120
        r.up(P)
        r.now = 1_920
        r.down(P)
        r.now = 1_990
        r.up(P)
        self.assertEqual(r.bodies, [{"cmd": "altx", "at": 1_700_000_001_000}, {"cmd": "altx", "at": 1_700_000_001_920}])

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
                 # no level known for this output yet: nothing raised, what plays now becomes the level (R8)
                 ({"ok": True, "volume": "owner", "said": "no_level"}, "Это твой уровень"),
                 # under the level, but neither the gain nor Windows could rise: nothing changed
                 ({"ok": True, "volume": "owner", "said": "no_room"}, "Громче некуда"),
                 ({"ok": True, "volume": "owner", "said": "forward"}, "Громче"),     # handed to an older page
                 ({"ok": True, "volume": "owner", "said": ["odd"]}, "Громче"),
                 (OLD, "Громче"),                                  # an older worker: no 'said'
                 ({"error": "no player page open"}, "Музыка не играет"),           # an older worker, no page (409)
                 ({}, "Громче"),                                   # an answer that is no JSON object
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

    def test_a_tap_the_volume_module_could_not_measure_shows_no_label(self):
        """windows_unknown: the music sounds, but the volume module cannot read the Windows volume (a failed read not
        read again yet, an earlier set it never saw land, no sound card yet), so it raised nothing. «Музыка не играет»
        would be false and «Громче» too, so no label shows, as for a busy module."""
        r = Rig(answer={"ok": True, "volume": "owner", "said": "windows_unknown"})
        r.press(Q)
        r.run(1000)
        self.assertEqual(r.bodies, [{"cmd": "volup"}])
        self.assertEqual(r.shown, [])
        self.assertEqual((r.level, r.sets), (50, []))

    def test_only_a_no_page_error_says_no_music(self):
        """An answer with an 'error' and no 'ok' says «Музыка не играет» when no page is open (409), from an older
        worker or from the volume module. Any other error of the volume module says nothing about the music: "busy"
        (503) is a tap it never carried out, "failed" (500) one that broke, "still at it" (504, after 30 s, so past the
        keys' own wait) one that may still raise. Those show no label, as no answer does."""
        no_music = [{"error": "no player page open"},
                    {"error": "no player page open", "volume": "owner"},
                    {"error": "anything else", "ok": False}]               # an older worker: its errors mean no page
        silent = [{"error": "volume owner busy", "volume": "owner"},
                  {"error": "volume owner failed", "volume": "owner"},
                  {"error": "volume owner still at it", "volume": "owner", "begun": True}]
        for answer in no_music + silent:
            r = Rig(answer=answer)
            r.press(Q)
            r.run(1000)
            self.assertEqual(r.shown, ["Музыка не играет", None] if answer in no_music else [], answer)
            self.assertEqual((r.level, r.sets), (50, []), answer)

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

    def test_hold_volume_lowers_windows_itself_when_the_volume_module_cannot_reach_windows(self):
        """A volume module without the Windows volume (it failed to open it) answers a new hold without "volume":
        "owner" and says so; the keys then lower Windows for that hold themselves, so one writer still lowers."""
        r = Rig(volume=50, answer={"ok": True, "said": "no_system_volume"})
        r.down(Q)
        r.run(505, step=5)
        self.assertEqual((r.bodies, r.sets), ([{"cmd": "voldown", "hold": 1, "n": 1}], [48]))
        r.run(75, step=5)
        r.up(Q)
        self.assertEqual((r.sent, r.sets), (["voldown", "volcancel"], [48, 46]))
        self.assertIn("hold: the worker's volume module cannot reach Windows; the keys lower Windows themselves",
                      r.lines)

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

    def test_late_answers_one_tick_apart_keep_the_pace_of_75_ms(self):
        """Only the first answer switches a hold to lowering here; later ones must not restart its steps."""
        r = Rig(volume=50, answer=LATER)
        r.down(Q)
        r.run(800)
        self.assertEqual(len(r.waiting), 4)
        for _ in range(4):                                         # a slow older worker: one answer per tick
            body, reply = r.waiting.pop(0)
            reply(OLD)
            r.run(30)
        self.assertEqual(r.sets, [48, 46])                         # 120 ms: steps at 0 and 90 ms, not every tick

    def test_a_label_shown_after_a_tap_label_stays_until_its_own_end(self):
        """«Тише» shown 0.5 s after a tap's «Громче» is not taken away when the tap's 0.6 s are up."""
        r = Rig(answer=NEW)
        r.press(Q)
        r.run(30)
        self.assertEqual(r.shown, ["Громче"])
        r.down(Q)                                                  # pressed again at once, and held
        r.run(900)
        self.assertEqual(r.shown, ["Громче", "Тише"])
        r.up(Q)
        self.assertEqual(r.shown, ["Громче", "Тише", None])

    def test_a_tap_answer_leaves_the_pause_and_reassign_labels_as_they_are(self):
        r = Rig(answer=lambda body: LATER if body["cmd"] == "volup" else NEW)
        r.press(Q)
        r.down(P)
        r.run(700)                                                 # the skip key held: pause
        r.answer_now(NEW)                                          # the tap's answer comes during the pause label
        r.run(60)
        self.assertEqual(r.shown, ["Пауза / продолжить"])
        r.up(P)
        r = Rig(answer=lambda body: LATER if body["cmd"] == "volup" else NEW)
        r.press(Q)
        r.down(Q), r.down(P), r.run(1600)
        self.assertTrue(r.k.assigning)
        r.answer_now(NEW)                                          # ... during the reassign prompt
        r.run(60)
        self.assertEqual(r.shown[-1], "Нажми новую клавишу громкости (Esc — отмена)")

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
                if handed:
                    K.handed_over(r.k, vk, False, 0)
                else:                                   # heard: no administrator window is in front, so the
                    r.real.update(r.k.handed)           # keyboard shows a key held there as held, and this one
                    r.down(vk)
            r.run(4000)
            self.assertFalse(r.k.assigning)
            self.assertEqual(r.window, ["peek"])
            for vk in released:
                r.real.discard(vk)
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
        r.down(Q), r.down(P), r.run(1600)
        self.assertTrue(r.k.assigning)
        K.handed_over(r.k, 0, False, r.now), K.handed_over(r.k, P, False, r.now)
        self.assertEqual((r.k.assigned, r.saved), ([], []))

    def test_other_keys_do_nothing(self):
        r = Rig()
        r.press(A)
        self.assertEqual((r.sent, r.level), ([], 50))

    def test_both_keys_show_the_window_and_count_down_then_assign_two_keys(self):
        r = Rig()
        r.down(Q)
        r.down(P)
        self.assertEqual(r.window, ["peek"])                     # shown at once, to look
        r.run(900)
        self.assertTrue(any(t and t.startswith("Переназначение через") for t in r.shown))
        self.assertFalse(r.k.assigning)
        r.run(700)                                               # 1.5 s reached while still held
        self.assertTrue(r.k.assigning)
        r.up(Q)
        r.up(P)
        for vk in (0x31, 0x32):
            r.press(vk)
        self.assertEqual(r.saved, [(0x31, 0x32)])
        self.assertEqual(r.window, ["peek", "unpeek"])           # the window goes back, the new keys work
        r.press(0x32)
        self.assertEqual(r.sent, ["altx"])

    def test_letting_go_early_and_esc_change_nothing(self):
        r = Rig()
        r.down(Q); r.down(P); r.run(300)
        self.assertEqual((r.k.holding, r.window), (True, ["peek"]))
        r.up(Q); r.up(P)
        self.assertEqual((r.sent, r.level, r.window), ([], 50, ["peek", "unpeek"]))
        r.down(Q); r.down(P); r.run(1600)
        self.assertTrue(r.k.assigning)
        r.up(Q); r.up(P)
        r.press(ESC)
        self.assertEqual(r.saved, [])
        r.press(P)
        self.assertEqual(r.sent, ["altx"])

    def test_letting_go_of_either_key_early_changes_nothing_also_after_a_pause(self):
        """#261, decided in the sixth review: the countdown ends at the first release of either player key, heard or
        handed over by the administrator helper, also after right Ctrl held past 0.6 s has paused. A reassign follows
        only 1.5 s of both keys held without a break: with one key let go, the other held on starts none, the next
        keys typed stay keys, the key the pair took neither raises nor skips at its release, and the next taps raise
        and skip again."""
        for paused, handed, (first, last) in itertools.product((True, False), (False, True), ((Q, P), (P, Q))):
            for both in (True, False):
                case = f"paused {paused}, handed {handed}, {first:#04x} up first, both let go {both}"
                r = Rig(answer=NEW)
                press = r.hand if handed else r.down
                let_go = (lambda vk: (r.real.discard(vk), r.hand(vk, up=True))) if handed else r.up
                press(P)
                r.run(720 if paused else 90)
                press(Q)
                r.run(200)
                self.assertEqual((r.k.holding, r.window), (True, ["peek"]), case)
                self.assertTrue((r.shown[-1] or "").startswith("Новые клавиши" if handed else "Переназначение через"),
                                case)
                let_go(first)
                self.assertEqual((r.k.holding, r.window, r.shown[-1]), (False, ["peek", "unpeek"], None), case)
                if both:
                    r.run(60)
                    let_go(last)
                    r.run(2000)
                else:                                          # the other key held on, past the 1.5 s
                    r.repeat(last, 2000) if handed and last == Q else r.run(2000)   # only the key pressed last repeats
                    self.assertEqual((r.k.holding, r.k.assigning, r.k.down), (False, False, {last}), case)
                    if handed:
                        r.real.add(last)                       # the administrator window went; the key is still held
                before = ["pausetoggle"] if paused else []
                self.assertEqual((r.sent, r.window, r.k.assigning, r.shown[-1]),
                                 (before, ["peek", "unpeek"], False, None), case)
                r.press(A)
                r.press(0x42)
                self.assertEqual((r.saved, r.k.vol, r.k.skip), ([], Q, P), case)
                if not both:
                    let_go(last)
                    r.run(60)
                self.assertEqual((r.sent, r.k.down), (before, set()), case)
                r.press(P)
                r.press(Q)
                r.run(60)
                self.assertEqual((r.sent, r.shown[-1]), (before + ["altx", "volup"], "Громче"), case)
                self.assertFalse(any("forgotten" in line for line in r.lines), case)

    def test_right_ctrl_held_for_a_multi_select_with_left_ctrl_bumped_starts_no_reassign(self):
        """Sixth review, probe 1: right Ctrl held as a modifier for Ctrl+click, left Ctrl bumped for 120 ms, then right
        Ctrl held on with clicks past 1.5 s. Before, the countdown went on and the next two keys typed became the
        player keys."""
        r = Rig(answer=NEW)
        r.down(P)
        r.run(90)
        r.down(Q)
        r.run(120)
        r.up(Q)
        for button_down in (True, False, True, False):
            (r.real.add if button_down else r.real.discard)(0x01)
            r.run(300)
        r.run(600)
        self.assertEqual((r.k.holding, r.k.assigning, r.window, r.shown[-1]), (False, False, ["peek", "unpeek"], None))
        r.up(P)
        r.press(A)
        r.press(0x42)
        self.assertEqual((r.saved, r.k.vol, r.k.skip, r.sent), ([], Q, P, []))
        r.press(P)
        self.assertEqual(r.sent, ["altx"])

    def test_a_reassign_after_a_pause_ends_the_pause(self):
        """Sixth review: right Ctrl held to pause, left Ctrl as well through the countdown, both let go while the
        prompt shows, then Esc or two new keys. Right Ctrl's release during the prompt does not end the pause, so the
        reassign does: a volume tap shows its answer, and the first skip tap skips."""
        for ending in ("esc", "new keys"):
            r = Rig(answer=NEW)
            r.down(P)
            r.run(720)
            r.down(Q)
            r.run(1600)
            self.assertEqual((r.k.assigning, r.sent), (True, ["pausetoggle"]), ending)
            r.up(Q)
            r.up(P)
            if ending == "esc":
                r.press(ESC)
                vol, skip = Q, P
            else:
                r.press(0x31)
                r.press(0x32)
                vol, skip = 0x31, 0x32
            self.assertEqual((r.k.assigning, r.k.paused_by_hold, r.window), (False, False, ["peek", "unpeek"]), ending)
            r.press(vol)
            r.run(100)
            self.assertEqual((r.sent[-1], r.shown[-1]), ("volup", "Громче"), ending)
            r.run(600)
            r.press(skip)
            self.assertEqual(r.sent, ["pausetoggle", "volup", "altx"], ending)

    def test_keys_let_go_unheard_in_the_countdowns_last_tick_start_no_reassign(self):
        """Sixth review, probe 2: let go where the keys hear nothing (an administrator window with the helper off)
        between the ticks at 1.47 s and 1.5 s. The tick at 1.5 s shows the key up once: it waits a tick, and the next
        tick forgets it, which ends the countdown. A key the keyboard shows down again on that tick only delays the
        reassign by one tick."""
        for gone in ({Q, P}, {Q}, {P}):
            for lead in (30, 60, 90):
                case = f"{sorted(gone)} let go {lead} ms before the end"
                r = Rig(answer=NEW)
                r.down(P)
                r.down(Q)
                r.run(1500 - lead)
                r.real.difference_update(gone)
                r.run(300)
                self.assertEqual((r.k.assigning, r.k.holding, r.window), (False, False, ["peek", "unpeek"]), case)
                r.press(A)
                r.press(0x42)
                self.assertEqual((r.saved, r.k.vol, r.k.skip), ([], Q, P), case)
        r = Rig(answer=NEW)
        r.down(P)
        r.down(Q)
        r.run(1470)
        r.real.discard(Q)
        r.run(30)                                                  # the tick at 1.5 s
        self.assertEqual((r.k.assigning, r.k.holding), (False, True))
        r.real.add(Q)
        r.run(30)
        self.assertTrue(r.k.assigning)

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


class TapLog(unittest.TestCase):
    """#340: a key that "does nothing" can be told apart in cache/keys.log. Every tap of the volume key and of the skip
    key, and every pause, leaves one line with the worker's answer and how long it took; a hold leaves one line when it
    starts and one when it ends, not one per voldown."""

    def commands(self, r):
        return [line for line in r.lines if line.startswith(COMMAND_LINES)]

    def test_a_volume_tap_leaves_one_line_with_what_the_worker_said_and_how_long_it_took(self):
        r = Rig(answer=lambda body: LATER)
        r.press(Q)
        r.run(150)
        r.answer_now(NEW)
        r.run(30)
        self.assertEqual(self.commands(r), ["tap volume: said raised, 150 ms"])
        self.assertEqual(r.shown[-1], K.LOUDER)        # the label still shows the answer

    def test_every_kind_of_answer_to_a_volume_tap_reads_plainly(self):
        cases = [
            (NEW, "said raised"),
            ({"ok": True, "volume": "owner", "said": "no_room"}, "said no_room"),
            (OLD, "ok, no volume module"),
            ({"error": K.NO_PAGE, "volume": "owner"}, "error no player page open"),
            ({"error": "volume owner failed", "volume": "owner"}, "error volume owner failed"),
            ({"error": K.NO_PAGE}, "error no player page open, no volume module"),
            (K.REFUSED, "no worker"),
            (None, "no answer"),
            ({}, "an empty or unreadable answer"),
        ]
        for answer, said in cases:
            with self.subTest(said):
                r = Rig(answer=answer)
                r.press(Q)
                r.run(30)
                self.assertEqual(self.commands(r), [f"tap volume: {said}, 0 ms"])

    def test_a_skip_tap_and_a_pause_leave_one_line_each(self):
        r = Rig(answer=lambda body: LATER)
        r.press(P)
        r.run(60)
        r.answer_now({"ok": True})
        r.run(30)
        r.press(P, hold=700)                           # hold the skip key: pause at 720 ms, let go at 810
        r.answer_now({"error": K.NO_PAGE})
        r.run(30)
        self.assertEqual(r.sent, ["altx", "pausetoggle"])
        self.assertEqual(self.commands(r), ["tap skip: ok, 60 ms", "pause: error no player page open, 90 ms"])

    def test_a_hold_leaves_a_line_when_it_starts_and_one_when_its_volcancel_is_answered(self):
        owner = {"ok": True, "volume": "owner", "said": "lowering"}
        r = Rig(answer=lambda body: {"ok": True, "volume": "owner", "steps": 14} if body["cmd"] == "volcancel" else owner)
        r.down(Q)
        r.run(3000)                                     # the hold starts at 510 ms, a voldown every 90 ms
        r.up(Q)
        r.run(300)
        self.assertEqual(r.sent.count("voldown"), 28)
        self.assertEqual(r.sent[-1], "volcancel")
        self.assertEqual(self.commands(r), ["hold volume 1 started",
                                            "hold volume 1 ended after 2490 ms: 28 voldown sent, 28 answered, "
                                            "28 taken by the volume module (14 steps down), slowest answer 0 ms"])

    def test_a_hold_counts_the_answers_to_its_voldowns_until_its_volcancel_is_answered(self):
        r = Rig(answer=lambda body: LATER)
        r.down(Q)
        r.run(600)                                      # the hold starts at 510 ms: voldown 1, then 2 at 600
        r.answer_now({"ok": True, "volume": "owner", "said": "lowering"})
        r.run(90)                                       # voldown 3 at 690, still on its way at the release
        r.run(30)
        r.up(Q)                                         # at 720 ms: the key was held 210 ms after the hold began
        r.answer_now({"ok": True, "volume": "owner", "said": "ended"}, cmd="voldown")
        r.run(30)
        self.assertEqual(self.commands(r), ["hold volume 1 started"], "the line waits for the volcancel's answer")
        r.answer_now({"ok": True, "volume": "owner", "steps": 2}, cmd="volcancel")
        r.run(30)
        self.assertEqual(self.commands(r), ["hold volume 1 started",
                                            "hold volume 1 ended after 210 ms: 3 voldown sent, 3 answered, "
                                            "2 taken by the volume module (2 steps down), slowest answer 90 ms"])

    def test_an_answer_read_after_the_release_still_counts(self):
        # The answer came before the release but is read on the next tick, after it.
        r = Rig(answer=lambda body: LATER if body["cmd"] == "voldown" else {"ok": True, "volume": "owner", "steps": 1})
        r.down(Q)
        r.run(510)                                      # voldown 1 at 510
        r.answer_now({"ok": True, "volume": "owner", "said": "lowering"})
        r.up(Q)
        r.run(60)
        self.assertEqual(self.commands(r)[-1], "hold volume 1 ended after 0 ms: 1 voldown sent, 1 answered, "
                                               "1 taken by the volume module (1 steps down), slowest answer 0 ms")

    def test_no_answer_and_no_worker_are_counted_apart_from_the_answers(self):
        r = Rig(answer=lambda body: LATER)
        r.down(Q)
        r.run(600)                                      # voldowns 1 and 2
        r.answer_now(None)                              # both timed out
        r.run(30)
        r.up(Q)
        r.answer_now(None, cmd="volcancel")
        r.run(30)
        self.assertEqual(self.commands(r)[-1], "hold volume 1 ended after 120 ms: 2 voldown sent, 0 answered, "
                                               "2 no answer, 0 taken by the volume module, slowest answer 90 ms; "
                                               "volcancel: no answer")
        r = Rig(volume=50, answer=K.REFUSED)
        r.down(Q)
        r.run(600)                                      # voldown 1 refused: the keys lower Windows once by 600
        r.up(Q)
        r.run(30)
        self.assertEqual(self.commands(r)[-1], "hold volume 1 ended after 90 ms: 1 voldown sent, 0 answered, "
                                               "1 no worker, 0 taken by the volume module, slowest answer 0 ms; "
                                               "volcancel: no worker; the keys lowered Windows 1 steps themselves")

    def test_a_volcancel_never_answered_still_leaves_the_line_after_the_wait(self):
        r = Rig(answer=lambda body: {"ok": True, "volume": "owner", "said": "lowering"} if body["cmd"] == "voldown"
                else LATER)
        r.down(Q)
        r.run(510)
        r.up(Q)
        r.run(K.END_WAIT_MS - 30)
        self.assertEqual(self.commands(r), ["hold volume 1 started"])
        r.run(60)
        self.assertEqual(self.commands(r), ["hold volume 1 started",
                                            "hold volume 1 ended after 0 ms: 1 voldown sent, 1 answered, "
                                            "1 taken by the volume module, slowest answer 0 ms; volcancel not answered"])
        r.answer_now({"ok": True, "volume": "owner", "steps": 1})          # too late: no second line
        r.run(30)
        self.assertEqual(len([line for line in self.commands(r) if "ended" in line]), 1)

    def test_voldowns_dropped_as_stale_are_counted_apart(self):
        r = Rig(answer=lambda body: LATER)
        r.down(Q)
        r.run(600)                                      # voldowns 1 and 2
        r.answer_now(K.DROPPED, cmd="voldown")          # what Sender replies for a voldown it dropped
        r.up(Q)
        r.answer_now({"ok": True, "volume": "owner", "steps": 0}, cmd="volcancel")
        r.run(30)
        self.assertEqual(self.commands(r)[-1], "hold volume 1 ended after 90 ms: 2 voldown sent, 2 of them dropped "
                                               "as stale, 0 answered, 0 taken by the volume module (0 steps down), slowest answer 0 ms")

    def test_the_wait_for_a_volcancel_runs_from_the_last_answer_read(self):
        # A slow worker works through earlier holds' volcancels first: while their answers keep coming, this hold's
        # line waits for its own answer instead of saying it never came.
        r = Rig(answer=lambda body: LATER)
        r.down(Q)
        r.run(510)
        r.up(Q)                                         # hold 1 ends at 510; its voldown and volcancel wait
        r.run(K.END_WAIT_MS - 1000)
        r.answer_now({"ok": True, "volume": "owner", "said": "lowering"}, cmd="voldown")
        r.run(K.END_WAIT_MS - 1000)                     # past the end + END_WAIT_MS, but not past the last answer's
        self.assertEqual(self.commands(r), ["hold volume 1 started"])
        r.answer_now({"ok": True, "volume": "owner", "steps": 1}, cmd="volcancel")
        r.run(30)
        self.assertEqual(self.commands(r)[-1], "hold volume 1 ended after 0 ms: 1 voldown sent, 1 answered, "
                                               "1 taken by the volume module (1 steps down), slowest answer 7980 ms")

    def test_a_late_answer_of_an_earlier_hold_counts_for_that_hold(self):
        r = Rig(answer=lambda body: LATER)
        r.down(Q)
        r.run(510)                                      # hold 1: voldown 1
        r.up(Q)
        r.run(30)
        r.down(Q)
        r.run(510)                                      # hold 2: its voldown 1
        r.answer_now({"ok": True, "volume": "owner", "said": "lowering"}, hold=1, cmd="voldown")
        r.answer_now({"ok": True, "volume": "owner", "steps": 1}, hold=1, cmd="volcancel")
        r.run(30)
        r.up(Q)
        r.answer_now({"ok": True, "volume": "owner", "said": "ended"}, hold=2)
        r.run(30)
        ends = [line for line in self.commands(r) if "ended" in line]
        self.assertEqual(ends, ["hold volume 1 ended after 0 ms: 1 voldown sent, 1 answered, "
                                "1 taken by the volume module (1 steps down), slowest answer 540 ms",
                                "hold volume 2 ended after 30 ms: 1 voldown sent, 1 answered, "
                                "0 taken by the volume module, slowest answer 30 ms"])

    def test_a_hold_the_keys_lower_themselves_says_how_many_steps_they_took(self):
        r = Rig(volume=50, answer=OLD)
        r.down(Q)
        r.run(505, step=5)
        r.run(225, step=5)
        r.up(Q)
        r.run(30)
        self.assertEqual(r.sets, [48, 46, 44, 42])
        self.assertEqual(self.commands(r)[-1], "hold volume 1 ended after 230 ms: 1 voldown sent, 1 answered, "
                                               "0 taken by the volume module, slowest answer 0 ms; "
                                               "the keys lowered Windows 4 steps themselves")

    def test_a_tap_cancelled_by_another_key_leaves_no_line(self):
        r = Rig(answer=NEW)
        r.down(Q)
        r.k.key_down(0x43, r.now)                       # Ctrl+C
        r.k.key_up(0x43, r.now)
        r.up(Q)
        r.run(60)
        self.assertEqual((r.sent, self.commands(r)), ([], []))

    def test_a_skip_press_that_ends_without_a_tap_says_why(self):
        # #440: the listener pressed the skip key and nothing happened. Every press the keys heard and carried out
        # leaves a "tap skip" line; one that ends without a tap leaves one with why, so a press with no line at all
        # never reached the keys.
        for name, steps, why in (
                ("another key", lambda r: (r.k.key_down(A, r.now), r.k.key_up(A, r.now)),
                 "another key (0x41) went down while it was held"),
                ("the volume key", lambda r: (r.down(Q), r.up(Q)), "both player keys were down"),
                ("a mouse button", lambda r: r.k.mouse(r.now), None)):
            with self.subTest(name):
                r = Rig(answer=NEW)
                r.down(P)
                steps(r)
                r.up(P)
                r.run(60)
                self.assertEqual(r.sent, [] if why else ["altx"])
                lines = [line for line in r.lines if line.startswith("press skip: ")]
                self.assertEqual(lines, [f"press skip: no tap, {why}"] if why else [],
                                 "a mouse button cancels only the volume key's tap")
        r = Rig(answer=NEW)
        r.down(Q)
        r.down(P)
        r.up(Q)
        r.up(P)
        self.assertIn("press skip: no tap, both player keys were down", r.lines, "the skip key went down second")
        r = Rig(answer=NEW)
        r.down(P)
        r.up(P)
        r.run(60)
        self.assertEqual([line for line in r.lines if line.startswith("press ")], [], "a tap leaves only its own line")
        self.assertEqual(r.sent, ["altx"])
        r.down(Q)
        r.k.key_down(A, r.now)
        r.k.key_up(A, r.now)
        r.up(Q)
        self.assertEqual([line for line in r.lines if line.startswith("press ")], [],
                         "the volume key's Ctrl+C leaves no line")
        r = Rig(answer=NEW)
        r.down(Q)
        r.down(P)
        r.run(K.ASSIGN_AFTER_MS + 100)                  # the reassign prompt opens
        r.up(P)
        r.up(Q)
        self.assertEqual([line for line in r.lines if line.startswith("press ")], [],
                         "a release while the reassign prompt shows leaves no line")


class KeysLogFile(unittest.TestCase):
    """keys.log stays small: at its cap it moves to keys.log.1, one older file kept, as cache/volume.log does."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "cache" / "keys.log"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_the_log_moves_aside_at_its_cap_and_keeps_one_older_file(self):
        for i in range(12):
            K.log(f"line {i:02d}", path=self.path, max_bytes=120)
        older = self.path.with_name("keys.log.1")
        self.assertTrue(older.is_file())
        self.assertLessEqual(self.path.stat().st_size, 120)
        self.assertLessEqual(older.stat().st_size, 120)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["keys.log", "keys.log.1"])
        self.assertTrue(self.path.read_text(encoding="utf-8").rstrip().endswith("line 11"))

    def test_a_log_held_open_by_a_reader_still_takes_lines_and_starts_over_past_twice_the_cap(self):
        from unittest.mock import patch
        with patch.object(K.os, "replace", side_effect=PermissionError("held by a reader")):
            for i in range(30):
                K.log(f"line {i:02d}", path=self.path, max_bytes=120)
                self.assertLessEqual(self.path.stat().st_size, 2 * 120)
        self.assertFalse(self.path.with_name("keys.log.1").exists())
        self.assertTrue(self.path.read_text(encoding="utf-8").rstrip().endswith("line 29"))

    def test_a_held_log_grows_past_its_cap_and_starts_over_only_past_twice_the_cap(self):
        from unittest.mock import patch
        with patch.object(K.os, "replace", side_effect=PermissionError("held by a reader")):
            K.log("first", path=self.path, max_bytes=100)
            sizes = []
            for _ in range(20):                         # each line is 31 bytes: 20 of time, 10 x, a newline
                K.log("x" * 10, path=self.path, max_bytes=100)
                sizes.append(self.path.stat().st_size)
                if "first" not in self.path.read_text(encoding="utf-8"):
                    break
            self.assertLessEqual(max(sizes), 200)
            self.assertGreater(max(sizes), 100, "past the cap, under twice it, the held file keeps its lines")
            self.assertNotIn("first", self.path.read_text(encoding="utf-8"), "past twice the cap it starts over")

    def test_the_keys_write_their_log_where_the_live_tests_read_it(self):
        self.assertEqual(K.KEYS_LOG, K.ROOT / "cache" / "keys.log")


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
        r.real.add(Q)                                        # the keyboard shows the volume key held all along
        r.k.key_down(Q, 0); r.k.key_down(0x43, 10)
        for t in range(0, 900, 30):
            r.k.tick(t)
        self.assertIn(Q, r.k.down)
        r.real.discard(Q)
        r.k.key_up(0x43, 900); r.k.key_up(Q, 910)
        self.assertEqual(r.level, 50)
        self.assertEqual(r.sent, [])


class Mouse(unittest.TestCase):
    """Raw Input also hears the mouse while the volume key is down: Ctrl+click and Ctrl+wheel are shortcuts (#261)."""

    def test_mouse_use_is_a_button_going_down_or_up_or_the_wheel(self):
        """A button going up counts too: the drop that ends a drag with Ctrl."""
        for bit in range(12):                  # left, right, middle, 4, 5 down and up; the wheel; the tilt
            self.assertTrue(K.mouse_used(1 << bit), hex(1 << bit))
        self.assertTrue(K.mouse_used(0x0401))
        self.assertFalse(K.mouse_used(0))      # a move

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
        r.down(Q), r.down(P), r.run(1600)
        self.assertTrue(r.k.assigning)
        self.assertFalse(r.k.wants_mouse())                        # a reassign takes keys only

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

    def test_a_mouse_button_held_as_the_volume_key_goes_down_makes_it_a_shortcut(self):
        """A drag, then Ctrl to copy: no tap and no hold, whichever button and whichever worker."""
        for button, answer in itertools.product((0x01, 0x02, 0x04, 0x05, 0x06), (OLD, NEW)):
            r = Rig(volume=50, answer=answer)
            r.real.add(button)                                     # the button is down before the volume key
            r.press(Q)
            r.down(Q)
            r.run(1500)
            r.up(Q)
            r.run(300)
            self.assertEqual((r.sent, r.level, r.shown), ([], 50, []), (hex(button), answer))
            r.down(Q)                                              # a tap between two ticks: no tick sees the button
            r.up(Q)
            r.run(300)
            self.assertEqual(r.sent, [], (hex(button), answer))

    def test_a_mouse_button_going_up_during_the_press_cancels_it(self):
        """The drop of a drag that began before the volume key, or a click made with it: no tap, no hold."""
        for at in (100, 700):                                      # before the hold would start, and after
            r = Rig(volume=50, answer=NEW)
            r.real.add(0x01)
            r.down(Q)
            r.run(at)
            r.real.discard(0x01)                                   # the drop
            r.k.mouse(r.now)
            r.run(1000)
            r.up(Q)
            r.run(300)
            self.assertEqual((r.sent, r.level), ([], 50), at)
        r = Rig(volume=50, answer=NEW)                             # a click that began with the volume key down
        r.down(Q)
        r.run(100)
        r.k.mouse(r.now)                                           # down
        r.k.mouse(r.now + 50)                                      # up
        r.up(Q)
        r.run(300)
        self.assertEqual(r.sent, [])

    def test_a_key_held_as_the_volume_key_goes_down_makes_it_a_shortcut(self):
        """Shift+Ctrl or Alt+Ctrl shortcuts begin before the volume key: no tap and no hold."""
        for key in (0xA0, 0xA4, A):                                # left Shift, left Alt, a letter
            r = Rig(volume=50, answer=OLD)
            r.down(key)
            r.press(Q)
            r.down(Q)
            r.run(1500)
            r.up(Q)
            r.up(key)
            r.run(300)
            self.assertEqual((r.sent, r.level), ([], 50), hex(key))
            r.press(Q)                                             # alone again: a tap
            self.assertEqual(r.sent, ["volup"], hex(key))

    def test_a_key_that_is_not_really_held_does_not_block_the_volume_key(self):
        """A key whose release never came, and that the real keyboard does not show down, is no shortcut."""
        r = Rig(answer=OLD)
        r.k.key_down(A, r.now)                                     # Raw Input heard it; the keyboard never shows it
        r.press(Q)
        self.assertEqual(r.sent, ["volup"])
        sent = []                                                  # without the real keyboard, the key events decide
        k = K.Keys(K.DEFAULTS, send=lambda body, reply=None: sent.append(body["cmd"]), volume=lambda: 50,
                   set_volume=lambda level: level, show=lambda t, f: None, hide=lambda: None, save=lambda keys: None)
        k.key_down(A, 0), k.key_down(Q, 10), k.tick(40), k.key_up(Q, 60), k.key_up(A, 70)
        k.key_down(Q, 100), k.tick(130), k.key_up(Q, 150)
        self.assertEqual(sent, ["volup"])

    def test_a_mouse_button_seen_down_on_a_tick_cancels_the_tap_and_stops_a_hold(self):
        """Raw Input may not report a click (its mouse registration failed, or an administrator window is in front):
        while the volume key's tap or hold is live, the keys also look at the five buttons on every tick."""
        for button in (0x01, 0x02, 0x04, 0x05, 0x06):
            r = Rig(answer=NEW)
            r.down(Q)
            r.run(90)
            r.real.add(button)                                     # a click of one tick that Raw Input missed
            r.run(30)
            r.real.discard(button)
            r.run(30)
            r.up(Q)
            r.run(300)
            self.assertEqual(r.sent, [], hex(button))
            r = Rig(volume=50, answer=OLD)
            r.down(Q)
            r.run(700)
            level, count = r.level, len(r.bodies)
            r.real.add(button)
            r.run(30)
            self.assertEqual((r.bodies[-1], len(r.bodies)), ({"cmd": "volcancel", "hold": 1}, count + 1), hex(button))
            r.real.discard(button)
            r.run(600)
            r.up(Q)
            r.run(300)
            self.assertEqual((len(r.bodies), r.level), (count + 1, level), hex(button))
        r = Rig(answer=NEW)                                        # Ctrl+click over an administrator window, where
        r.hand(Q)                                                  # the keys can read the mouse buttons
        r.run(60)
        r.real.add(0x01)
        r.run(30)
        r.real.discard(0x01)
        r.hand(Q, up=True)
        r.run(300)
        self.assertEqual(r.sent, [])

    def test_the_mouse_leaves_the_skip_key_as_it_was(self):
        r = Rig()
        r.down(P)
        r.k.mouse(r.now)
        r.real.add(0x01)                                           # also a button seen on a tick
        r.run(60)
        r.real.discard(0x01)
        r.up(P)
        self.assertEqual(r.sent, ["altx"])

    def test_a_key_held_before_the_skip_key_leaves_it_as_it_was(self):
        """The skip key keeps its rules: Shift held, then a right Ctrl tap still skips."""
        r = Rig()
        r.down(0xA0)
        r.press(P)
        r.up(0xA0)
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

    def test_a_key_seen_down_again_starts_its_count_afresh(self):
        """Up, down, up on three ticks is no lost release: only MISSED_TICKS in a row are."""
        r = Rig()
        r.down(Q)
        r.run(60)
        for really_down in (False, True, False):
            (r.real.add if really_down else r.real.discard)(Q)
            r.run(30)
        self.assertIn(Q, r.k.down)
        r.k.key_up(Q, r.now)
        self.assertEqual(r.sent, ["volup"])

    def test_each_press_starts_its_count_afresh(self):
        """A release that reached the keyboard a tick before its event leaves no count for the next press."""
        r = Rig()
        r.down(Q)
        r.run(30)
        r.real.discard(Q)
        r.run(30)                                                  # one tick up, then the release event
        r.k.key_up(Q, r.now)
        r.k.key_down(Q, r.now)                                     # a quick tap: up again before the next tick
        r.run(30)
        r.k.key_up(Q, r.now)
        self.assertEqual(r.sent, ["volup", "volup"])

    def test_an_administrator_window_coming_to_the_front_during_a_hold(self):
        """The volume key held in an ordinary window, then an administrator window comes to the front: its repeats
        and its release come from the helper (docs/adr/0008). The key is not forgotten, and a repeat is no fresh press:
        no raise at the end of a lowering, and no second hold."""
        for still_held in (300, 1500):
            r = Rig(answer=NEW)
            r.down(Q)
            r.run(720)
            r.real.discard(Q)                                      # the keys may not read the keyboard over that window
            for _ in range(still_held // 30):
                r.run(30)
                K.handed_over(r.k, Q, False, r.now)                # the helper hands over the auto-repeat
            K.handed_over(r.k, Q, True, r.now)
            r.run(300)
            self.assertNotIn("volup", r.sent, still_held)
            self.assertEqual({b["hold"] for b in r.bodies}, {1}, still_held)
            self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 1}, still_held)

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

    def test_a_countdown_stops_when_the_skip_key_is_not_held(self):
        r = Rig()
        r.down(Q)
        r.down(P)
        r.run(300)
        self.lose_release(r, P)
        r.run(2000)
        self.assertEqual((r.k.assigning, r.window), (False, ["peek", "unpeek"]))
        r.up(Q)
        r.press(Q)
        self.assertEqual((r.sent, r.saved), (["volup"], []))

    def test_a_forgotten_foreign_key_leaves_a_countdown_running(self):
        """Both player keys are still held: the reassign goes on."""
        r = Rig()
        r.down(Q)
        r.down(P)
        r.run(100)
        r.down(A)
        r.run(60)
        self.lose_release(r, A)
        r.run(90)
        self.assertNotIn(A, r.k.down)
        self.assertEqual((r.k.holding, r.window), (True, ["peek"]))
        r.run(1500)
        self.assertTrue(r.k.assigning)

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

    def test_a_handed_press_the_keyboard_never_showed_down_is_not_checked(self):
        """Over an administrator window the keys may not read the keyboard (docs/adr/0008): a press the helper hands
        over, which the keyboard has not shown down since, is not forgotten; its repeats and release come from the
        helper."""
        r = Rig(answer=NEW)
        r.hand(Q)
        r.run(480)
        r.repeat(Q, 1500)                                          # the keyboard's auto-repeat, every 30 ms
        self.assertEqual([b["n"] for b in r.voldowns()], list(range(1, 18)))       # every third tick for 1.5 s
        r.hand(Q, up=True)
        self.assertEqual(r.sent[-1], "volcancel")
        self.assertFalse(any("forgotten" in line for line in r.lines))

    def test_a_handed_press_the_keyboard_has_shown_down_is_checked(self):
        """Where the keys can read the keyboard over an administrator window, a handed press whose release is lost (a
        secure desktop opened, the helper ended) is caught like any other: two ticks after the keyboard shows it up."""
        r = Rig(volume=50, answer=OLD)                             # a tap
        r.real.add(Q)
        r.hand(Q)
        r.run(90)
        self.lose_release(r, Q)
        r.run(60)
        self.assertNotIn(Q, r.k.down)
        r.run(3000)
        self.assertEqual((r.sent, r.level), ([], 50))
        for answer in (NEW, OLD):                                  # a hold
            r = Rig(volume=50, answer=answer)
            r.real.add(Q)
            r.hand(Q)
            r.run(480)
            r.repeat(Q, 300)
            self.lose_release(r, Q)                                # no more repeats, no release
            r.run(60)
            self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 1}, answer)
            level, count = r.level, len(r.bodies)
            r.run(5000)
            self.assertEqual((len(r.bodies), r.level), (count, level), answer)
            self.assertIn("key 0xa2 forgotten: the keyboard has it up, but its release never came", r.lines)

    def test_a_handed_hold_whose_release_is_lost_stops_when_its_repeats_stop(self):
        """Where the keys cannot read the keyboard over an administrator window, the held key's auto-repeat, which the
        helper hands over, shows it is still held. No key_down for 1.1 s: it was let go where nobody heard it (a
        secure desktop opened, the helper ended)."""
        for answer in (NEW, OLD):
            r = Rig(volume=50, answer=answer)                      # no repeat at all (second review, case 1)
            r.hand(Q)
            r.run(1080)
            self.assertIn(Q, r.k.down, answer)
            r.run(30)                                              # 1.11 s after its only key_down
            self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 1}, answer)
            self.assertNotIn(Q, r.k.down, answer)
            level, count = r.level, len(r.bodies)
            r.run(5000)
            self.assertEqual((len(r.bodies), r.level), (count, level), answer)
            self.assertIn("key 0xa2 forgotten: no repeat for 1100 ms, and its release never came", r.lines)
        r = Rig(answer=NEW)                                        # repeats for 1.5 s, then the helper ends
        r.hand(Q)
        r.run(480)
        r.repeat(Q, 1500)
        last = r.now
        r.run(1080)
        self.assertIn(Q, r.k.down)
        r.run(30)
        self.assertEqual((r.sent[-1], r.times[-1]), ("volcancel", last + 1110))
        r.hand(Q, up=True)                                         # a release that comes after all raises nothing
        r.run(300)
        self.assertEqual((r.sent[-1], r.sent.count("volcancel"), r.sent.count("volup")), ("volcancel", 1, 0))

    def test_a_slow_auto_repeat_keeps_a_handed_hold_going(self):
        """The longest wait for the first repeat is 1 s, the slowest repeat about 2.5 a second."""
        r = Rig(answer=NEW)
        r.hand(Q)
        r.run(990)
        r.hand(Q)
        r.repeat(Q, 2000, every=390)
        r.hand(Q, up=True)
        self.assertEqual(({b["hold"] for b in r.bodies}, r.sent[-1], r.sent.count("volcancel")), ({1}, "volcancel", 1))
        self.assertFalse(any("forgotten" in line for line in r.lines))

    def test_a_countdown_over_an_administrator_window_is_left_alone(self):
        """Only the key pressed last repeats, so the key pressed first gets no key_down while both are held, and is
        not forgotten for that."""
        for first, second in ((Q, P), (P, Q)):
            r = Rig(answer=NEW)
            r.hand(first)
            r.run(60)
            r.hand(second)
            r.run(480)
            r.repeat(second, 3600)
            self.assertEqual((r.k.down, r.k.holding, r.window), ({Q, P}, True, ["peek"]), hex(first))
            self.assertFalse(any("forgotten" in line for line in r.lines), hex(first))
            r.hand(Q, up=True)
            r.hand(P, up=True)
            r.run(60)
            self.assertEqual((r.window, r.sent, r.saved), (["peek", "unpeek"], [], []), hex(first))
        r = Rig(answer=NEW)                                        # a hold first, then the skip key as well
        r.hand(Q)
        r.run(480)
        r.repeat(Q, 300)
        r.hand(P)
        self.assertEqual(r.sent[-1], "volcancel")
        r.run(480)
        r.repeat(P, 3600)
        self.assertEqual((r.k.down, r.k.holding, r.window), ({Q, P}, True, ["peek"]))
        r.hand(P, up=True)
        r.hand(Q, up=True)
        self.assertEqual((r.window, r.sent.count("volcancel"), r.sent[-1]), (["peek", "unpeek"], 1, "volcancel"))

    def test_a_hold_the_keys_hear_themselves_needs_no_repeats(self):
        """Not handed: the real keyboard tells whether the key is held (keys a test injects do not repeat)."""
        r = Rig(answer=NEW)
        r.down(Q)
        r.run(3000)
        self.assertEqual((Q in r.k.down, "volcancel" in r.sent), (True, False))
        self.assertGreater(r.sent.count("voldown"), 25)
        r.up(Q)
        self.assertEqual(r.sent[-1], "volcancel")

    def forgotten_early(self, vk):
        """Pressed in an ordinary window; an administrator window comes to the front 0.21 s later, where the keys
        cannot read the keyboard: the key is forgotten on the second tick, before the helper's first repeat."""
        r = Rig(answer=NEW)
        r.down(vk)
        r.run(210)
        r.real.discard(vk)
        r.run(90)
        self.assertNotIn(vk, r.k.down)
        return r

    def test_an_administrator_window_coming_to_the_front_before_the_first_repeat(self):
        """Second review, case 2: the helper's first repeat at 0.5 s shows the key was held all along. The press goes
        on: a hold from 0.5 s, and no raise."""
        for release in (1500, 900):
            r = self.forgotten_early(Q)
            r.run(210)
            r.hand(Q)                                              # the first repeat, 0.51 s into the press
            r.repeat(Q, release - 510)
            r.hand(Q, up=True)
            r.run(300)
            self.assertNotIn("volup", r.sent, release)
            self.assertEqual(({b["hold"] for b in r.bodies}, r.times[0]), ({1}, 540), release)
            self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 1}, release)
        r = self.forgotten_early(Q)                                # the longest wait for the first repeat, 1 s
        r.run(690)
        r.hand(Q)
        r.repeat(Q, 600)
        r.hand(Q, up=True)
        self.assertEqual((r.sent[0], r.times[0], r.sent[-1], "volup" in r.sent), ("voldown", 1020, "volcancel", False))
        r = self.forgotten_early(Q)                                # let go before the first repeat: a tap
        r.hand(Q, up=True)
        self.assertEqual(r.sent, ["volup"])
        r = self.forgotten_early(Q)                                # let go after a hold would have started: nothing
        r.run(240)                                                 # 0.54 s into the press
        r.hand(Q, up=True)
        r.run(300)
        self.assertEqual(r.sent, [])

    def test_the_skip_key_held_when_an_administrator_window_comes_to_the_front(self):
        r = self.forgotten_early(P)
        r.run(210)
        r.hand(P)
        r.repeat(P, 600)
        r.hand(P, up=True)
        self.assertEqual(r.sent, ["pausetoggle"])                  # 0.6 s after the press, not after the repeat
        r = self.forgotten_early(P)                                # let go before the first repeat: a skip
        r.hand(P, up=True)
        self.assertEqual(r.sent, ["altx"])
        r = self.forgotten_early(P)                                # let go at 0.54 s, before the pause: a skip
        r.run(240)
        r.hand(P, up=True)
        self.assertEqual(r.sent, ["altx"])
        r = self.forgotten_early(P)                                # let go after the pause would have come: nothing
        r.run(480)
        r.hand(P, up=True)
        self.assertEqual(r.sent, [])

    def test_a_hold_forgotten_between_two_slow_repeats_goes_on(self):
        """An auto-repeat of 2.5 a second: the administrator window comes to the front between two repeats, the keys
        forget the key and stop the hold; the helper's next repeat shows it is still held, and the lowering goes on
        as a new hold at once. A release that comes instead raises nothing."""
        for goes_on in (True, False):
            r = Rig(answer=NEW)
            r.down(Q)
            r.run(510)
            r.repeat(Q, 390, every=390, handed=False)
            r.real.discard(Q)                                      # the window comes to the front at 0.9 s
            r.run(90)
            self.assertEqual(r.bodies[-1], {"cmd": "volcancel", "hold": 1}, goes_on)
            r.run(300)
            if goes_on:
                r.hand(Q)                                          # the next repeat, at 1.29 s
                r.repeat(Q, 1170, every=390)
                self.assertEqual(r.bodies[r.sent.index("volcancel") + 1], {"cmd": "voldown", "hold": 2, "n": 1})
                self.assertEqual(r.times[r.sent.index("volcancel") + 1], 1320)    # the tick after it
            r.hand(Q, up=True)
            r.run(300)
            self.assertEqual(({b["hold"] for b in r.bodies}, r.bodies[-1]["cmd"]),
                             ({1, 2} if goes_on else {1}, "volcancel"), goes_on)
            self.assertNotIn("volup", r.sent, goes_on)

    def test_a_forgotten_key_is_a_new_press_after_its_release_another_key_or_1_1_s(self):
        def new_tap(r):
            r.hand(Q)
            r.run(300)
            r.hand(Q, up=True)
            r.run(300)
            self.assertEqual(r.sent, ["volup"])
        r = self.forgotten_early(Q)
        r.k.key_up(Q, r.now)                                       # its release, three ticks late
        r.run(150)
        new_tap(r)
        r = self.forgotten_early(Q)
        r.down(A)
        r.up(A)
        r.run(150)
        new_tap(r)
        r = self.forgotten_early(Q)
        r.run(810)                                                 # 1.11 s after its last key_down
        new_tap(r)
        r = Rig(answer=NEW)                                        # another key went down before it was forgotten
        r.down(Q)
        r.run(60)
        r.down(A)
        r.up(A)
        r.run(60)
        r.real.discard(Q)
        r.run(90)
        self.assertNotIn(Q, r.k.down)
        new_tap(r)

    def test_a_key_the_keyboard_never_showed_down_works_as_before(self):
        """A reassigned player key (any but left or right Ctrl) may be one the real keyboard knows by another code than
        Raw Input: never forgotten, never broken. The repeat rule is for handed keys only: a hold Raw Input heard goes
        on without repeats until its release."""
        V, S = 0x78, 0x79                                          # F9, F10
        r = Rig(keys=(V, S))
        r.k.key_down(V, r.now)
        r.run(300)
        r.k.key_up(V, r.now)
        self.assertEqual(r.sent, ["volup"])
        r = Rig(keys=(V, S), answer=NEW)
        r.k.key_down(V, r.now)
        r.run(3000)
        r.k.key_up(V, r.now)
        self.assertEqual((r.sent.count("voldown"), r.sent[-1], r.sent.count("volcancel")), (28, "volcancel", 1))
        r = Rig(keys=(V, S), answer=NEW)
        r.k.key_down(S, r.now)
        r.run(300)
        r.k.key_up(S, r.now)
        r.k.key_down(S, r.now)
        r.run(720)
        r.k.key_up(S, r.now)
        r.k.key_down(V, r.now), r.k.key_down(S, r.now), r.run(1600)
        self.assertTrue(r.k.assigning)
        self.assertEqual((r.sent, r.notes), (["altx", "pausetoggle"], []))
        r = Rig(keys=(V, S), answer=NEW)                           # left Ctrl as an ordinary key: as before too
        r.k.key_down(Q, r.now)
        r.run(300)
        self.assertEqual((r.k.down, r.notes), ({Q}, []))

    def test_a_ctrl_press_the_keyboard_never_shows_down_is_forgotten(self):
        """Sixth review, the one-tick race: left or right Ctrl pressed in an ordinary window, and before the next tick
        an administrator window comes to the front where the keys cannot read the keyboard (the helper off) or a secure
        desktop opens; the key is let go there, and nobody hears it. The keyboard state knows both Ctrl keys by these
        codes, so a press Raw Input hears is checked from its key_down: forgotten two ticks later, with no tap, no hold,
        no pause, and no reassign from the other key's next tap. Before, it stayed down: a hold lowered until another
        key, and right Ctrl paused by itself."""
        for keys in (K.DEFAULTS, (P, Q)):                          # also with the two Ctrl keys swapped
            for vk in keys:
                case = f"keys {keys[0]:#04x},{keys[1]:#04x}, {vk:#04x}"
                r = Rig(keys=keys, answer=NEW)
                r.k.key_down(vk, r.now)                            # heard; the keyboard never shows it down
                r.run(30)
                self.assertIn(vk, r.k.down, case)                  # one tick is not yet a lost release
                r.run(30)
                self.assertEqual(r.k.down, set(), case)
                self.assertIn(f"key {vk:#04x} forgotten: the keyboard has it up, but its release never came", r.lines,
                              case)
                r.run(6000)
                other = keys[1] if vk == keys[0] else keys[0]
                r.press(other, hold=90)
                r.run(1600)
                self.assertEqual((r.sent, r.window, r.k.assigning), (["altx" if other == keys[1] else "volup"], [],
                                                                     False), case)
        r = Rig(answer=NEW)                                        # where the keyboard shows it, a hold is as before
        r.down(Q)
        r.run(3000)
        r.up(Q)
        self.assertEqual((r.sent.count("voldown"), r.sent[-1], r.notes), (28, "volcancel", []))

    def test_a_handed_shortcut_whose_release_is_lost_is_forgotten_too(self):
        """The repeat rule covers a handed volume key that is down, not only a hold: one whose tap a mouse button or
        the wheel cancelled, and whose release was then lost, is forgotten 1.1 s after its last key_down, and the
        next tap raises."""
        r = Rig(answer=NEW)
        r.hand(Q)
        r.run(90)
        r.k.mouse(r.now)
        r.run(1020)                                                # 1.11 s after its only key_down
        self.assertEqual((Q in r.k.down, r.k.wants_mouse()), (False, False))
        r.press(Q)
        r.run(300)
        self.assertEqual(r.sent, ["volup"])

    def stuck(self, vk):
        """Third review, P9: a handed press, another key over the administrator window, and the release lost there,
        where the keys cannot read the keyboard. The key no longer repeats, so the repeat rule cannot tell."""
        r = Rig(answer=NEW)
        r.hand(vk)
        r.run(720)
        r.hand(0)                                                  # another key went down over that window
        r.run(3000)
        self.assertIn(vk, r.k.down)                                # nothing tells yet
        return r

    def test_a_handed_key_another_key_cancelled_is_checked_once_raw_input_hears_a_key(self):
        """Raw Input hears keys only while no administrator window is in front, and then the keys can read the
        keyboard: a handed key whose release was lost is forgotten at once."""
        r = self.stuck(Q)
        self.assertEqual((r.sent[-1], r.k.wants_mouse()), ("volcancel", True))
        r.press(A)                                                 # typed in an ordinary window
        r.run(30)
        self.assertEqual((r.k.down, r.k.wants_mouse()), (set(), False))
        self.assertIn("key 0xa2 forgotten: the keyboard has it up as Raw Input hears a key, and its release never came",
                      r.lines)
        r.press(Q)
        self.assertEqual(r.sent[-1], "volup")
        r = self.stuck(Q)                                          # Alt+Tab from that window: Alt's release is heard
        r.k.key_up(0xA4, r.now)
        r.run(60)
        self.assertEqual(r.k.down, set())
        r = self.stuck(P)                                          # the skip key: the pause label goes
        self.assertEqual((r.sent, r.shown[-1]), (["pausetoggle"], "Пауза / продолжить"))
        r.press(A)
        r.run(30)
        self.assertEqual((r.k.down, r.shown[-1]), (set(), None))
        r.press(P)
        self.assertEqual(r.sent, ["pausetoggle", "altx"])

    def test_a_handed_key_pressed_again_after_another_key_is_a_new_press(self):
        """Only the key pressed last repeats: a key_down of a handed key that is down, after another key, is a new
        press (its release was lost), whether Raw Input hears it or the helper hands it over."""
        for heard in (True, False):
            r = self.stuck(Q)
            if heard:
                r.press(Q)
            else:
                r.hand(Q), r.run(60), r.hand(Q, up=True)
            self.assertEqual(r.sent[-1], "volup", heard)
            self.assertIn("key 0xa2 forgotten: pressed again, so its release never came", r.lines)
        r = Rig(answer=NEW)                                        # soon after the other key: a tap, no hold
        r.hand(Q)
        r.run(300)
        r.hand(0)
        r.run(150)
        r.hand(Q), r.run(60), r.hand(Q, up=True)
        self.assertEqual(r.sent, ["volup"])
        r = Rig(answer=NEW)                                        # its own repeat is no new press
        r.hand(Q)
        r.run(60)
        r.hand(Q)
        r.hand(Q, up=True)
        self.assertEqual(r.sent, ["volup"])

    def test_a_lost_handed_release_never_swallows_the_other_keys_heard_tap(self):
        """Fourth review, A1-A3: the stuck handed key is forgotten as the other player key is heard, before that key
        counts. So the heard tap does what a tap does, with no both-keys countdown and no flash of the player window."""
        with self.subTest("A1: paused there, release lost, no other key; then left Ctrl in an ordinary window"):
            r = Rig(answer=NEW)
            r.hand(P)
            r.run(720)
            r.run(3000)
            self.assertEqual((r.k.down, r.shown[-1]), ({P}, "Пауза / продолжить"))
            r.down(Q)
            self.assertEqual((r.k.down, r.k.holding, r.shown[-1]), ({Q}, False, None))
            r.run(50)
            r.up(Q)
            r.run(60)
            self.assertEqual((r.sent, r.window, r.k.down), (["pausetoggle", "volup"], [], set()))
            self.assertEqual(r.shown[-1], "Громче")
            self.assertIn("key 0xa3 forgotten: the keyboard has it up as Raw Input hears a key, and its release never"
                          " came", r.lines)
        with self.subTest("A2: the same with another key after it"):
            r = self.stuck(P)
            r.press(Q)
            r.run(60)
            self.assertEqual((r.sent, r.window, r.k.down), (["pausetoggle", "volup"], [], set()))
            self.assertFalse(any(text and text.startswith("Переназначение") for text in r.shown))
        with self.subTest("A3: left Ctrl stuck after another key, then right Ctrl heard"):
            r = self.stuck(Q)
            r.press(P)
            r.run(60)
            self.assertEqual((r.sent[-2:], r.window, r.k.down), (["volcancel", "altx"], [], set()))
            self.assertFalse(any(text and text.startswith("Переназначение") for text in r.shown))

    def test_a_handed_press_whose_release_raw_input_hears_is_released_as_usual(self):
        """The administrator window went away during a handed press: its release is heard, and the keyboard shows the
        key up. That is its own release, not a lost one, so a tap still raises or skips."""
        for vk, cmd in ((Q, "volup"), (P, "altx")):
            r = Rig(answer=NEW)
            r.hand(vk)
            r.run(90)
            r.k.key_up(vk, r.now)
            self.assertEqual((r.sent, r.k.down), ([cmd], set()), cmd)
            self.assertFalse(any("forgotten" in line for line in r.lines), cmd)

    def test_a_heard_key_checks_only_the_handed_keys_still_down(self):
        """Fifth review, G3: both keys handed over, left Ctrl let go there with its handed release, right Ctrl still
        held; that release ends the countdown (sixth review). The window goes and a key is heard: right Ctrl, which the
        keyboard shows down, stays down, and left Ctrl, already up, is not forgotten again. Right Ctrl's own release
        then does nothing (the pair took its tap), and its next tap skips."""
        r = Rig(answer=NEW)
        r.hand(Q)
        r.hand(P)
        r.repeat(P, 300)
        r.hand(Q, up=True)
        r.run(100)
        self.assertEqual((r.k.down, r.k.holding, r.window), ({P}, False, ["peek", "unpeek"]))
        r.real.add(P)
        r.press(A)
        r.run(100)
        self.assertEqual((r.k.down, r.k.holding, r.window), ({P}, False, ["peek", "unpeek"]))
        self.assertFalse(any("forgotten" in line for line in r.lines))
        r.up(P)
        r.press(P)
        self.assertEqual((r.sent, r.window), (["altx"], ["peek", "unpeek"]))

    def test_the_repeat_rule_leaves_the_other_handed_key_down(self):
        """Fourth review, M17: right Ctrl held over an administrator window (paused) and a left Ctrl press there whose
        repeats stop. The repeat rule forgets left Ctrl as a release nobody heard, not as one Raw Input heard, so
        right Ctrl, which the keys cannot read there, stays down until its handed release: left Ctrl pressed again
        meanwhile is the pair again, not a tap."""
        r = Rig(answer=NEW)
        r.hand(P)
        r.repeat(P, 720)
        self.assertEqual(r.sent, ["pausetoggle"])
        r.hand(Q)
        r.repeat(Q, 300)
        last = r.now
        self.assertEqual((r.k.down, r.k.holding, r.window), ({Q, P}, True, ["peek"]))
        r.run(1080)
        self.assertEqual(r.k.down, {Q, P})
        r.run(30)                                                  # 1.11 s after its last key_down
        self.assertEqual((r.k.down, r.k.holding, r.window), ({P}, False, ["peek", "unpeek"]))
        self.assertIn("key 0xa2 forgotten: no repeat for 1100 ms, and its release never came", r.lines)
        r.run(300)                                                 # well past two ticks
        self.assertEqual(r.k.down, {P})
        r.run(1200)                                                # 2.6 s after left Ctrl's last key_down
        self.assertGreater(r.now - last, K.SLOW_REPEAT_MS)
        r.hand(Q)                                                  # while right Ctrl is still held
        r.run(60)
        self.assertEqual((r.window, r.k.down, r.k.holding), (["peek", "unpeek", "peek"], {Q, P}, True))
        r.hand(Q, up=True)
        r.hand(P, up=True)
        r.run(60)
        self.assertEqual((r.sent, r.window, r.k.down), (["pausetoggle"], ["peek", "unpeek", "peek", "unpeek"], set()))
        self.assertEqual((r.shown[-1], r.k.holding, r.k.assigning), (None, False, False))


class SlowAutoRepeat(unittest.TestCase):
    """Third review: a press over an administrator window whose auto-repeat is slow or missing (Filter Keys with a
    delay or rate of 1.5 s or 2 s, or no repeat; a keyboard at its longest delay). Where the keys can read the keyboard
    there, it shows the key held, and the hold lasts until the release. Where they cannot, the hold stops 1.1 s after
    the last key_down and goes on at the next repeat with a new id. Neither raises at the end."""

    CASES = {  # the reviewer's probes: (answer, first repeat, then one every, let go at), in ms
        "P1 no repeat, let go at 3 s": (OLD, None, None, 3000),
        "P2a first repeat at 1.5 s, let go at 1.8 s": (OLD, 1500, 500, 1800),
        "P2b first repeat at 1.5 s, let go at 3 s": (NEW, 1500, 500, 3000),
        "P4a first repeat at 1.2 s, let go at 1.5 s": (NEW, 1200, 33, 1500),
        "P4b first repeat at 1.2 s, let go at 3 s": (NEW, 1200, 33, 3000),
        "P7 a repeat every 2 s, let go at 4 s": (NEW, 500, 2000, 4000),
    }

    def press(self, reads, answer, first_repeat, every, release_at):
        """The helper hands over the press, its repeats (on the first tick at or after each) and its release. reads:
        the keys can read the keyboard over that window (test_keys_admin_live.py prints which holds on the runner)."""
        r = Rig(volume=80, answer=answer)
        if reads:
            r.real.add(Q)
        r.hand(Q)
        r.repeats, repeat = [], first_repeat
        while r.now + 30 <= release_at:
            r.run(30)
            if repeat is not None and r.now >= repeat:
                r.hand(Q)
                r.repeats.append(r.now)
                repeat = repeat + every if every else None
        r.real.discard(Q)
        r.hand(Q, up=True)
        r.released = r.now
        r.run(600)
        return r

    def test_where_the_keys_read_the_keyboard_a_hold_lasts_until_its_release(self):
        for name, case in self.CASES.items():
            r = self.press(True, *case)
            self.assertEqual((r.times[0], "volup" in r.sent), (510, False), name)
            self.assertEqual(({b["hold"] for b in r.bodies}, r.sent.count("volcancel"), r.sent[-1], r.times[-1]),
                             ({1}, 1, "volcancel", r.released), name)
            self.assertFalse(any("forgotten" in line for line in r.lines), name)
        r = self.press(True, NEW, None, None, 3000)                # no repeat at all: a voldown every third tick
        self.assertEqual([b["n"] for b in r.voldowns()], list(range(1, 29)))
        self.assertEqual(r.times[r.sent.index("volcancel")], 3000)
        r = self.press(True, *self.CASES["P1 no repeat, let go at 3 s"])
        self.assertLess(r.level, 80 - 14)                          # an older worker: lowered until the release

    def test_where_the_keys_cannot_read_the_keyboard_a_slow_repeat_makes_a_gap_not_a_raise(self):
        stops = {  # name: when hold 1 stopped (1.1 s after the last key_down), when hold 2 started (or None)
            "P1 no repeat, let go at 3 s": (1110, None),
            "P2a first repeat at 1.5 s, let go at 1.8 s": (1110, 1530),
            "P2b first repeat at 1.5 s, let go at 3 s": (1110, 1530),
            "P4a first repeat at 1.2 s, let go at 1.5 s": (1110, 1230),
            "P4b first repeat at 1.2 s, let go at 3 s": (1110, 1230),
            "P7 a repeat every 2 s, let go at 4 s": (1620, 2550),
        }
        for name, case in self.CASES.items():
            r = self.press(False, *case)
            self.assertEqual((r.sent[-1], "volup" in r.sent), ("volcancel", False), name)
            stopped, again = stops[name]
            first_cancel = r.sent.index("volcancel")
            self.assertEqual((r.times[0], r.times[first_cancel], r.bodies[first_cancel]["hold"]), (510, stopped, 1),
                             name)
            self.assertEqual({b["hold"] for b in r.bodies}, {1} if again is None else {1, 2}, name)
            if again is not None:
                self.assertEqual((r.bodies[first_cancel + 1]["hold"], r.times[first_cancel + 1]), (2, again), name)
        r = self.press(False, *self.CASES["P1 no repeat, let go at 3 s"])
        self.assertEqual(r.level, 80 - 14)                         # an older worker: 0.6 s of lowering, then nothing

    def test_a_late_key_down_takes_the_press_up_again_only_within_2_5_s(self):
        """After the repeat rule forgot a key the keys cannot read: a handed key_down less than 2.5 s after the last
        one is a slow repeat, and the press goes on with no tap. Later, or after its release or another key, it is
        a new press. So a release lost over an administrator window costs at most a press within 2.5 s."""
        for gap, after in ((2400, ["volcancel", "voldown", "volcancel"]), (2550, ["volcancel", "volup"])):
            r = Rig(answer=NEW)
            r.hand(Q)
            r.run(gap)                                             # no repeat: forgotten at 1.11 s
            first_cancel = r.sent.index("volcancel")
            r.hand(Q)
            r.run(60)
            r.hand(Q, up=True)
            self.assertEqual(r.sent[first_cancel:], after, gap)
        for between in ("release", "another key"):
            r = Rig(answer=NEW)
            r.hand(Q)
            r.run(1200)
            r.hand(Q, up=True) if between == "release" else r.hand(0)
            r.run(300)
            r.hand(Q), r.run(60), r.hand(Q, up=True)
            self.assertEqual(r.sent[-2:], ["volcancel", "volup"], between)


class Sending(unittest.TestCase):
    """Sender: a hold's commands go out in order from one thread, so a volcancel never overtakes the voldown before
    it; a voldown still waiting when a newer one or a volcancel comes is dropped; a volcancel never is."""

    def worker(self, slow):
        """A fake post(): records each body as it reaches the worker; the answer to `slow` waits for the test."""
        self.arrived, self.started, self.go = [], threading.Event(), threading.Event()

        def deliver(body):
            self.arrived.append(body)
            if body == slow:
                self.started.set()
                self.go.wait(10)                                   # longer than any wait of a test
            return {"ok": True, "volume": "owner"}
        self.addCleanup(self.go.set)
        return deliver

    def settle(self, count):
        for _ in range(500):
            if len(self.arrived) >= count:
                break
            threading.Event().wait(0.01)
        threading.Event().wait(0.05)                               # and nothing more comes

    def test_a_volcancel_waits_for_the_answer_to_the_voldown_before_it(self):
        down = [{"cmd": "voldown", "hold": 7, "n": n} for n in (1, 2, 3)]
        cancel = {"cmd": "volcancel", "hold": 7}
        send, replies = K.Sender(self.worker(slow=down[0])), []
        send(down[0], reply=lambda outcome: replies.append(1))
        self.assertTrue(self.started.wait(5))                      # the first voldown is with a slow worker
        self.outcomes = []
        send(down[1], reply=lambda outcome: (replies.append(2), self.outcomes.append(outcome)))
        send(down[2], reply=lambda outcome: (replies.append(3), self.outcomes.append(outcome)))
        send(cancel)
        threading.Event().wait(0.1)
        self.assertEqual(self.arrived, [down[0]])                  # nothing reaches the worker before its answer
        self.go.set()
        self.settle(2)
        self.assertEqual(self.arrived, [down[0], cancel])          # the stale voldowns 2 and 3 were dropped
        self.assertEqual(replies, [2, 3, 1])                       # a dropped voldown is told so at once ...
        self.assertEqual(self.outcomes[:2], [K.DROPPED, K.DROPPED])  # ... and never reaches the worker

    def test_a_volcancel_is_never_dropped_and_a_newer_voldown_replaces_a_waiting_one(self):
        first = {"cmd": "voldown", "hold": 1, "n": 4}
        send = K.Sender(self.worker(slow=first))
        send(first)
        self.assertTrue(self.started.wait(5))
        later = [{"cmd": "volcancel", "hold": 1}, {"cmd": "voldown", "hold": 2, "n": 1},
                 {"cmd": "voldown", "hold": 2, "n": 2}, {"cmd": "volcancel", "hold": 2},
                 {"cmd": "voldown", "hold": 3, "n": 1}, {"cmd": "voldown", "hold": 3, "n": 2}]
        for body in later:
            send(body)
        self.go.set()
        self.settle(4)
        self.assertEqual(self.arrived, [first, later[0], later[3], later[5]])

    def test_a_tap_does_not_wait_behind_a_slow_hold_command(self):
        slow = {"cmd": "voldown", "hold": 1, "n": 1}
        send, answered = K.Sender(self.worker(slow=slow)), threading.Event()
        send(slow)
        self.assertTrue(self.started.wait(5))
        send({"cmd": "volup"}, reply=lambda outcome: answered.set())
        self.assertTrue(answered.wait(5))
        self.assertEqual(self.arrived, [slow, {"cmd": "volup"}])

    def test_a_refusal_drops_the_volcancels_still_waiting(self):
        """No worker: there is nothing to cancel, and the next hold need not wait behind a volcancel that would be
        refused too (Windows takes about 2 s to refuse a connection to a closed port)."""
        first = {"cmd": "voldown", "hold": 1, "n": 1}
        self.arrived, started, go = [], threading.Event(), threading.Event()

        def deliver(body):
            self.arrived.append(body)
            if body == first:
                started.set()
                go.wait(5)
            return K.REFUSED
        self.addCleanup(go.set)
        send, replies = K.Sender(deliver), []
        send(first, reply=replies.append)
        self.assertTrue(started.wait(5))
        later = [{"cmd": "volcancel", "hold": 1}, {"cmd": "voldown", "hold": 2, "n": 1}]
        cancelled = []
        send(later[0], reply=cancelled.append)
        send(later[1], reply=replies.append)
        go.set()
        self.settle(2)
        self.assertEqual(self.arrived, [first, later[1]])
        self.assertEqual(replies, [K.REFUSED, K.REFUSED])
        self.assertEqual(cancelled, [K.REFUSED])                   # the dropped volcancel is told there is no worker
        send({"cmd": "volcancel", "hold": 2})                      # it was not waiting during a refusal: it goes
        self.settle(3)
        self.assertEqual(self.arrived[2:], [{"cmd": "volcancel", "hold": 2}])

    def test_a_refused_tap_drops_no_volcancel(self):
        """A tap goes on a thread of its own: refused while a voldown is still on its way, it leaves the volcancel
        waiting, so the hold's line still counts that voldown's answer before its volcancel's."""
        first, cancel = {"cmd": "voldown", "hold": 1, "n": 1}, {"cmd": "volcancel", "hold": 1}
        self.arrived, started, go = [], threading.Event(), threading.Event()

        def deliver(body):
            self.arrived.append(body)
            if body == first:
                started.set()
                go.wait(10)
            return K.REFUSED
        self.addCleanup(go.set)
        send, replies, tapped = K.Sender(deliver), [], threading.Event()
        send(first, reply=lambda outcome: replies.append(("voldown", outcome)))
        self.assertTrue(started.wait(5))
        send(cancel, reply=lambda outcome: replies.append(("volcancel", outcome)))
        send({"cmd": "volup"}, reply=lambda outcome: tapped.set())
        self.assertTrue(tapped.wait(5))
        threading.Event().wait(0.05)
        self.assertEqual(replies, [], "the tap's refusal dropped nothing")
        go.set()
        self.settle(3)
        # The voldown's own refusal then drops the volcancel, which is told so after the voldown's answer.
        self.assertEqual(replies, [("voldown", K.REFUSED), ("volcancel", K.REFUSED)])
        self.assertNotIn(cancel, self.arrived)

    def test_a_timeout_drops_no_volcancel(self):
        """A worker that does not answer in time is still there, and its hold has to end: the volcancel waiting behind
        a voldown that timed out still goes. Only a refusal (no worker) drops it."""
        first, cancel = {"cmd": "voldown", "hold": 1, "n": 1}, {"cmd": "volcancel", "hold": 1}
        self.arrived, started, go = [], threading.Event(), threading.Event()

        def deliver(body):
            self.arrived.append(body)
            if body == first:
                started.set()
                go.wait(10)
                return None                                        # post() gave up waiting
            return {"ok": True, "volume": "owner"}
        self.addCleanup(go.set)
        send, replies = K.Sender(deliver), []
        send(first, reply=replies.append)
        self.assertTrue(started.wait(5))
        send(cancel)
        go.set()
        self.settle(2)
        self.assertEqual((self.arrived, replies), ([first, cancel], [None]))

    def test_the_keys_send_through_post_by_default(self):
        self.assertIs(K.Sender().deliver, K.post)

    def test_the_keys_send_through_a_sender(self):
        """run() is Windows only: a thread per command there would let a volcancel overtake its voldown again."""
        run = Path(K.__file__).read_text(encoding="utf-8").split("\ndef run(", 1)[1]
        self.assertIn("keys = Keys(keys_file.load(), send=Sender(),", run)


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
