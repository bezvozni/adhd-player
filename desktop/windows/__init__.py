"""Windows backend of the desktop adapter (see desktop/__init__.py for the interface).

The global keys (volume / next track, left Ctrl / right Ctrl by default; hold next to pause; hold both to reassign) live in
hotkeys/keys.py, a separate pythonw process that listens through Raw Input and lets every key type as usual.
Master volume is read and set through pycaw (volume.py). Autostart is the Task Scheduler entry registered by
install-startup.ps1.
"""
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]                                  # the player checkout
TOOLS = Path(os.environ.get("MUSIC_TOOLS") or ROOT.parents[1] / "tools")  # shared tools; the .exe sets MUSIC_TOOLS
KEYS_SCRIPT = HERE / "hotkeys" / "keys.py"

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)


def hide_child_consoles():
    """Under pythonw no child process may open a console window. Patching Popen also covers helpers that
    libraries start on their own (yt-dlp's JS runtime, ffmpeg)."""
    if sys.stdout is not None or getattr(subprocess.Popen, "_music_quiet", False):
        return
    original = subprocess.Popen.__init__

    def quiet_init(self, *a, **kw):
        kw["creationflags"] = kw.get("creationflags", 0) | NO_WINDOW
        original(self, *a, **kw)
    subprocess.Popen.__init__ = quiet_init
    subprocess.Popen._music_quiet = True


def single_instance(path):
    import msvcrt
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle = open(path, "w")
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


def lock_handle(f):
    import msvcrt
    f.seek(0)
    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)


def unlock_handle(f):
    import msvcrt
    f.seek(0)
    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def is_locked(path):
    import msvcrt
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, "a") as f:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        return False
    except OSError:
        return True


def spawn_detached(argv, cwd):
    """argv[0] may be python.exe: the windowless pythonw.exe next to it is used when present."""
    exe = Path(argv[0])
    if exe.name.lower() == "python.exe" and (exe.parent / "pythonw.exe").exists():
        argv = [str(exe.parent / "pythonw.exe"), *argv[1:]]
    return subprocess.Popen(argv, cwd=cwd, creationflags=DETACHED | NO_WINDOW)


def open_player(url):
    """Open the player as an app window of its own; without Chrome use the normal Windows HTTP handler."""
    from desktop import app_window_args
    chrome = chrome_path()
    if Path(chrome).is_file():
        try:
            subprocess.Popen(app_window_args(chrome, url, ROOT / "browser" / "chrome-player"))
            return
        except OSError:
            pass
    os.startfile(url)


def ensure_hotkeys(log=print):
    """Start the player keys (hotkeys/keys.py, Raw Input: they listen and never swallow a key) if they are not
    running, and stop the old AutoHotkey two-key script, which swallowed Q/P and kept disappearing (2026-12-08)."""
    try:
        import psutil
        running = False
        code_at = keys_code_time()
        for p in psutil.process_iter(["name", "cmdline", "create_time"]):
            line = [c or "" for c in p.info["cmdline"] or []]
            name = (p.info["name"] or "").lower()
            if name.startswith("autohotkey") and any(c.endswith("two-keys.ahk") for c in line):
                p.terminate()
                log("worker: stopped the old AutoHotkey keys")
            elif name.startswith("python") and any(os.path.normcase(c) == os.path.normcase(str(KEYS_SCRIPT)) for c in line):
                if stale_keys(p.info.get("create_time"), code_at):
                    # An update changed the keys' code: the running copy would keep the old behaviour forever.
                    p.terminate()
                    try:
                        p.wait(5)
                    except Exception:
                        pass
                    log("worker: player keys code changed — restarting them")
                else:
                    running = True
        if running:
            return False
        subprocess.Popen([pythonw(), "-X", "utf8", "-B", str(KEYS_SCRIPT)], cwd=str(ROOT),
                         creationflags=NO_WINDOW | DETACHED)
        log("worker: player keys were not running — started")
        return True
    except Exception as e:
        log(f"worker: ensure_hotkeys error {str(e)[:80]}")
    return False


def keys_code_time():
    """Newest change to the code the key process runs (keys.py and the volume module it imports)."""
    times = []
    for path in (KEYS_SCRIPT, Path(__file__).with_name("volume.py")):
        try:
            times.append(path.stat().st_mtime)
        except OSError:
            pass
    return max(times, default=0)


def stale_keys(started, code_at):
    """Started before its code last changed (2 s slack for clock rounding)?"""
    return bool(started) and bool(code_at) and started + 2 < code_at


def pythonw():
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")
    return str(windowless if windowless.exists() else exe)


def system_volume():
    from .volume import system_volume as read
    return read()


def set_system_volume(level):
    from .volume import set_system_volume as write
    return write(level)


def system_volume_db():
    from .volume import system_volume_db as read
    return read()


def wait_volume_event(timeout):
    from .volume import wait_volume_event as wait
    return wait(timeout)


def set_system_volume_db(db):
    from .volume import set_system_volume_db as write
    return write(db)


def chrome_path():
    candidates = [Path(os.environ.get(k, ""), "Google", "Chrome", "Application", "chrome.exe")
                  for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if os.environ.get(k)]
    candidates.append(Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
    return str(next((p for p in candidates if p.is_file()), candidates[-1]))


def firefox_path():
    return next((p for p in (r"C:\Program Files\Mozilla Firefox\firefox.exe",
                             r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe") if os.path.exists(p)), None)
