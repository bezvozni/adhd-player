"""The player keys on a real Windows desktop (tests/exe/README.md): real key presses, Raw Input, the keys' own
process from the exe's folder, and the Windows volume of a sound card. The worker is a stand-in that records what
the keys send, so a slow or broken worker cannot make a key test fail.

tests/desktop/test_keys.py checks the same rules on the key logic alone, anywhere; this file checks that they hold
when Windows delivers the keys.
"""
import os
import subprocess
import time
import unittest

from tests.exe import live


@live.ONLY_ON_CI
class PlayerKeys(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.stop_player()
        try:
            os.remove(live.hotkeys_file())          # the default keys: left Ctrl = volume, right Ctrl = next track
        except OSError:
            pass
        cls.worker = live.StandInWorker()
        cls.addClassCleanup(cls.worker.close)          # also when the keys do not start
        cls.keys = live.start_keys()
        cls.keyboard = live.Keyboard()

    @classmethod
    def tearDownClass(cls):
        cls.keyboard.release_all()
        live.stop(cls.keys)

    def setUp(self):
        self.keyboard.release_all()
        time.sleep(0.3)
        self.worker.commands.clear()
        self.worker.status = 200
        self.assertIsNone(self.keys.poll(), "the keys process has ended")

    def tearDown(self):
        self.keyboard.release_all()
        self.assertTrue(live.reset_keys_file(), "keys.py did not go back to the default keys within 6 s; keys.log ends:\n"
                        + "\n".join(live.keys_log_lines()[-8:]))

    def assertNothingMore(self, sent=(), wait=1.0):
        """After `wait` s the keys have sent `sent` and nothing else."""
        time.sleep(wait)
        self.assertEqual(self.worker.commands, list(sent), "the keys sent a command for a press that is not theirs")

    def test_a_tap_on_right_ctrl_is_next_track(self):
        self.keyboard.tap("RCTRL")
        self.assertEqual(self.worker.wait_for(1), ["altx"])
        self.assertNothingMore(["altx"], 0.5)

    def test_a_tap_on_left_ctrl_asks_the_page_for_louder_and_leaves_windows_alone(self):
        live.set_volume(50)
        self.keyboard.tap("LCTRL")
        self.assertEqual(self.worker.wait_for(1), ["volup"])
        time.sleep(1)                               # the keys flash Windows' volume indicator: up one step, down one
        self.assertEqual(live.volume(), 50)

    def test_holding_right_ctrl_pauses_and_does_not_skip(self):
        self.keyboard.down("RCTRL")
        time.sleep(0.9)                             # PAUSE_HOLD_MS is 600
        self.keyboard.up("RCTRL")
        self.assertEqual(self.worker.wait_for(1), ["pausetoggle"])
        self.assertNothingMore(["pausetoggle"], 0.5)

    def test_holding_left_ctrl_lowers_the_windows_volume(self):
        live.set_volume(60)
        self.keyboard.down("LCTRL")
        time.sleep(1.2)                             # after 300 ms: 2 points every 75 ms
        self.keyboard.up("LCTRL")
        level = live.volume()
        self.assertLessEqual(level, 50, "holding the volume key did not lower the Windows volume")
        self.assertGreater(level, 0)
        self.assertEqual(self.worker.commands, [])

    def test_ctrl_with_another_key_is_a_shortcut_not_a_player_key(self):
        for ctrl in ("LCTRL", "RCTRL"):
            self.keyboard.down(ctrl)
            time.sleep(0.05)
            self.keyboard.tap("F13")
            self.keyboard.up(ctrl)
        self.assertNothingMore()

    def test_both_keys_held_then_two_new_keys_reassign_them(self):
        self.keyboard.down("LCTRL", "RCTRL")
        time.sleep(1.9)                             # the reassign countdown is 1.5 s
        self.keyboard.up("LCTRL", "RCTRL")
        time.sleep(0.2)
        self.keyboard.tap("F13")                    # the new volume key
        time.sleep(0.2)
        self.keyboard.tap("F14")                    # the new next-track key
        saved = live.wait_until(lambda: live.hotkeys_file().is_file() and live.hotkeys_file().read_text(), 3)
        self.assertEqual(saved, "124,125")
        self.keyboard.tap("F14")
        self.keyboard.tap("RCTRL")                  # no longer a player key
        self.assertEqual(self.worker.wait_for(1), ["altx"])
        self.assertNothingMore(["altx"], 0.5)

    def test_escape_cancels_a_reassign(self):
        self.keyboard.down("LCTRL", "RCTRL")
        time.sleep(1.9)
        self.keyboard.up("LCTRL", "RCTRL")
        time.sleep(0.2)
        self.keyboard.tap("ESC")
        time.sleep(0.5)
        self.assertFalse(live.hotkeys_file().exists())
        self.keyboard.tap("RCTRL")
        self.assertEqual(self.worker.wait_for(1), ["altx"])

    def test_keys_written_to_the_file_apply_without_a_restart(self):
        live.hotkeys_file().parent.mkdir(parents=True, exist_ok=True)
        before = len(live.keys_log_lines())
        live.hotkeys_file().write_text("124,125", encoding="utf-8")
        reloaded = live.wait_until(lambda: any("keys reloaded: volume 0x7c, skip 0x7d" in line
                                               for line in live.keys_log_lines()[before:]), 5)
        self.assertTrue(reloaded, "keys.py did not pick up the new keys within 5 s")
        self.keyboard.tap("F14")
        self.assertEqual(self.worker.wait_for(1), ["altx"])

    def test_the_keys_live_through_a_worker_that_fails(self):
        self.worker.status = 500
        for _ in range(3):
            self.keyboard.tap("RCTRL")
            time.sleep(0.2)
        self.worker.wait_for(3)
        self.worker.status = 200
        self.worker.commands.clear()
        self.assertIsNone(self.keys.poll(), "the keys process ended after the worker failed")
        self.keyboard.tap("RCTRL")
        self.assertEqual(self.worker.wait_for(1), ["altx"])

    def test_a_second_copy_of_the_keys_leaves_at_once(self):
        second = subprocess.Popen([str(live.PYTHONW), "-X", "utf8", "-B", str(live.KEYS_SCRIPT)],
                                  cwd=str(live.PLAYER))
        try:
            self.assertEqual(second.wait(10), 0)
        finally:
            live.stop(second)
        self.keyboard.tap("RCTRL")
        self.assertEqual(self.worker.wait_for(1), ["altx"], "one key press reached the player more than once")


if __name__ == "__main__":
    unittest.main()
