"""Helpers for the live tests of the exe (tests/exe/README.md, ADR-0007).

The live tests drive the real thing on a Windows desktop: the unpacked ADHDPlayer.exe, its bundled Python, the
player keys listening through Raw Input, and the Windows volume of a sound card. They press global keys and move the
Windows volume, so they run only on a CI Windows runner (`ONLY_ON_CI`), never on a PC where somebody listens.

Everything Windows-only is imported inside functions: on Linux this module imports, and the tests are skipped.
"""
import contextlib
import functools
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ON_CI_WINDOWS = (sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
                 and os.environ.get("ADHD_EXE_LIVE") == "1")
ONLY_ON_CI = unittest.skipUnless(
    ON_CI_WINDOWS, "presses global keys and moves the Windows volume: only on a CI Windows runner with "
                   "ADHD_EXE_LIVE=1 (tests/exe/README.md, ADR-0007)")


# ---- known findings ---------------------------------------------------------------------------------------------

class NotTheKnownFailure(Exception):
    """A case marked `known` failed in some other way than its rule: a precondition, the harness or the runner. An
    error, never a known finding."""


class MarkedButPassed(AssertionError):
    """A case marked `known` passed: the change of its issue has landed, or the case can pass by chance. Either way
    the mark has to go."""


def known(issue, rule):
    """Marks a case whose rule today's code is known to break, until the change of `issue` fixes it (tests/exe/
    README.md, "Findings"). Only an AssertionError whose message contains `rule` is the known failure: unittest
    counts it as an expected failure, and tests/exe/run.py as a known finding. Anything else the case raises (a
    precondition, a timeout, the harness) is an error, and a pass is a failure that says to remove the mark.

    unittest's own expectedFailure swallows whatever the case raises, so the case body runs here: the rule failure is
    raised on for unittest to count, while any other outcome is raised from a cleanup, which runs outside the
    expected-failure scope (after tearDown)."""
    def mark(method):
        @functools.wraps(method)
        def case(self, *args, **kwargs):
            try:
                method(self, *args, **kwargs)
            except unittest.SkipTest:
                raise
            except AssertionError as error:
                if rule in str(error):
                    raise
                broken = error
            except Exception as error:
                broken = error
            else:
                broken = None
            name = self.id().rsplit(".", 1)[-1]
            if broken is None:
                def report():
                    raise MarkedButPassed(f"{name} passed although it is marked as known for #{issue} ({rule!r}): "
                                          "remove the mark if that change has landed; otherwise the case can pass by "
                                          "chance and needs a fix")
            else:
                def report():
                    raise NotTheKnownFailure(f"{name} is marked as known for #{issue} ({rule!r}) but failed otherwise: "
                                             f"{type(broken).__name__}: {str(broken).splitlines()[0] if str(broken) else ''}"
                                             ) from broken
            self.addCleanup(report)
        case.__unittest_expecting_failure__ = True
        case.known = (issue, rule)
        return case
    return mark


EXE_DIR = Path(os.environ.get("ADHD_EXE_DIR") or ".").resolve()
EXE = EXE_DIR / "ADHDPlayer.exe"
PLAYER = EXE_DIR / "player"
PYTHON = PLAYER / "runtime" / "python" / "python.exe"
PYTHONW = PLAYER / "runtime" / "python" / "pythonw.exe"
KEYS_SCRIPT = PLAYER / "desktop" / "windows" / "hotkeys" / "keys.py"
KEYS_LOG = PLAYER / "cache" / "keys.log"
PORT = 8791
URL = f"http://127.0.0.1:{PORT}"


def wait_until(check, timeout, every=0.05):
    """The first truthy value of check() within `timeout` seconds, or the last value."""
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(every)


def hotkeys_file():
    """Where keys.py keeps the two keys (keys.settings_path(), computed the same way)."""
    name = f"{os.environ.get('USERDOMAIN', '')}_{os.environ.get('USERNAME', '')}_two-keys.txt"
    return PLAYER / "state" / "hotkeys" / name


# ---- keys -----------------------------------------------------------------------------------------------------

# Virtual-key code, scan code and whether Windows sends the key with the E0 (extended) prefix. Right Ctrl is the
# extended Ctrl; keys.py tells the two Ctrls apart by that prefix.
KEYS = {
    "LCTRL": (0xA2, 0x1D, False),
    "RCTRL": (0xA3, 0x1D, True),
    "ESC": (0x1B, 0x01, False),
    "F13": (0x7C, 0x64, False),   # keys that type nothing and that no program on the runner uses
    "F14": (0x7D, 0x65, False),
}
# Mouse buttons: MOUSEEVENTF_ flags for down and up, and mouseData. The fourth button ("back" in a browser) does
# nothing much wherever the pointer is on the runner's desktop.
BUTTONS = {"X1": (0x0080, 0x0100, 0x0001)}


