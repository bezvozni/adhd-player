"""The player keys while the active window belongs to a program started as administrator (#260, docs/adr/0008).

The keys run without administrator rights, as on the listener's PC. Windows keeps the keyboard away from such a
program while an administrator's window is active, unless the listener turned the helper on (AdminKeys.cs). The
ordinary window is the control: same keys, same presses.
"""
import os
import subprocess
import time
import unittest
from pathlib import Path

from tests.exe import live

HELPER = Path(os.environ.get("ProgramFiles", "")) / "ADHD Player keys" / "ADHDPlayerKeys.exe"


def admin_keys(action):
    """What the tray menu item runs after the consent window (the runner is an administrator already)."""
    sid = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True)
    return subprocess.run([str(live.EXE), "--admin-keys", action, sid.stdout.strip().split(",")[-1].strip('"')],
                          timeout=60).returncode


def helper_pid():
    out = subprocess.run(["tasklist", "/fi", "imagename eq ADHDPlayerKeys.exe", "/fo", "csv", "/nh"],
                         capture_output=True, text=True).stdout
    return int(out.split('","')[1]) if "ADHDPlayerKeys" in out else None


def task_exists():
    return subprocess.run(["schtasks", "/query", "/tn", "ADHD Player keys"], capture_output=True).returncode == 0


@live.ONLY_ON_CI
class Rig(unittest.TestCase):
    """The stand-in worker, ordinary keys, and a key pressed over a window of either kind."""

    @classmethod
    def start(cls):
        cls.worker = live.StandInWorker()
        cls.addClassCleanup(cls.worker.close)
        cls.keys = live.start_keys(ordinary=True)
        cls.addClassCleanup(live.stop, cls.keys)
        cls.keyboard = live.Keyboard()
        cls.addClassCleanup(cls.keyboard.release_all)

    def over(self, title, administrator):
        window = live.open_front_window(title, administrator)
        self.addCleanup(live.stop, window)
        self.assertEqual(live.integrity(self.keys.pid), live.ORDINARY)
        self.assertEqual(live.integrity(live.active_window()[1]), live.ADMINISTRATOR if administrator else live.ORDINARY)
        self.worker.commands.clear()

    def sent(self, count=1):
        """The commands so far, a second after the first `count` arrived: a double would be there by then."""
        self.worker.wait_for(count)
        time.sleep(1)
        return list(self.worker.commands)


@live.ONLY_ON_CI
class WithoutTheHelper(Rig):
    """Off, as after a fresh install. This is why the helper exists; it also shows that the tests below open windows
    that do keep the keyboard from the keys."""

    @classmethod
    def setUpClass(cls):
        live.stop_player()
        admin_keys("off")
        cls.start()

    def test_next_track_over_an_ordinary_window(self):
        self.over("ordinary window", False)
        self.keyboard.tap("RCTRL")
        self.assertEqual(self.sent(), ["altx"])

    def test_windows_keeps_the_keys_deaf_over_an_administrator_window(self):
        self.over("administrator window", True)
        self.keyboard.tap("RCTRL")
        self.assertEqual(self.sent(), [])


@live.ONLY_ON_CI
class WithTheHelper(Rig):
    @classmethod
    def setUpClass(cls):
        live.stop_player()
        if admin_keys("on") != 0:
            raise AssertionError("--admin-keys on failed")
        cls.addClassCleanup(admin_keys, "off")
        subprocess.run(["taskkill", "/f", "/im", "ADHDPlayerKeys.exe"], capture_output=True)
        cls.start()                                     # the ordinary keys have to start the helper themselves
        if not live.wait_until(helper_pid, 20, 0.5):
            raise AssertionError("the keys did not start the helper; keys.log:\n" + "\n".join(live.keys_log_lines()[-8:]))
        time.sleep(1)

    def test_next_track_over_an_administrator_window(self):
        self.assertEqual(live.integrity(helper_pid()), live.ADMINISTRATOR)
        self.over("administrator window", True)
        self.keyboard.tap("RCTRL")
        self.assertEqual(self.sent(), ["altx"])

    def test_louder_and_pause_over_an_administrator_window(self):
        self.over("administrator window", True)
        self.keyboard.tap("LCTRL")
        self.assertEqual(self.sent(), ["volup"])
        self.keyboard.down("RCTRL")
        time.sleep(0.9)
        self.keyboard.up("RCTRL")
        self.assertEqual(self.sent(2), ["volup", "pausetoggle"])

    def test_a_shortcut_over_an_administrator_window_is_not_a_player_key(self):
        self.over("administrator window", True)
        self.keyboard.down("RCTRL")
        time.sleep(0.05)
        self.keyboard.tap("F13")
        self.keyboard.up("RCTRL")
        self.assertEqual(self.sent(), [])

    def test_a_tap_over_an_ordinary_window_still_counts_once(self):
        self.over("ordinary window", False)
        self.keyboard.tap("RCTRL")
        self.assertEqual(self.sent(), ["altx"])

    def test_a_key_released_over_an_administrator_window_is_released(self):
        self.over("ordinary window", False)
        self.keyboard.down("RCTRL")
        window = live.open_front_window("administrator window", True)
        self.addCleanup(live.stop, window)
        self.keyboard.up("RCTRL")
        time.sleep(0.5)
        self.worker.commands.clear()                    # held for as long as the window took to open: a pause
        self.keyboard.tap("RCTRL")
        self.assertEqual(self.sent(), ["altx"])


@live.ONLY_ON_CI
class TurningItOff(unittest.TestCase):
    def test_off_leaves_nothing_behind(self):
        self.addCleanup(admin_keys, "off")
        self.assertEqual(admin_keys("on"), 0)
        self.assertTrue(HELPER.is_file() and task_exists())
        self.assertTrue(live.wait_until(helper_pid, 10, 0.5))
        self.assertEqual(admin_keys("off"), 0)
        self.assertFalse(HELPER.parent.exists() or task_exists() or helper_pid())
