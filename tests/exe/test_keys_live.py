"""The player keys on a real Windows desktop (tests/exe/README.md): real key presses, Raw Input, the keys' own
process from the exe's folder, and the Windows volume of a sound card. The worker is a stand-in that records what
the keys send, so a slow or broken worker cannot make a key test fail. It answers as a worker without the volume
module does (every worker before #285), unless a test makes it answer as one with it (NEW).

tests/desktop/test_keys.py checks the same rules on the key logic alone, anywhere; this file checks that they hold
when Windows delivers the keys.
"""
import os
import subprocess
import time
import unittest

from tests.exe import live

NEW = {"ok": True, "volume": "owner", "said": "raised"}    # a worker whose volume module leads (#285)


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
        self.worker.clear()
        self.worker.status, self.worker.answer = 200, {}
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

    def test_a_tap_on_left_ctrl_sends_volup_and_presses_no_volume_key(self):
        """#278: the keys used to press Volume Up and Volume Down for Windows' flyout. At 100% that pair leaves 98%
        (seen on this runner), and at 50% a lone Volume Up would leave 52%: a press of either shows here."""
        for answer in ({}, NEW):
            for level in (100, 50):
                self.worker.answer = answer
                self.assertEqual(live.set_volume(level), level)
                self.worker.clear()
                self.keyboard.tap("LCTRL")
                self.assertEqual(self.worker.wait_for(1), ["volup"])
                time.sleep(0.5)
                self.assertEqual(live.volume(), level, f"a tap moved the Windows volume from {level}% (answer {answer})")
                self.assertEqual(self.worker.commands, ["volup"])

    def test_a_press_of_0_4_s_on_left_ctrl_is_a_tap(self):
        """The owner 2026-12-30: a hold starts after 0.5 s, so a slow tap still raises."""
        live.set_volume(60)
        self.keyboard.tap("LCTRL", hold=0.4)
        self.assertEqual(self.worker.wait_for(1), ["volup"])
        self.assertNothingMore(["volup"], 0.5)
        self.assertEqual(live.volume(), 60)

    def test_the_corner_label_says_what_the_worker_answered(self):
        self.assertTrue(live.wait_until(lambda: not live.window_texts(self.keys.pid), 2), "a label from before shows")
        for said, text in (("raised", "Громче"), ("at_level", "Это твой уровень"), ("silent", "Музыка не играет")):
            self.worker.answer = dict(NEW, said=said)
            self.keyboard.tap("LCTRL")
            shown = live.wait_until(lambda: live.window_texts(self.keys.pid), 1, 0.01)
            self.assertEqual(shown, [text])
            gone = live.wait_until(lambda: text not in live.window_texts(self.keys.pid), 1.5, 0.02)
            self.assertTrue(gone, f"the label {text!r} did not go within 1.5 s (it shows for 0.6 s)")

    def test_holding_right_ctrl_pauses_and_does_not_skip(self):
        self.keyboard.down("RCTRL")
        time.sleep(0.9)                             # PAUSE_HOLD_MS is 600
        self.keyboard.up("RCTRL")
        self.assertEqual(self.worker.wait_for(1), ["pausetoggle"])
        self.assertNothingMore(["pausetoggle"], 0.5)

    def test_holding_left_ctrl_tells_the_volume_module_and_leaves_windows_alone(self):
        self.worker.answer = NEW
        live.set_volume(60)
        pressed = time.monotonic()
        self.keyboard.down("LCTRL")
        time.sleep(1.2)                             # after 500 ms: voldown about every 90 ms
        self.keyboard.up("LCTRL")
        time.sleep(0.5)
        bodies = list(self.worker.bodies)
        downs = [body for _, body in bodies if body.get("cmd") == "voldown"]
        self.assertTrue(downs, "holding the volume key sent no voldown")
        hold = downs[0].get("hold")
        numbers = [body.get("n") for body in downs]
        # n counts the voldowns the keys made; one still waiting when a newer one comes is dropped. Nothing else is
        # waiting to go here, so the first goes out at once.
        self.assertEqual((numbers[0], numbers), (1, sorted(set(numbers))), numbers)
        self.assertEqual({body.get("hold") for body in downs}, {hold})
        self.assertTrue(5 <= numbers[-1] <= 11, f"{numbers[-1]} voldowns in 0.7 s, not one about every 90 ms")
        cancels = [body for _, body in bodies if body.get("cmd") == "volcancel"]
        self.assertEqual(cancels, [{"cmd": "volcancel", "hold": hold}])
        # A hold's commands go out in order from one thread: no voldown reaches the worker after its volcancel.
        self.assertEqual(bodies[-1][1], {"cmd": "volcancel", "hold": hold}, "a voldown came after the volcancel")
        first = bodies[0][0] - pressed
        self.assertTrue(0.45 <= first <= 0.75, f"the hold started {first:.3f} s after the press, not after 0.5 s")
        self.assertEqual(live.volume(), 60, "the keys moved Windows while the worker's volume module leads")

    def test_holding_left_ctrl_with_an_older_worker_lowers_the_windows_volume(self):
        live.set_volume(60)
        self.keyboard.down("LCTRL")
        time.sleep(1.2)                             # after 500 ms: 2 points about every 90 ms
        self.keyboard.up("LCTRL")
        level = live.volume()
        self.assertLessEqual(level, 52, "holding the volume key did not lower the Windows volume")
        self.assertGreater(level, 0)
        time.sleep(0.3)
        commands = list(self.worker.commands)
        self.assertEqual((commands[:1], commands[-1:]), (["voldown"], ["volcancel"]), commands)
        self.assertEqual(set(commands), {"voldown", "volcancel"})

    def test_the_mouse_wheel_during_a_hold_stops_it(self):
        """Ctrl+wheel is a shortcut: Raw Input hears the mouse while the volume key is down (#261)."""
        self.worker.answer = NEW
        self.keyboard.down("LCTRL")
        time.sleep(0.9)
        turned = time.monotonic()
        self.keyboard.wheel()
        time.sleep(0.8)
        self.keyboard.up("LCTRL")
        time.sleep(0.3)
        bodies = list(self.worker.bodies)
        cancels = [at for at, body in bodies if body.get("cmd") == "volcancel"]
        self.assertTrue(any(body.get("cmd") == "voldown" for _, body in bodies), "the hold did not start")
        self.assertEqual(len(cancels), 1, bodies)
        self.assertLess(cancels[0] - turned, 0.2, "the hold did not stop at the wheel")
        self.assertEqual(bodies[-1][1].get("cmd"), "volcancel", "the keys went on after the wheel")

        self.worker.clear()
        self.worker.answer = {}                     # an older worker: the keys lower Windows themselves
        live.set_volume(60)
        self.keyboard.down("LCTRL")
        time.sleep(0.9)                             # about five steps of 2 points
        self.keyboard.wheel()
        time.sleep(0.8)                             # about eight more, had it gone on
        self.keyboard.up("LCTRL")
        level = live.volume()
        self.assertLess(level, 60, "the hold did not start")
        self.assertGreaterEqual(level, 44, "the hold went on after the wheel")

    def test_left_ctrl_pressed_while_a_mouse_button_is_held_is_a_shortcut(self):
        """A drag, then Ctrl to copy: neither a tap nor a hold, also when the drop comes while Ctrl is down. The
        stand-in answers as an older worker, so a hold would also lower Windows itself."""
        live.set_volume(60)
        self.keyboard.button_down()
        time.sleep(0.1)
        self.keyboard.tap("LCTRL", hold=0.1)        # a tap while the button is down
        time.sleep(0.1)
        self.keyboard.button_up()
        time.sleep(0.3)
        self.keyboard.button_down()
        time.sleep(0.1)
        self.keyboard.down("LCTRL")
        time.sleep(1.0)                             # past the 0.5 s at which a hold would start
        self.keyboard.button_up()                   # the drop, while Ctrl is still down
        time.sleep(0.1)
        self.keyboard.up("LCTRL")
        self.assertNothingMore(wait=0.8)
        self.assertEqual(live.volume(), 60, "Ctrl during a drag moved the Windows volume")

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
