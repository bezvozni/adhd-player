"""The Windows volume through the player's own code (desktop/windows/volume.py) and the exe's bundled Python and
pycaw, on a real sound card (tests/exe/README.md): the old functions, and the Endpoint that tells its own changes
from others' (#284). tests/desktop/test_windows_volume.py checks the same module with a fake pycaw; this file
checks it against Windows.
"""
import subprocess
import textwrap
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

    def test_a_first_wait_before_any_volume_read_also_wakes(self):
        self.wait_for_a_change(read_first=False)

    @staticmethod
    def probe():
        done = subprocess.run([str(live.PYTHON), "-X", "utf8", "-B", str(Path(__file__).with_name("volume_probe.py")),
                               str(live.PLAYER)], cwd=str(live.PLAYER), capture_output=True, text=True, timeout=60)
        return done.stdout + done.stderr[-2000:]


# Bundled-Python helpers for the Endpoint tests: `on_owner(work)` creates an Endpoint on a thread of its own, as the
# volume owner will, runs work(endpoint, events) there, closes it and prints the returned dict as JSON (a failure
# as {"error": traceback}). The old functions run on other threads, as keys.py and the worker's requests do.
OWNER = textwrap.dedent("""
    import queue, threading, time, traceback
    from desktop.windows import volume as v

    def on_owner(work):
        out = {}

        def run():
            events = queue.SimpleQueue()
            try:
                endpoint = v.Endpoint(events)
            except Exception:
                out['error'] = traceback.format_exc()
                return
            try:
                out.update(work(endpoint, events))
            except Exception:
                out['error'] = traceback.format_exc()
            finally:
                endpoint.close()
        thread = threading.Thread(target=run, name='volume-owner')
        thread.start()
        thread.join(60)
        print(json.dumps(out))

    def volume_events(events, seconds=3.0):
        # Every ('volume', own, scalar, muted) event that arrives within `seconds`.
        found, deadline = [], time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                item = events.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            if item[0] == 'volume':
                found.append(list(item))
        return found

    def legacy_set(level):
        # set_system_volume on a thread of its own, with the old functions' NULL event context.
        done = []
        thread = threading.Thread(target=lambda: done.append(v.set_system_volume(level)))
        thread.start()
        thread.join(30)
        return done[0] if done else None
""")


