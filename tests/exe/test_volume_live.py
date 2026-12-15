"""The Windows volume through the player's own code (desktop/windows/volume.py) and the exe's bundled Python and
pycaw, on a real sound card (tests/exe/README.md). tests/desktop/test_windows_volume.py checks the same module
with a fake pycaw; this file checks it against Windows.
"""
import subprocess
import time
import unittest
from pathlib import Path

from tests.exe import live


@live.ONLY_ON_CI
class WindowsVolume(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.stop_player()

    def test_a_level_that_is_set_is_the_level_that_is_read(self):
        for level in (37, 80, 5):
            with self.subTest(level=level):
                self.assertEqual(live.set_volume(level), level)
                self.assertEqual(live.volume(), level)

    def test_decibels_stay_inside_the_device_range(self):
        result = live.bundled(
            "from desktop.windows import volume as v\n"
            "low, high = v._volume_interface().GetVolumeRange()[:2]\n"
            "print(json.dumps({'low': round(low, 3), 'high': round(high, 3), 'down': v.set_system_volume_db(-500),"
            " 'up': v.set_system_volume_db(30)}))")
        self.assertEqual(result["down"], result["low"])
        self.assertEqual(result["up"], result["high"])

    def test_every_thread_of_a_server_can_read_the_volume(self):
        # 2026-12-04: /api/volume answered null because the server's request threads never initialized COM.
        levels = live.bundled(
            "import threading\n"
            "from desktop.windows.volume import system_volume\n"
            "out = []\n"
            "threads = [threading.Thread(target=lambda: out.append(system_volume())) for _ in range(4)]\n"
            "[t.start() for t in threads]; [t.join() for t in threads]\n"
            "print(json.dumps(out))")
        self.assertEqual(len(levels), 4)
        self.assertNotIn(None, levels)

    def test_a_change_made_elsewhere_wakes_the_wait_at_once(self):
        live.set_volume(40)
        waiter = subprocess.Popen(
            [str(live.PYTHON), "-X", "utf8", "-B", "-c",
             "import sys, time; sys.path.insert(0, %r)\n"
             "from desktop.windows.volume import wait_volume_event, system_volume\n"
             "wait_volume_event(0.01); time.sleep(1)\n"          # the watch thread registers with Windows
             "print('ready', flush=True); t = time.monotonic(); wait_volume_event(10)\n"
             "print(round(time.monotonic() - t, 2), system_volume(), flush=True)" % str(live.PLAYER)],
            cwd=str(live.PLAYER), stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(waiter.stdout.readline().strip(), "ready")
            time.sleep(0.5)
            live.set_volume(55)
            waited, level = waiter.stdout.readline().split()
        finally:
            live.stop(waiter)
        if float(waited) >= 3.0:
            probe = subprocess.run([str(live.PYTHON), "-X", "utf8", "-B", str(Path(__file__).with_name("volume_probe.py")),
                                    str(live.PLAYER)], cwd=str(live.PLAYER), capture_output=True, text=True, timeout=60)
            self.fail(f"the wait did not wake on Windows' change event (waited {waited} s). volume_probe.py says:\n"
                      + probe.stdout + probe.stderr[-2000:])
        self.assertEqual(int(level), 55)


@live.ONLY_ON_CI
class ExeWorker(unittest.TestCase):
    """The exe starts its worker without a window (--no-window --wait), and the worker starts the keys. The test
    then plays the page: it long-polls /api/cmd for the commands the keys send."""

    @classmethod
    def setUpClass(cls):
        live.stop_player()
        before = len(live.keys_log_lines())
        started = subprocess.run([str(live.EXE), "--no-window", "--wait", "150"], cwd=str(live.EXE_DIR), timeout=200)
        if started.returncode != 0:
            raise AssertionError("ADHDPlayer.exe --no-window: the worker did not answer (exit %d)" % started.returncode)
        cls.keys_started = live.wait_until(
            lambda: any("keys started" in line for line in live.keys_log_lines()[before:]), 30)
        cls.keyboard = live.Keyboard()

    @classmethod
    def tearDownClass(cls):
        cls.keyboard.release_all()
        live.stop_player()

    def test_the_worker_reports_the_windows_volume(self):
        live.set_volume(63)
        status, body = live.api("/api/volume")
        self.assertEqual(status, 200)
        self.assertEqual(body["volume"], 63)
        self.assertIsNotNone(body["db"])

    def test_the_page_hears_a_volume_change_as_soon_as_it_happens(self):
        live.set_volume(30)
        _, now = live.api("/api/volume")
        results = {}

        def wait():
            started = time.monotonic()
            results["answer"] = live.api("/api/volume-wait?db=%s" % now["db"], timeout=20)
            results["after"] = time.monotonic() - started

        import threading
        thread = threading.Thread(target=wait)
        thread.start()
        time.sleep(1)
        live.set_volume(45)
        thread.join(20)
        status, body = results["answer"]
        self.assertEqual(status, 200)
        self.assertEqual(body["volume"], 45)
        self.assertLess(results["after"], 4.0, "/api/volume-wait answered only on its timeout")

    def test_a_key_press_reaches_the_open_page(self):
        self.assertTrue(self.keys_started, "the worker did not start the player keys:\n"
                        + "\n".join(live.keys_log_lines()[-20:]))
        results = {}                                        # the first page to poll becomes the active one

        import threading
        thread = threading.Thread(target=lambda: results.setdefault("cmd", live.api("/api/cmd?pid=exe-test", timeout=30)))
        thread.start()
        time.sleep(0.5)
        self.keyboard.tap("RCTRL")
        thread.join(10)
        self.assertEqual(results.get("cmd"), (200, {"cmd": "altx"}))


if __name__ == "__main__":
    unittest.main()
