"""The player's global keys on Windows, without AutoHotkey (The owner 2026-12-08).

Keys only LISTEN: they are read through Windows Raw Input, which never blocks or swallows a key, so the keys still
do their usual job in any app while they also control the player. Since 2026-12-08: left Ctrl = volume, right Ctrl =
next track; a key counts only when tapped alone, so Ctrl+C and the like never
touch the player. Raw Input has no hook timeout either, so Windows cannot silently drop the keys the way it drops a slow keyboard hook.

  volume key (left Ctrl)   tap -> louder by a third of what is left up to the listener's level ("volup"; the player
                           page does it, so the raise flows like one by hand, dev/volume-flow.md); hold 300 ms -> Windows volume goes
                           down 2 points every 75 ms
  skip key (right Ctrl)    tap -> next track at once ("altx"); tap again quickly -> the player restores the previous one
                           30% on; hold 600 ms -> pause / resume ("pausetoggle")
  both keys together       the player window shows at once (to look); a countdown with a bar shows when reassigning
                           starts (1.5 s); then press the new volume key and the new next-track key in turn: the window
                           hides again and the new keys work at once (Esc cancels). Only two keys, no separate pause key.

The player page moves the Windows volume and its own gain together, so the key never fights the volume flow.
Keys are saved per Windows user in state/hotkeys/<domain>_<user>_two-keys.txt as "volume,skip" virtual-key codes,
the same file the AutoHotkey script used;
a change to that file applies within two seconds, without a restart. Run by the worker: pythonw keys.py (one copy per session; a second exits).
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PLAYER = "http://127.0.0.1:8791"
DEFAULTS = (0xA2, 0xA3)                # left Ctrl, right Ctrl
ASSIGN_AFTER_MS, SHOW_AFTER_MS, PAUSE_HOLD_MS = 1500, 0, 600
LOWER_AFTER_MS, LOWER_EVERY_MS, LOWER_STEP = 300, 75, 2
ESC = 0x1B
OTHER_KEY = 0xFF                       # "some other key", when only that much is known
# While a program started as administrator is active, Windows gives this one no keys. When the listener has turned it on
# (docs/adr/0008), a helper with administrator rights hands over the two player keys; keys.py starts it.
HELPER = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ADHD Player keys" / "ADHDPlayerKeys.exe"
HELPER_TASK, HELPER_TITLE = "ADHD Player keys", "ADHD Player keys helper"
HELPER_EVERY_MS, HELPER_REST_MS = 15000, 3600000


def settings_path():
    return ROOT / "state" / "hotkeys" / f"{os.environ.get('USERDOMAIN', '')}_{os.environ.get('USERNAME', '')}_two-keys.txt"


def load_keys(path):
    """(volume, skip) from the file; a third value (the old separate pause key) is ignored."""
    vol, skip = DEFAULTS
    try:
        parts = [int(p) for p in path.read_text(encoding="utf-8-sig").strip().split(",")]
    except (OSError, ValueError):
        return vol, skip
    if len(parts) >= 2 and parts[0] > 0 and parts[1] > 0 and parts[0] != parts[1]:
        vol, skip = parts[0], parts[1]
    return vol, skip


def sided(vk, make_code, flags):
    """Raw Input reports Ctrl, Alt and Shift without their side; tell left from right (E0 prefix / scan code)."""
    if vk == 0x11:
        return 0xA3 if flags & 2 else 0xA2
    if vk == 0x12:
        return 0xA5 if flags & 2 else 0xA4
    if vk == 0x10:
        return 0xA1 if make_code == 0x36 else 0xA0
    return vk


def file_stamp(path):
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def save_keys(path, keys):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(",".join(str(k) for k in keys), encoding="utf-8")


class KeysFile:
    """The keys file as the keys last read or wrote it. Another program (or the listener) may change it at any time;
    `changed()` says so until the keys `load()` it. Our own `save()` is not a change, and a change seen while the
    keys cannot apply it (a key held, a reassign open) stays a change until they can (#128)."""

    def __init__(self, path):
        self.path = path
        self.stamp = file_stamp(path)

    def changed(self):
        return file_stamp(self.path) != self.stamp

    def load(self):
        self.stamp = file_stamp(self.path)
        return load_keys(self.path)

    def save(self, keys):
        save_keys(self.path, keys)
        self.stamp = file_stamp(self.path)


def reload_if_changed(keys, keys_file, log=lambda line: None):
    """Take the keys from the file when it changed, unless a key is held or a reassign is open: then the change
    waits for the next call (#128). True when the keys were reloaded."""
    if not keys_file.changed() or keys.assigning or keys.down:
        return False
    keys.vol, keys.skip = keys_file.load()
    log(f"keys reloaded: volume {keys.vol:#04x}, skip {keys.skip:#04x}")
    return True


def handed_over(keys, vk, up, now):
    """A key event from the administrator helper: one of the player keys, or 0 for "another key went down"."""
    if up:
        keys.key_up(vk, now)
    elif keys.assigning:                   # new keys are taken only from a press this process heard itself
        return
    elif vk in (keys.vol, keys.skip):
        keys.key_down(vk, now, handed=True)
    else:                                  # never kept as held: its release is not reported
        keys.key_down(OTHER_KEY, now)
        keys.key_up(OTHER_KEY, now)


class HelperStart:
    """When to start the administrator helper: it is turned on and not running. One that does not come up (its task was
    deleted, or belongs to another Windows user) is tried ever more rarely, up to once an hour."""

    def __init__(self):
        self.next, self.wait = 0, HELPER_EVERY_MS

    def due(self, now, installed, running):
        if now < self.next:
            return False
        start = installed() and not running()
        self.next = now + (self.wait if start else HELPER_EVERY_MS)
        self.wait = min(self.wait * 2, HELPER_REST_MS) if start else HELPER_EVERY_MS
        return start


class Keys:
    """The key logic alone, driven by key events and a clock, so it can be tested anywhere. It calls
    send(cmd), volume() / set_volume(level), show(text, fraction) / hide(), save(keys), peek() / unpeek() (show the
    player window for a moment / put it back as it was)."""

    def __init__(self, keys, *, send, volume, set_volume, show, hide, save, indicator=lambda: None,
                 peek=lambda: None, unpeek=lambda: None):
        self.vol, self.skip = keys
        self.send, self.volume, self.set_volume = send, volume, set_volume
        self.show, self.hide, self.save, self.indicator = show, hide, save, indicator
        self.peek, self.unpeek = peek, unpeek
        self.down, self.tap, self.down_at = set(), set(), {}
        self.holding, self.hold_at = False, 0
        self.lowering, self.last_lower = False, 0
        self.paused_by_hold = False
        self.assigning, self.assigned = False, []
        self.handed = set()                     # presses from the administrator helper, until both keys are up

    def key_down(self, vk, now, handed=False):
        if vk in self.down:                     # auto-repeat while held
            return
        self.down.add(vk)
        if handed:
            self.handed.add(vk)
        if self.assigning:
            return self._assign(vk)
        if vk not in (self.vol, self.skip):
            # Another key while a player key is down: a shortcut such as Ctrl+C, not a tap for the player.
            self.tap.clear()
            return
        self.down_at[vk] = now
        other = self.skip if vk == self.vol else self.vol
        if other in self.down:
            self._stop_lowering()
            if not self.holding:
                self.holding, self.hold_at = True, now
                self.peek()
                self._countdown(0)
            self.tap.discard(vk)
            self.tap.discard(other)
        else:
            self.tap.add(vk)

    def key_up(self, vk, now):
        self.down.discard(vk)
        if not self.down & {self.vol, self.skip}:
            self.handed.clear()
        if self.assigning or vk not in (self.vol, self.skip):
            return
        if vk == self.vol and self.lowering:
            return self._stop_lowering()
        if vk == self.skip and self.paused_by_hold:
            self.paused_by_hold = False
            self.tap.discard(vk)
            return self.hide()
        other = self.skip if vk == self.vol else self.vol
        if self.holding:
            if other not in self.down:          # let go before the countdown ended: nothing changes
                self._cancel_hold()
            return
        if vk in self.tap:
            self.tap.discard(vk)
            if other not in self.down:
                self._fire(vk, now)

    def tick(self, now):
        """Every ~30 ms: hold-to-lower, hold-to-pause and the reassign countdown."""
        if self.assigning:
            return
        if self._lower(now):
            return
        if (not self.holding and self.skip in self.down and self.skip in self.tap and self.vol not in self.down
                and now - self.down_at.get(self.skip, now) >= PAUSE_HOLD_MS):
            self.tap.discard(self.skip)
            self.paused_by_hold = True
            self.send("pausetoggle")
            self.show("Пауза / продолжить", 1)
            return
        if not self.holding:
            return
        elapsed = now - self.hold_at
        if self.handed:
            # Over an administrator window the new keys could not be heard: whatever is typed later in an ordinary
            # window would become the player keys.
            return self.show("Новые клавиши: сначала щёлкни по обычному окну", 0)
        if elapsed >= ASSIGN_AFTER_MS:
            self._start_assign()
        elif elapsed >= SHOW_AFTER_MS:
            self._countdown(elapsed)

    def _countdown(self, elapsed):
        fraction = min(1.0, elapsed / ASSIGN_AFTER_MS)
        filled = int(round(fraction * 12))
        left = max(0, ASSIGN_AFTER_MS - elapsed) / 1000
        self.show(f"Переназначение через {left:.2f} с  " + "█" * filled + "░" * (12 - filled), fraction)

    # ---- actions ----

    def _fire(self, vk, now=0):
        if vk == self.skip:
            return self.send("altx")
        self.send("volup")                      # the page: +1/3 of what is left, flowing like a raise by hand
        self.indicator()

    def _lower(self, now):
        if self.holding or self.vol not in self.down or self.skip in self.down:
            return False
        if not self.lowering:
            if self.vol not in self.tap or now - self.down_at.get(self.vol, now) < LOWER_AFTER_MS:
                return False
            self.lowering, self.last_lower = True, 0
            self.tap.discard(self.vol)          # the release is not a tap
            self.show("Тише", 0)
        if now - self.last_lower >= LOWER_EVERY_MS:
            self.last_lower = now
            vol = self.volume()
            if vol:
                self.set_volume(max(0, vol - LOWER_STEP))
        return True

    def _stop_lowering(self):
        if self.lowering:
            self.lowering = False
            self.hide()

    def _cancel_hold(self):
        self.holding, self.hold_at = False, 0
        self.hide()
        self.unpeek()

    def _start_assign(self):
        self.holding = False
        self.assigning, self.assigned = True, []
        self.tap.clear()
        self.show("Нажми новую клавишу громкости (Esc — отмена)", 1)

    def _assign(self, vk):
        if vk == ESC:
            return self._end_assign()
        if vk in self.assigned:
            return
        self.assigned.append(vk)
        if len(self.assigned) == 1:
            return self.show("Теперь клавишу «следующий трек»", 1)
        self.vol, self.skip = self.assigned
        self.save(tuple(self.assigned))
        self._end_assign()

    def _end_assign(self):
        # The keys still held stay in `down`, so their auto-repeat is not taken for a fresh press.
        self.assigning, self.assigned = False, []
        self.tap.clear()
        self.hide()
        self.unpeek()

def send_command(cmd):
    def post():
        try:
            request = urllib.request.Request(PLAYER + "/api/cmd", data=json.dumps({"cmd": cmd}).encode(),
                                             headers={"Content-Type": "application/json"})
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=1).read()
        except OSError:
            pass
    threading.Thread(target=post, daemon=True).start()