@live.ONLY_ON_CI
class WindowsEndpoint(unittest.TestCase):
    """desktop/windows/volume.py Endpoint (#284) against the runner's sound card, through the bundled Python."""

    @classmethod
    def setUpClass(cls):
        live.stop_player()

    def on_owner(self, work):
        result = live.bundled(OWNER + textwrap.dedent(work) + "\non_owner(work)\n", timeout=90)
        if "error" in result:
            self.fail("the Endpoint failed on its owner thread:\n" + result["error"])
        return result

    def test_the_owner_thread_is_a_multithreaded_apartment(self):
        # Both orders: the Endpoint's thread imports comtypes first, or the main thread already did, which made the
        # main thread a single-threaded apartment (#130).
        for first in ("", "import comtypes\n"):
            with self.subTest(main_thread_imported_comtypes=bool(first)):
                result = live.bundled(first + OWNER + textwrap.dedent("""
                    import ctypes

                    def work(endpoint, events):
                        kind, qualifier = ctypes.c_int(), ctypes.c_int()
                        ctypes.oledll.ole32.CoGetApartmentType(ctypes.byref(kind), ctypes.byref(qualifier))
                        return {'apartment': kind.value}
                    on_owner(work)
                    """), timeout=90)
                self.assertNotIn("error", result, result.get("error"))
                self.assertEqual(result["apartment"], 1, "CoGetApartmentType: 1 is APTTYPE_MTA, 0 is APTTYPE_STA")

    def test_an_own_set_comes_back_own_and_an_old_function_set_foreign(self):
        result = self.on_owner("""
            def work(endpoint, events):
                legacy_set(40)
                volume_events(events, 1.0)              # let the change from before settle and drop it
                db, pct, muted = endpoint.read()
                moved = endpoint.compare_and_set(db, db - 3.0)
                again = endpoint.read()
                after_own = volume_events(events)
                legacy_set(60)
                after_legacy = volume_events(events)
                return {'db': db, 'moved': moved, 'again': again, 'after_own': after_own,
                        'after_legacy': after_legacy}
            """)
        moved, db = result["moved"], result["db"]
        self.assertEqual(moved[0], "moved", result)
        # Snapped toward the basis: the card ends between the target and where it was, and says so when read again.
        self.assertTrue(db - 3.0 - 1e-3 <= moved[1] <= db, f"the set ended outside [target, basis]: {result}")
        self.assertEqual(result["again"], moved[1:], f"a read right after the set differs from its result: {result}")
        own = [event for event in result["after_own"] if abs(event[2] * 100 - moved[2]) < 1]
        self.assertTrue(own, f"no change event for the Endpoint's own set: {result}")
        self.assertEqual([event[1] for event in own], [True] * len(own), f"an own set came back foreign: {result}")
        legacy = [event for event in result["after_legacy"] if abs(event[2] - 0.60) < 0.01]
        self.assertTrue(legacy, f"no change event for set_system_volume(60): {result}")
        self.assertEqual([event[1] for event in legacy], [False] * len(legacy),
                         f"a set with the old functions came back own: {result}")

    def test_a_set_from_a_stale_basis_finds_windows_changed_and_sets_nothing(self):
        # A big foreign move, and small ones of one and two points, up and down.
        results = self.on_owner("""
            def work(endpoint, events):
                out = {}
                for foreign in (70, 31, 28):
                    legacy_set(30)
                    before = endpoint.read()
                    legacy_set(foreign)
                    after = endpoint.read()
                    answer = endpoint.compare_and_set(before[0], before[0] + 1.0)
                    out[str(foreign)] = {'before': before, 'after': after, 'answer': answer,
                                         'final': endpoint.read()}
                return out
            """)
        for foreign, result in results.items():
            with self.subTest(foreign=foreign):
                self.assertNotEqual(result["before"][0], result["after"][0], result)
                self.assertEqual(result["answer"], ["changed"] + result["after"], result)
                self.assertEqual(result["final"], result["after"], f"the stale set moved Windows: {result}")

    def test_the_sound_card_range_and_increment(self):
        result = self.on_owner("""
            def work(endpoint, events):
                if endpoint.device_id() is None:
                    return {'device': None, 'last_error': endpoint.last_error}
                took = []
                for _ in range(50):                  # how long one reading of one moment takes on this card
                    t = time.perf_counter()
                    endpoint.read()
                    took.append((time.perf_counter() - t) * 1000)
                took.sort()
                return {'device': endpoint.device_id(), 'range': endpoint.range_db, 'hardware': endpoint.hardware,
                        'steps': list(endpoint._volume.GetVolumeStepInfo()),
                        'browser': endpoint.browser_session_active(),
                        'read_ms': [round(took[len(took) // 2], 3), round(took[-1], 3)]}
            """)
        self.assertTrue(result["device"], f"the Endpoint found no output device on the runner: {result}")
        low, high, increment = result["range"]
        print(f"\nrunner sound card {result['device']}: {low} to {high} dB, increment {increment} dB, "
              f"hardware support mask {result['hardware']}, volume step {result['steps'][0]} of {result['steps'][1]}, "
              f"browser session active: {result['browser']}; one reading takes {result['read_ms'][0]} ms "
              f"(median of 50), at most {result['read_ms'][1]} ms", flush=True)
        self.assertLess(low, high)
        self.assertGreaterEqual(increment, 0)
        self.assertIn(result["browser"], (True, False), "the audio sessions of the device could not be read")


@live.ONLY_ON_CI
class ExeWorker(unittest.TestCase):
    """The exe starts its worker without a window (--no-window --wait), and the worker starts the keys. The test
    then plays the page: it long-polls /api/cmd for the commands the keys send."""

    @classmethod
    def setUpClass(cls):
        live.stop_player()
        before = len(live.keys_log_lines())
        with live.no_install():                          # the worker installs no ffmpeg under the later tests
            started = subprocess.run([str(live.EXE), "--no-window", "--wait", "150"], cwd=str(live.EXE_DIR),
                                     timeout=200)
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
        status, answer = results.get("cmd") or (None, {})
        self.assertEqual((status, answer.get("cmd")), (200, "altx"))
        # The worker adds when it got the command, and a keys.py that knows the press time sends it (issue #445).
        self.assertIsInstance(answer.get("got"), int)


if __name__ == "__main__":
    unittest.main()