class Keyboard:
    """Presses keys system-wide with SendInput, as a keyboard would: Raw Input sees them in every process. Turns the
    mouse wheel and presses mouse buttons the same way."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class MOUSEINPUT(ctypes.Structure):     # the largest member: it sets the size of the union
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class UNION(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", UNION)]

        self._ctypes, self._INPUT, self._KEYBDINPUT, self._UNION = ctypes, INPUT, KEYBDINPUT, UNION
        self._MOUSEINPUT = MOUSEINPUT
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        self._user32.SendInput.restype = wintypes.UINT
        self.held, self.buttons = set(), set()

    def _send(self, name, up):
        vk, scan, extended = KEYS[name]
        flags = (0x0001 if extended else 0) | (0x0002 if up else 0)     # KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP
        self._input(name, self._INPUT(type=1, u=self._UNION(ki=self._KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags))))

    def _input(self, name, event):
        if self._user32.SendInput(1, self._ctypes.byref(event), self._ctypes.sizeof(self._INPUT)) != 1:
            raise OSError(f"SendInput refused {name} (error {self._ctypes.get_last_error()})")

    def wheel(self):
        """One notch of the mouse wheel (MOUSEEVENTF_WHEEL, WHEEL_DELTA away from the listener)."""
        self._input("the wheel", self._INPUT(type=0, u=self._UNION(mi=self._MOUSEINPUT(mouseData=120, dwFlags=0x0800))))

    def _button(self, name, up):
        down_flag, up_flag, data = BUTTONS[name]
        self._input(f"mouse button {name}", self._INPUT(type=0, u=self._UNION(
            mi=self._MOUSEINPUT(mouseData=data, dwFlags=up_flag if up else down_flag))))

    def button_down(self, name="X1"):
        """A mouse button goes down and stays down until button_up() or release_all()."""
        self._button(name, up=False)
        self.buttons.add(name)

    def button_up(self, name="X1"):
        self._button(name, up=True)
        self.buttons.discard(name)

    def down(self, *names):
        for name in names:
            self._send(name, up=False)
            self.held.add(name)

    def up(self, *names):
        for name in names:
            self._send(name, up=True)
            self.held.discard(name)

    def tap(self, name, hold=0.06):
        self.down(name)
        time.sleep(hold)
        self.up(name)

    def repeat(self, name, seconds, delay=0.5, every=0.033):
        """Keep a held key repeating as a real keyboard does, for `seconds`: SendInput keys do not repeat by
        themselves. The first repeat comes after `delay`, then one every `every` s."""
        end = time.monotonic() + seconds
        time.sleep(min(delay, seconds))
        while time.monotonic() < end:
            self._send(name, up=False)
            time.sleep(every)

    def release_all(self):
        for name in list(self.held):
            self.up(name)
        for name in list(self.buttons):
            self.button_up(name)


def keys_log_lines():
    try:
        return KEYS_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def window_texts(pid):
    """The texts of the visible top-level windows of a process: for the keys, the corner label while it shows."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    found = []
    PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (PROC, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.SendMessageTimeoutW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                           wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))

    def each(window, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(window):
            text, result = ctypes.create_unicode_buffer(200), ctypes.c_size_t()
            # WM_GETTEXT, which Windows carries across processes; SMTO_ABORTIFHUNG, at most 500 ms
            user32.SendMessageTimeoutW(window, 0x000D, 200, ctypes.cast(text, ctypes.c_void_p).value, 0x0002, 500,
                                       ctypes.byref(result))
            found.append(text.value)
        return True

    user32.EnumWindows(PROC(each), 0)
    return found


def start_keys(timeout=15, ordinary=False):
    """Start the player keys the way the worker does (pythonw keys.py from the player folder) and wait until they
    log that they listen. Returns the process. `ordinary`: without administrator rights, as on the listener's PC."""
    KEYS_LOG.parent.mkdir(parents=True, exist_ok=True)     # keys.py makes it too (#340); an older one logged nothing
    before = len(keys_log_lines())
    args = [str(PYTHONW), "-X", "utf8", "-B", str(KEYS_SCRIPT)]
    process = OrdinaryProcess(args, PLAYER) if ordinary else subprocess.Popen(args, cwd=str(PLAYER))
    started = wait_until(lambda: any("keys started" in line for line in keys_log_lines()[before:]), timeout)
    if not started:
        process.kill()
        raise AssertionError("keys.py did not log 'keys started' within %d s. keys.log:\n%s"
                             % (timeout, "\n".join(keys_log_lines()[-20:])))
    return process


# ---- ordinary and administrator processes -------------------------------------------------------------------

ORDINARY, ADMINISTRATOR = 0x2000, 0x3000      # integrity levels: medium and high


def _advapi():
    import ctypes
    from ctypes import wintypes
    kernel32, advapi32 = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    advapi32.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD))
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthorityCount.argtypes = (ctypes.c_void_p,)
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
    advapi32.GetSidSubAuthority.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    return ctypes, wintypes, kernel32, advapi32


