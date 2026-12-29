"""The player keys while the active window belongs to a program started as administrator (#260, docs/adr/0008).

The keys run without administrator rights, as on the listener's PC. Windows keeps the keyboard away from such a
program while an administrator's window is active. The ordinary window is the control: same keys, same presses.
"""
import unittest

from tests.exe import live


@live.ONLY_ON_CI
class KeysOverAnyWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.stop_player()
        cls.worker = live.StandInWorker()
        cls.addClassCleanup(cls.worker.close)
        cls.keys = live.start_keys(ordinary=True)
        cls.addClassCleanup(live.stop, cls.keys)
        cls.keyboard = live.Keyboard()

    def tap_over(self, title, administrator):
        window = live.open_front_window(title, administrator)
        self.addCleanup(live.stop, window)
        self.assertEqual(live.integrity(self.keys.pid), live.ORDINARY)
        self.assertEqual(live.integrity(live.active_window()[1]), live.ADMINISTRATOR if administrator else live.ORDINARY)
        self.worker.commands.clear()
        self.keyboard.tap("RCTRL")
        return self.worker.wait_for(1)

    def test_next_track_over_an_ordinary_window(self):
        self.assertEqual(self.tap_over("ordinary window", False), ["altx"])

    def test_next_track_over_an_administrator_window(self):
        self.assertEqual(self.tap_over("administrator window", True), ["altx"])
