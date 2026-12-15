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

    def wait_for_a_change(self, read_first):
        """Start a process that waits for a volume change (after reading the volume first, as the worker does, or
        not), change the volume from here, and check that the wait woke at once."""
        live.set_volume(40)
        # The first wait starts a thread that registers with Windows. Wait for that registration before changing
        # the volume, since a change made before it is not reported.
        waiter = subprocess.Popen(
            [str(live.PYTHON), "-X", "utf8", "-B", "-c",
             "import sys, time; sys.path.insert(0, %r)\n"
             "from desktop.windows import volume\n"
             "%s\n"
             "t = time.monotonic(); volume.wait_volume_event(0.01)\n"
             "while volume._watch['callback'] is None and time.monotonic() - t < 15: time.sleep(0.05)\n"
             "print('ready', round(time.monotonic() - t, 2), volume._watch['callback'] is not None, flush=True)\n"
             "t = time.monotonic(); volume.wait_volume_event(10)\n"
             "print(round(time.monotonic() - t, 2), volume.system_volume(), flush=True)"
             % (str(live.PLAYER), "volume.system_volume()" if read_first else "")],
            cwd=str(live.PLAYER), stdout=subprocess.PIPE, text=True)
        try:
            ready, took, registered = waiter.stdout.readline().split()
            self.assertEqual(ready, "ready")
            if registered != "True":
                self.fail(f"the volume watch did not register with Windows within {took} s. volume_probe.py says:\n"
                          + self.probe())
            time.sleep(0.5)
            live.set_volume(55)
            waited, level = waiter.stdout.readline().split()
        finally:
            live.stop(waiter)
        self.assertLess(float(waited), 3.0, f"the wait did not wake on Windows' change event (the watch registered "
                                            f"after {took} s). volume_probe.py says:\n" + self.probe())
        self.assertEqual(int(level), 55)

    def test_a_change_made_elsewhere_wakes_the_wait_at_once(self):
        self.wait_for_a_change(read_first=True)

    # Known finding #130: when the watch thread is the first to import comtypes, its registration fails. The fix
    # removes this mark; the test fails as soon as the registration works, so the mark cannot outlive the fix.
    @unittest.expectedFailure
    def test_a_first_wait_before_any_volume_read_also_wakes(self):
        self.wait_for_a_change(read_first=False)

    @staticmethod
    def probe():
        done = subprocess.run([str(live.PYTHON), "-X", "utf8", "-B", str(Path(__file__).with_name("volume_probe.py")),
                               str(live.PLAYER)], cwd=str(live.PLAYER), capture_output=True, text=True, timeout=60)
        return done.stdout + done.stderr[-2000:]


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