def integrity(pid):
    """The integrity level of a process: ORDINARY, ADMINISTRATOR, or another number."""
    ctypes, wintypes, kernel32, advapi32 = _advapi()
    process, token, size = kernel32.OpenProcess(0x1000, False, pid), wintypes.HANDLE(), wintypes.DWORD()
    if not process or not advapi32.OpenProcessToken(process, 0x8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    advapi32.GetTokenInformation(token, 25, None, 0, ctypes.byref(size))            # TokenIntegrityLevel
    label = ctypes.create_string_buffer(size.value)
    if not advapi32.GetTokenInformation(token, 25, label, size, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    sid = ctypes.cast(label, ctypes.POINTER(ctypes.c_void_p))[0]
    level = advapi32.GetSidSubAuthority(sid, advapi32.GetSidSubAuthorityCount(sid)[0] - 1)[0]
    kernel32.CloseHandle(token)
    kernel32.CloseHandle(process)
    return level


class OrdinaryProcess:
    """A program started at the ordinary integrity level. The runner itself is an administrator, so what it starts
    is one too; the listener's player is not. The few Popen methods the tests use."""

    def __init__(self, args, cwd):
        ctypes, wintypes, kernel32, advapi32 = _advapi()

        class STARTUPINFO(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR),
                        ("title", wintypes.LPWSTR), ("numbers", wintypes.DWORD * 8), ("show", wintypes.WORD),
                        ("cb2", wintypes.WORD), ("reserved2", ctypes.c_void_p), ("handles", wintypes.HANDLE * 3)]

        class PROCESS_INFORMATION(ctypes.Structure):
            _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE), ("pid", wintypes.DWORD),
                        ("tid", wintypes.DWORD)]

        class LABEL(ctypes.Structure):
            _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]

        advapi32.DuplicateTokenEx.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.c_int,
                                              ctypes.c_int, ctypes.POINTER(wintypes.HANDLE))
        advapi32.ConvertStringSidToSidW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p))
        advapi32.SetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        advapi32.CreateProcessAsUserW.argtypes = (
            wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
            wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p)
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)

        def check(ok):
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())

        mine, token, sid, info = wintypes.HANDLE(), wintypes.HANDLE(), ctypes.c_void_p(), PROCESS_INFORMATION()
        check(advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0xF01FF, ctypes.byref(mine)))
        check(advapi32.DuplicateTokenEx(mine, 0xF01FF, None, 2, 1, ctypes.byref(token)))      # a primary token
        check(advapi32.ConvertStringSidToSidW("S-1-16-8192", ctypes.byref(sid)))              # medium integrity
        label = LABEL(sid, 0x20)
        check(advapi32.SetTokenInformation(token, 25, ctypes.byref(label), ctypes.sizeof(label) + 12))
        start = STARTUPINFO(cb=ctypes.sizeof(STARTUPINFO))
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(a) for a in args]))
        check(advapi32.CreateProcessAsUserW(token, None, line, None, None, False, 0x08000000, None, str(cwd),
                                            ctypes.byref(start), ctypes.byref(info)))
        self.pid, self._process, self._kernel32 = info.pid, info.process, kernel32

    def poll(self):
        return None if self._kernel32.WaitForSingleObject(self._process, 0) == 0x102 else 0

    def kill(self):
        self._kernel32.TerminateProcess(self._process, 1)

    def wait(self, timeout):
        if self._kernel32.WaitForSingleObject(self._process, int(timeout * 1000)) == 0x102:
            raise subprocess.TimeoutExpired("ordinary process", timeout)
        return 0


FRONT_WINDOW = Path(__file__).resolve().parent / "front_window.py"


def active_window():
    """(title, process id) of the active window."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    window, title, pid = user32.GetForegroundWindow(), ctypes.create_unicode_buffer(200), wintypes.DWORD()
    user32.GetWindowTextW(window, title, 200)
    user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    return title.value, pid.value


def open_front_window(title, administrator, timeout=15):
    """Open a window of an administrator's or of an ordinary program and wait until it is the active one."""
    args = [sys.executable, "-B", str(FRONT_WINDOW), title]
    process = subprocess.Popen(args) if administrator else OrdinaryProcess(args, FRONT_WINDOW.parent)
    if not wait_until(lambda: active_window()[0] == title, timeout):
        stop(process)
        raise AssertionError(f"the window {title!r} did not become active; active is {active_window()}")
    return process


