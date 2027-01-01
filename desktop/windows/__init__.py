"""Windows backend of the desktop adapter (see desktop/__init__.py for the interface).

The global keys (volume / next track, left Ctrl / right Ctrl by default; hold next to pause; hold both to reassign) live in
hotkeys/keys.py, a separate pythonw process that listens through Raw Input and lets every key type as usual.
Master volume is read and set through pycaw (volume.py). Autostart: the exe writes its own HKCU Run key entry
(exe/Shell.cs) and turns the old Task Scheduler entry off (exe/Migrate.cs); install-startup.ps1 registers that
Task Scheduler entry for running the worker from a checkout.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]                                  # the player checkout
TOOLS = Path(os.environ.get("MUSIC_TOOLS") or ROOT.parents[1] / "tools")  # shared tools; the .exe sets MUSIC_TOOLS
KEYS_SCRIPT = HERE / "hotkeys" / "keys.py"
KEYS_CODE = (KEYS_SCRIPT, HERE / "volume.py")             # the code the keys stamp (keys.py loaded volume.py
                                                          # until #443)
KEYS_STAMP = ROOT / "cache" / "keys-code.json"          # the keys write here which code they started with (#339)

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


def fine_timer():
    """Waits of this process end within about 1 ms instead of on the 15.6 ms system tick. Since Windows 10 2004 the
    setting is per process. Without it the worker's 1 ms GIL switch interval rounds up to a tick (#429)."""
    try:
        import ctypes
        return ctypes.WinDLL("winmm").timeBeginPeriod(1) == 0
    except (OSError, AttributeError):
        return False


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
        code_at, stamp = keys_code_time(), keys_stamp()
        for p in psutil.process_iter():
            # One process at a time (#359): psutil turns only AccessDenied and ZombieProcess into a missing value, and
            # a process whose memory cannot be read (WinError 87 from ReadProcessMemory: one that is exiting, or a
            # protected one) raises OSError. Inside process_iter(attrs) that ended the whole scan, so the keys were
            # never found, started or restarted while such a process existed.
            try:
                p.info = p.as_dict(attrs=["name", "cmdline", "create_time"])
                line = [c or "" for c in p.info["cmdline"] or []]
                name = (p.info["name"] or "").lower()
                if name.startswith("autohotkey") and any(c.endswith("two-keys.ahk") for c in line):
                    p.terminate()
                    log("worker: stopped the old AutoHotkey keys")
                elif name.startswith("python") and any(os.path.normcase(c) == os.path.normcase(str(KEYS_SCRIPT))
                                                       for c in line):
                    if keys_outdated(p, code_at, stamp):
                        # An update changed the keys' code: the running copy would keep the old behaviour forever.
                        p.terminate()
                        try:
                            p.wait(5)
                        except Exception:
                            pass
                        log("worker: player keys code changed — restarting them")
                    else:
                        running = True
            except (psutil.Error, OSError):
                continue                        # gone, or unreadable: it is neither the keys nor the old script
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
    """Newest change to the files of the code the key process runs (keys.py and the volume module it imports). The
    worker looks again at once when it moves (worker._keys_watch); whether the keys restart is keys_outdated's call."""
    times = []
    for path in KEYS_CODE:
        try:
            times.append(path.stat().st_mtime)
        except OSError:
            pass
    return max(times, default=0)


def keys_code_id(paths=None):
    """What the keys' code says, not when its files were written: a new exe's unpack writes every file anew (and
    updates.write_tree did until #397), so a file time moves while the code stays the same (#339). keys.py code_id()
    reads the same files the same way."""
    digest = hashlib.sha256()
    for path in KEYS_CODE if paths is None else paths:
        try:
            digest.update(Path(path).read_bytes())
        except OSError:
            pass
        digest.update(b"\0")
    return digest.hexdigest()


def keys_stamp(path=None):
    """What the running keys wrote when they started: {"pid", "parent", "code"}, or {} (none yet, or keys from before
    #339, which write none)."""
    try:
        stamp = json.loads(Path(KEYS_STAMP if path is None else path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return stamp if isinstance(stamp, dict) and isinstance(stamp.get("code"), str) and stamp["code"] else {}


def keys_outdated(process, code_at, stamp):
    """Does this keys process run older code than the files hold now? When the stamp is this process's (or its
    parent's: a venv's pythonw.exe is a launcher that runs the real interpreter as its child, with the same command
    line), the code it started with decides, so an update that leaves keys.py and volume.py as they were leaves the
    keys alone (#339). Without such a stamp, the file times do: started before its code's files last changed."""
    pid = getattr(process, "pid", None)
    if stamp and isinstance(pid, int) and pid in (stamp.get("pid"), stamp.get("parent")):
        return stamp["code"] != keys_code_id()
    return stale_keys(process.info.get("create_time"), code_at)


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


def registry_path():
    """The folders of PATH as the registry has them now (machine, then user). A process keeps the PATH it started
    with, so a program installed since then is found only here."""
    import winreg
    folders = []
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                      (winreg.HKEY_CURRENT_USER, "Environment")):
        try:
            with winreg.OpenKey(root, key) as opened:
                value = winreg.QueryValueEx(opened, "Path")[0]
        except OSError:
            continue
        folders += [os.path.expandvars(part.strip().strip('"')) for part in str(value).split(";") if part.strip()]
    return folders


def system_programs(name):
    """Every copy of a command-line program the system offers, first choice first: the one our own PATH runs, the
    registry's PATH, then winget's folders (its links and the packages it unpacked for this user)."""
    exe = name + ".exe"
    found = []

    def add(path):
        if path and os.path.isfile(path):
            path = os.path.abspath(path)
            if os.path.normcase(path) not in [os.path.normcase(p) for p in found]:
                found.append(path)
    add(shutil.which(name))
    try:
        for folder in registry_path():
            add(os.path.join(folder, exe))
    except Exception:
        pass
    local = os.environ.get("LOCALAPPDATA")
    if local:
        winget = Path(local, "Microsoft", "WinGet")
        add(str(winget / "Links" / exe))
        for pattern in ("*/" + exe, "*/bin/" + exe, "*/*/" + exe, "*/*/bin/" + exe):
            for path in sorted((winget / "Packages").glob(pattern), reverse=True):
                add(str(path))
    return found


def system_install(package, log=print, timeout=1800):
    """Install a winget package for this user, or bring it up to date, with no window and no question.
    False when winget is not on this PC or did not finish; the caller looks at what is there afterwards."""
    winget = shutil.which("winget")
    if not winget:
        log("winget is not on this PC")
        return False
    try:
        done = subprocess.run([winget, "install", "--id", package, "--exact", "--source", "winget", "--silent",
                               "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"],
                              capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as error:
        log(f"winget install {package}: {type(error).__name__}")
        return False
    # 0x8A15002B: already installed and nothing newer.
    ok = done.returncode in (0, 0x8A15002B, 0x8A15002B - (1 << 32))
    if not ok:
        tail = done.stdout.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        log(f"winget install {package}: exit {done.returncode & 0xFFFFFFFF:#x} {tail[0][:120]}")
    return ok


def firefox_path():
    return next((p for p in (r"C:\Program Files\Mozilla Firefox\firefox.exe",
                             r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe") if os.path.exists(p)), None)
