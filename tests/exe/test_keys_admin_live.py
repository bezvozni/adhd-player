"""The player keys while the active window belongs to a program started as administrator (#260, docs/adr/0008).

The keys run without administrator rights, as on the listener's PC. Windows keeps the keyboard away from such a
program while an administrator's window is active, unless the listener turned the helper on (AdminKeys.cs). The
ordinary window is the control: same keys, same presses.
"""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from tests.exe import live

HELPER = Path(os.environ.get("ProgramFiles", "")) / "ADHD Player keys" / "ADHDPlayerKeys.exe"
PROBE = Path(__file__).resolve().parent / "key_state_probe.py"
NEW = {"ok": True, "volume": "owner", "said": "raised"}    # a worker whose volume module leads (#285)


def admin_keys(action):
    """What the tray menu item runs after the consent window (the runner is an administrator already)."""
    sid = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True)
    return subprocess.run([str(live.EXE), "--admin-keys", action, sid.stdout.strip().split(",")[-1].strip('"')],
                          timeout=60).returncode


def helper_pid():
    out = subprocess.run(["tasklist", "/fi", "imagename eq ADHDPlayerKeys.exe", "/fo", "csv", "/nh"],
                         capture_output=True, text=True).stdout
    return int(out.split('","')[1]) if "ADHDPlayerKeys" in out else None


def loaded_libraries(exe):
    """The libraries an exe names in its import table; ["<.net>"] for a .NET program."""
    data = exe.read_bytes()
    def number(at, size=4):
        return int.from_bytes(data[at:at + size], "little")
    pe = number(0x3C)
    optional = pe + 24
    sections = optional + number(pe + 20, 2)
    def offset(address):
        for s in range(sections, sections + 40 * number(pe + 6, 2), 40):
            if number(s + 12) <= address < number(s + 12) + max(number(s + 8), number(s + 16)):
                return address - number(s + 12) + number(s + 20)
        raise ValueError(hex(address))
    directories = optional + 112                        # 64-bit
    if number(directories + 14 * 8):
        return ["<.net>"]
    names, entry = [], offset(number(directories + 8))
    while number(entry + 12):
        at = offset(number(entry + 12))
        names.append(data[at:data.index(b"\0", at)].decode().lower())
        entry += 20
    return sorted(names)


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

    def answer_as_new(self):
        """The stand-in answers as a worker whose volume module leads, so a hold does not move the Windows volume."""
        self.worker.clear()
        self.worker.answer = NEW
        self.addCleanup(setattr, self.worker, "answer", {})

    def hold_stopped(self, last):
        """The stand-in's bodies after a hold that had to stop by itself, and how long after `last` it stopped."""
        bodies = list(self.worker.bodies)
        cancels = [at for at, body in bodies if body.get("cmd") == "volcancel"]
        self.assertTrue(any(body.get("cmd") == "voldown" for _, body in bodies), "the hold did not start")
        self.assertEqual(len(cancels), 1, bodies)
        self.assertEqual(bodies[-1][1].get("cmd"), "volcancel", "a command came after the hold stopped")
        self.assertNotIn("volup", [body.get("cmd") for _, body in bodies])
        return cancels[0] - last