def reset_keys_file(timeout=6):
    """Back to the default keys: remove the keys file and, if there was one, wait until keys.py has reloaded. A
    file that keys.py wrote itself and that goes away before its next read is a change too (#128), so a test that
    reassigns the keys and then resets them checks that."""
    before = len(keys_log_lines())
    try:
        os.remove(hotkeys_file())
    except OSError:
        return True
    return wait_until(lambda: any("keys reloaded: volume 0xa2, skip 0xa3" in line
                                  for line in keys_log_lines()[before:]), timeout)


def stop(process):
    if process and process.poll() is None:
        process.kill()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            pass


# ---- a stand-in for the worker --------------------------------------------------------------------------------

class StandInWorker:
    """Answers on 127.0.0.1:8791 where the worker would, and records every command the keys send to /api/cmd: its
    name in `commands`, and (time.monotonic(), body) in `bodies`. It answers `answer`: {} as a worker without the
    volume module does (every worker before #285), or with "volume": "owner" and a 'said' as one with it."""

    def __init__(self):
        self.commands, self.bodies, self.status, self.answer = [], [], 200, {}
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                    command = body.get("cmd")
                except (ValueError, AttributeError):
                    body, command = None, "<not json>"
                if self.path == "/api/cmd":
                    recorder.bodies.append((time.monotonic(), body))
                    recorder.commands.append(command)
                self.send_response(recorder.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(recorder.answer).encode())

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true, "root": "stand-in"}')

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def wait_for(self, count, timeout=3.0):
        """The commands once at least `count` have arrived (or after `timeout` s, whatever arrived)."""
        wait_until(lambda: len(self.commands) >= count, timeout)
        return list(self.commands)

    def clear(self):
        self.commands.clear()
        self.bodies.clear()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# ---- the Windows volume, read and set by the player's own code ----------------------------------------------

def bundled(code, timeout=30):
    """Run Python code with the exe's bundled runtime, from the player folder, and return its last line of output
    parsed as JSON. This is the same Python and pycaw the worker and the keys use."""
    prelude = "import json, sys; sys.path.insert(0, %r)\n" % str(PLAYER)
    done = subprocess.run([str(PYTHON), "-X", "utf8", "-B", "-c", prelude + code], cwd=str(PLAYER),
                          capture_output=True, text=True, timeout=timeout)
    if done.returncode != 0:
        raise AssertionError("bundled Python failed (%d):\n%s%s" % (done.returncode, done.stdout, done.stderr))
    return json.loads(done.stdout.strip().splitlines()[-1])


def volume():
    return bundled("from desktop.windows.volume import system_volume; print(json.dumps(system_volume()))")


def set_volume(level):
    return bundled("from desktop.windows.volume import set_system_volume; print(json.dumps(set_system_volume(%d)))"
                   % level)


# ---- the worker's HTTP API ----------------------------------------------------------------------------------

def api(path, body=None, timeout=10):
    """(status, parsed JSON or None) of a request to the worker; (None, None) when nothing answers."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(URL + path, data=data, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as error:
        return error.code, None
    except (OSError, ValueError):
        return None, None


@contextlib.contextmanager
def no_install():
    """MUSIC_NO_INSTALL=1 in this process's environment while the exe starts from it, as for the CI smoke test's
    worker (windows-exe.yml): the exe hands its environment to the worker, which then installs nothing on the runner
    (ffmpeg_tool.py). Without it, a worker that finds no ffmpeg starts a system installation that outlives the worker
    and changes the runner under every later test and retry."""
    was = os.environ.get("MUSIC_NO_INSTALL")
    os.environ["MUSIC_NO_INSTALL"] = "1"
    try:
        yield
    finally:
        if was is None:
            del os.environ["MUSIC_NO_INSTALL"]
        else:
            os.environ["MUSIC_NO_INSTALL"] = was


def stop_player():
    """End every process of the unpacked player: the exe, its worker and its keys."""
    folder = str(EXE_DIR).lower()
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and "
              "$_.ExecutablePath.ToLower().StartsWith('%s') } | ForEach-Object { Stop-Process -Id $_.ProcessId "
              "-Force -ErrorAction SilentlyContinue }" % folder.replace("'", "''"))
    subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, timeout=60)
    wait_until(lambda: api("/api/ping", timeout=1)[0] is None, 15)
