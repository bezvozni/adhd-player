"""Player keys without AutoHotkey (desktop/windows/hotkeys/keys.py): the key logic, driven by fake key events."""
import itertools
import tempfile
import unittest
from pathlib import Path

from desktop.windows.hotkeys import keys as K

Q, P = K.DEFAULTS              # the default volume / skip keys (left Ctrl, right Ctrl)
ESC, A = 0x1B, 0x41


class Rig:
    def __init__(self, volume=50, keys=K.DEFAULTS):
        self.level, self.sent, self.shown, self.saved, self.indicated = volume, [], [], [], 0
        self.window = []
        self.k = K.Keys(keys, send=self.sent.append, volume=lambda: self.level, set_volume=self.set,
                        show=lambda t, f: self.shown.append(t), hide=lambda: self.shown.append(None),
                        save=self.saved.append, indicator=self.indicate,
                        peek=lambda: self.window.append("peek"), unpeek=lambda: self.window.append("unpeek"))
        self.now = 0

    def set(self, level):
        self.level = level
        return level

    def indicate(self):
        self.indicated += 1

    def press(self, vk, hold=50):
        self.k.key_down(vk, self.now)
        self.run(hold)
        self.k.key_up(vk, self.now)

    def run(self, ms):
        for _ in range(ms // 30):
            self.now += 30
            self.k.tick(self.now)


class KeyLogic(unittest.TestCase):
    def test_skip_tap_and_hold_to_pause(self):
        r = Rig()
        r.press(P)
        self.assertEqual(r.sent, ["altx"])
        r.press(P, hold=700)                   # pause on the right key: hold the next-track key
        self.assertEqual(r.sent, ["altx", "pausetoggle"])

    def test_volume_tap_asks_the_player_and_leaves_windows_volume_alone(self):
        r = Rig(volume=50)
        r.press(Q)
        self.assertEqual(r.sent, ["volup"])     # the page gives back its faded gain, up to the hand-set level
        self.assertEqual(r.level, 50)
        self.assertEqual(r.indicated, 1)

    def test_hold_volume_lowers(self):
        r = Rig(volume=50)
        r.press(Q, hold=900)
        self.assertLess(r.level, 40)
        self.assertIn("Тише", r.shown)
        self.assertEqual(r.sent, [])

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


if __name__ == "__main__":
    unittest.main()