def readings(path):
    """The probe's complete lines so far, each the set of codes it saw held."""
    try:
        text = path.read_text(encoding="ascii")
    except OSError:
        return []
    return [set(line.split()) for line in text.split("\n")[:-1]]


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
        time.sleep(0.5)
        self.keyboard.tap("RCTRL")                      # the helper is there and hands over
        self.assertEqual(self.sent(), ["altx"])

    def test_both_keys_held_over_an_administrator_window_assign_nothing(self):
        self.over("administrator window", True)
        self.keyboard.down("LCTRL", "RCTRL")
        self.keyboard.repeat("RCTRL", 1.9)              # as a keyboard does: only the key pressed last repeats
        self.keyboard.up("LCTRL", "RCTRL")
        time.sleep(0.3)
        self.over("ordinary window", False)
        self.keyboard.tap("F13")
        self.keyboard.tap("F14")
        self.keyboard.tap("RCTRL")
        self.assertEqual(self.sent(), ["altx"])
        self.assertFalse(live.hotkeys_file().exists())

    def ordinary_reader(self, seconds, *codes):
        """An ordinary program that reads `codes` (hex) through GetAsyncKeyState every 10 ms for `seconds`, as keys.py
        does, once it has begun to read. The file it writes its readings to."""
        # In a folder that the ordinary keys.py writes its log to; a new file each time, also on a retry.
        out = live.PLAYER / "cache" / f"key-state-{time.monotonic_ns()}.txt"
        probe = live.OrdinaryProcess([sys.executable, "-B", str(PROBE), str(out), str(seconds), *codes], PROBE.parent)
        self.addCleanup(lambda: out.exists() and out.unlink())
        self.addCleanup(live.stop, probe)
        self.assertEqual(live.integrity(probe.pid), live.ORDINARY)
        self.assertTrue(live.wait_until(lambda: readings(out), 10), "the probe read nothing")
        return out, probe

    def read_by_an_ordinary_program(self, title, administrator):
        """Mouse button 4 held, then left Ctrl, over a window of either kind, for 0.35 s (no hold starts); meanwhile an
        ordinary program reads both through GetAsyncKeyState, as keys.py does. (Ctrl seen, button seen, readings)."""
        self.over(title, administrator)
        out, probe = self.ordinary_reader(8, "a2", "05")
        try:
            self.keyboard.button_down("X1")
            time.sleep(0.05)
            self.keyboard.down("LCTRL")
            time.sleep(0.15)
            start = len(readings(out))
            time.sleep(0.15)
            during = readings(out)[start:]
        finally:
            self.keyboard.up("LCTRL")
            time.sleep(0.05)
            self.keyboard.button_up("X1")
        live.stop(probe)
        self.assertTrue(during, "the probe read nothing while the keys were held")
        return (sum("a2" in held for held in during) * 2 > len(during),
                sum("05" in held for held in during) * 2 > len(during), len(during))

    def test_what_an_ordinary_program_reads_of_the_keyboard_over_an_administrator_window(self):
        """Nobody knew: does GetAsyncKeyState in an ordinary program see a held key and a held mouse button while an
        administrator window is in front? Where it sees the key, a handed key whose release is lost is caught two ticks
        after it went up; where it does not, the 1.1 s repeat rule catches it. Where it sees the button, Ctrl pressed
        with it held is a shortcut there too; where not, that Ctrl is a tap that raises (dev/SPEC.md section 10). The
        answers go to the run's log, and the keys must be right in either case."""
        ctrl, button, count = self.read_by_an_ordinary_program("ordinary window", False)
        self.assertEqual((ctrl, button), (True, True), f"what keys.py relies on over an ordinary window ({count} readings)")
        self.assertEqual(self.sent(0), [], "Ctrl pressed with a mouse button held raised over an ordinary window")
        ctrl, button, count = self.read_by_an_ordinary_program("administrator window", True)
        print(f"GetAsyncKeyState in an ordinary program while an administrator window is in front: left Ctrl held "
              f"{'SEEN' if ctrl else 'NOT SEEN'}, mouse button 4 held {'SEEN' if button else 'NOT SEEN'} "
              f"({count} readings)", flush=True)
        if button:
            self.assertEqual(self.sent(0), [], "the button was seen, yet Ctrl pressed with it held raised")
        else:
            self.assertEqual(self.sent(1), ["volup"], "the button was not seen: Ctrl alone is a tap that raises")

    def test_a_hold_over_an_administrator_window_stops_when_its_repeats_stop(self):
        """A real keyboard repeats a held key, and the helper hands the repeats over. Here they stop while the key
        stays down for 2 s, as when the keyboard repeats slowly or a secure desktop took the release. Where the keys
        cannot read the keyboard over that window, they forget the key 1.1 s after the last repeat and stop the hold;
        where they can, the keyboard shows it held, and the hold lasts until the release. An ordinary program reads
        left Ctrl during this very hold to tell which. Either way the release raises nothing."""
        self.over("administrator window", True)
        out, probe = self.ordinary_reader(15, "a2")
        self.answer_as_new()
        self.keyboard.down("LCTRL")
        start = len(readings(out))
        self.keyboard.repeat("LCTRL", 1.0)
        last = time.monotonic()
        during = readings(out)[start:]
        time.sleep(2.0)                                 # still down, but no more repeats
        self.keyboard.up("LCTRL")
        let_go = time.monotonic() - last
        time.sleep(0.5)
        live.stop(probe)
        self.assertTrue(during, "the probe read nothing while left Ctrl was held")
        seen = sum("a2" in held for held in during) * 2 > len(during)
        stopped = self.hold_stopped(last)
        print(f"a hold over an administrator window whose repeats stopped, left Ctrl held "
              f"{'SEEN' if seen else 'NOT SEEN'} by an ordinary program ({len(during)} readings): the hold stopped "
              f"{stopped:.2f} s after the last repeat, the key was let go {let_go:.2f} s after it", flush=True)
        if seen:
            self.assertTrue(let_go - 0.1 <= stopped <= let_go + 0.5,
                            f"the keyboard showed the key held, yet the hold stopped {stopped:.2f} s after the last "
                            f"repeat, not at the release {let_go:.2f} s after it")
        else:
            self.assertTrue(0.9 <= stopped <= 1.6, f"the hold stopped {stopped:.2f} s after the last repeat, not 1.1 s")

    def test_a_hold_over_an_administrator_window_stops_when_the_helper_ends(self):
        """The helper ends mid-hold and the key is let go: nobody hands the release over. Where the keys can read the
        keyboard there, they see it up within two ticks; where not, the 1.1 s repeat rule stops the hold."""
        self.over("administrator window", True)
        self.answer_as_new()
        self.keyboard.down("LCTRL")
        self.keyboard.repeat("LCTRL", 1.0)
        last = time.monotonic()
        subprocess.run(["taskkill", "/f", "/im", "ADHDPlayerKeys.exe"], capture_output=True)
        self.keyboard.up("LCTRL")
        let_go = time.monotonic()
        time.sleep(2.0)
        stopped = self.hold_stopped(last)
        print(f"the helper ended and the key was let go {let_go - last:.2f} s after its last repeat: the hold stopped "
              f"{stopped:.2f} s after it", flush=True)
        self.assertTrue(stopped <= 1.6, f"the hold stopped {stopped:.2f} s after the last repeat")
        # As it was for the next test: the keys start the helper again (within 15 s, HelperStart).
        self.assertTrue(live.wait_until(helper_pid, 30, 0.5), "the keys did not start the helper again")
        time.sleep(1)

    def test_the_helper_loads_only_windows_own_libraries(self):
        """.NET and Python load what environment variables name, and any ordinary program can set those: a way to
        administrator rights without a consent window."""
        self.assertEqual(loaded_libraries(live.EXE), ["<.net>"])       # the reader can tell
        self.assertEqual(loaded_libraries(HELPER), ["advapi32.dll", "kernel32.dll", "user32.dll"])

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
