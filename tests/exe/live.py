"""Helpers for the live tests of the exe (tests/exe/README.md, ADR-0007).

The live tests drive the real thing on a Windows desktop: the unpacked ADHDPlayer.exe, its bundled Python, the
player keys listening through Raw Input, and the Windows volume of a sound card. They press global keys and move the
Windows volume, so they run only on a CI Windows runner (`ONLY_ON_CI`), never on a PC where somebody listens.

Everything Windows-only is imported inside functions: on Linux this module imports, and the tests are skipped.
"""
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


class Keyboard:
    """Presses keys system-wide with SendInput, as a keyboard would: Raw Input sees them in every process."""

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
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        self._user32.SendInput.restype = wintypes.UINT
        self.held = set()

    def _send(self, name, up):
        vk, scan, extended = KEYS[name]
        flags = (0x0001 if extended else 0) | (0x0002 if up else 0)     # KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP
        event = self._INPUT(type=1, u=self._UNION(ki=self._KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags)))
        if self._user32.SendInput(1, self._ctypes.byref(event), self._ctypes.sizeof(self._INPUT)) != 1:
            raise OSError(f"SendInput refused {name} (error {self._ctypes.get_last_error()})")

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

    def release_all(self):
        for name in list(self.held):
            self.up(name)


def keys_log_lines():
    try:
        return KEYS_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def start_keys(timeout=15):
    """Start the player keys the way the worker does (pythonw keys.py from the player folder) and wait until they
    log that they listen. Returns the process."""
    KEYS_LOG.parent.mkdir(parents=True, exist_ok=True)     # keys.py logs nothing when cache/ is missing
    before = len(keys_log_lines())
    process = subprocess.Popen([str(PYTHONW), "-X", "utf8", "-B", str(KEYS_SCRIPT)], cwd=str(PLAYER))
    started = wait_until(lambda: any("keys started" in line for line in keys_log_lines()[before:]), timeout)
    if not started:
        process.kill()
        raise AssertionError("keys.py did not log 'keys started' within %d s. keys.log:\n%s"
                             % (timeout, "\n".join(keys_log_lines()[-20:])))
    return process


def reset_keys_file(timeout=6):
    """Back to the default keys and no keys file. keys.py reads the file every 2 s and reloads when its size or time
    changed since the last read; a file that keys.py itself wrote and that went away before its next read does not
    count as a change (issue #128). So first write the default keys over it, which is always a change,
    and wait for that reload; then remove the file and wait for the second one."""
    path = hotkeys_file()
    if not path.exists():
        return True

    def reloaded(before):
        return wait_until(lambda: any("keys reloaded: volume 0xa2, skip 0xa3" in line
                                      for line in keys_log_lines()[before:]), timeout)

    before = len(keys_log_lines())
    path.write_text("162,163", encoding="utf-8")
    if not reloaded(before):
        return False
    before = len(keys_log_lines())
    os.remove(path)
    return reloaded(before)


def stop(process):
    if process and process.poll() is None:
        process.kill()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            pass


# ---- a stand-in for the worker --------------------------------------------------------------------------------

class StandInWorker:
    """Answers on 127.0.0.1:8791 where the worker would, and records every command the keys send to /api/cmd."""

    def __init__(self):
        self.commands, self.status = [], 200
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    command = json.loads(self.rfile.read(length) or b"{}").get("cmd")
                except ValueError:
                    command = "<not json>"
                if self.path == "/api/cmd":
                    recorder.commands.append(command)
                self.send_response(recorder.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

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


def stop_player():
    """End every process of the unpacked player: the exe, its worker and its keys."""
    folder = str(EXE_DIR).lower()
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and "
              "$_.ExecutablePath.ToLower().StartsWith('%s') } | ForEach-Object { Stop-Process -Id $_.ProcessId "
              "-Force -ErrorAction SilentlyContinue }" % folder.replace("'", "''"))
    subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, timeout=60)
    wait_until(lambda: api("/api/ping", timeout=1)[0] is None, 15)