def log(line):
    try:
        with open(ROOT / "cache" / "keys.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except OSError:
        pass


def run():  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes
    sys.path.insert(0, str(ROOT))
    from desktop.windows.volume import set_system_volume, system_volume

    user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    mutex = kernel32.CreateMutexW(None, False, "Local\\ADHDPlayerKeys")
    if ctypes.get_last_error() == 183:          # ERROR_ALREADY_EXISTS: keys already run in this session
        return
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID]
    user32.GetRawInputData.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID, ctypes.POINTER(wintypes.UINT),
                                       wintypes.UINT]

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    class RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT), ("dwFlags", wintypes.DWORD),
                    ("hwndTarget", wintypes.HWND)]

    class RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD), ("hDevice", wintypes.HANDLE),
                    ("wParam", wintypes.WPARAM)]

    class RAWKEYBOARD(ctypes.Structure):
        _fields_ = [("MakeCode", wintypes.USHORT), ("Flags", wintypes.USHORT), ("Reserved", wintypes.USHORT),
                    ("VKey", wintypes.USHORT), ("Message", wintypes.UINT), ("ExtraInformation", wintypes.ULONG)]

    class RAWINPUT(ctypes.Structure):
        _fields_ = [("header", RAWINPUTHEADER), ("keyboard", RAWKEYBOARD)]

    WM_INPUT, WM_TIMER, WM_SETTEXT = 0x00FF, 0x0113, 0x000C
    hinstance = kernel32.GetModuleHandleW(None)

    # A small always-on-top label in the top-right corner (hold timer, "Quieter", assignment prompts).
    overlay = user32.CreateWindowExW(0x08 | 0x80 | 0x08000000 | 0x20, "STATIC", "", 0x80000000 | 0x1 | 0x200,
                                     user32.GetSystemMetrics(0) - 460, 24, 420, 34, None, None, hinstance, None)

    def show(text, fraction):
        user32.SetWindowTextW(overlay, text)
        user32.ShowWindow(overlay, 4)          # SW_SHOWNOACTIVATE

    def hide():
        user32.ShowWindow(overlay, 0)

    def indicator():
        # Volume up then down: Windows shows its volume indicator; net change 0 (as the AutoHotkey script did).
        for vk in (0xAF, 0xAE):
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, 2, 0)

    kernel32.OpenEventW.restype = ctypes.c_void_p
    kernel32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.SetEvent.argtypes = kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)

    def signal(name):
        # The exe waits on these named events: show the player window for a look, then put it back as it was.
        handle = kernel32.OpenEventW(0x0002, False, name)    # EVENT_MODIFY_STATE
        if handle:
            kernel32.SetEvent(handle)
            kernel32.CloseHandle(handle)

    keys_file = KeysFile(settings_path())
    keys = Keys(keys_file.load(), send=send_command, volume=system_volume, set_volume=set_system_volume,
                show=show, hide=hide, save=keys_file.save, indicator=indicator,
                peek=lambda: signal("Local\\ADHDPlayerPeek"), unpeek=lambda: signal("Local\\ADHDPlayerUnpeek"))
    log(f"keys started: volume {keys.vol:#04x}, skip {keys.skip:#04x}")
    watch = {"next": 0, "told": None}
    helper_start = HelperStart()

    user32.FindWindowW.restype = wintypes.HWND
    user32.SetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE]
    handed = user32.RegisterWindowMessageW("ADHDPlayerKeyEvent")

    def helper(hwnd, now):
        """Tell the administrator helper which keys are the player's, and start it when it is turned on and not there."""
        if watch["told"] != (keys.vol, keys.skip):
            watch["told"] = (keys.vol, keys.skip)
            user32.SetPropW(hwnd, "ADHDPlayerVolumeKey", keys.vol)
            user32.SetPropW(hwnd, "ADHDPlayerSkipKey", keys.skip)
        if helper_start.due(now, HELPER.is_file, lambda: user32.FindWindowW(None, HELPER_TITLE)):
            log("starting the administrator helper")
            schtasks = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "schtasks.exe"
            subprocess.Popen([str(schtasks), "/Run", "/TN", HELPER_TASK], creationflags=0x08000000)   # no console

    own = {0xAF, 0xAE}                         # our own indicator taps are not the listener's keys
    buffer = ctypes.create_string_buffer(256)

    def wndproc(hwnd, msg, wparam, lparam):
        try:
            if msg == WM_INPUT:
                size = wintypes.UINT(len(buffer))
                if user32.GetRawInputData(lparam, 0x10000003, buffer, ctypes.byref(size),
                                          ctypes.sizeof(RAWINPUTHEADER)) > 0:
                    raw = RAWINPUT.from_buffer_copy(buffer.raw[:ctypes.sizeof(RAWINPUT)])
                    if raw.header.dwType == 1 and raw.keyboard.VKey not in own and raw.keyboard.VKey < 0xFF:
                        now = time.monotonic() * 1000
                        vk = sided(raw.keyboard.VKey, raw.keyboard.MakeCode, raw.keyboard.Flags)
                        if raw.keyboard.Flags & 1:   # RI_KEY_BREAK
                            keys.key_up(vk, now)
                        else:
                            keys.key_down(vk, now)
            elif msg == handed:
                handed_over(keys, wparam, bool(lparam), time.monotonic() * 1000)
            elif msg == WM_TIMER:
                now = time.monotonic() * 1000
                keys.tick(now)
                helper(hwnd, now)
                if now >= watch["next"]:
                    watch["next"] = now + 2000
                    reload_if_changed(keys, keys_file, log)
        except Exception as error:   # one bad event must never end the keys
            log(f"error {type(error).__name__}: {error}")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    proc = WNDPROC(wndproc)
    cls = WNDCLASSW(lpfnWndProc=proc, hInstance=hinstance, lpszClassName="ADHDPlayerKeys")
    user32.RegisterClassW(ctypes.byref(cls))
    hwnd = user32.CreateWindowExW(0, "ADHDPlayerKeys", "ADHD Player keys", 0, 0, 0, 0, 0, None, None, hinstance, None)
    device = RAWINPUTDEVICE(1, 6, 0x00000100, hwnd)      # generic desktop / keyboard, RIDEV_INPUTSINK
    if not user32.RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(RAWINPUTDEVICE)):
        log(f"RegisterRawInputDevices failed {ctypes.get_last_error()}")
        return
    user32.SetTimer(hwnd, 1, 30, None)
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    log("keys stopped")
    kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    try:
        run()
    except Exception as error:  # pragma: no cover
        log(f"fatal {type(error).__name__}: {error}")
        raise
