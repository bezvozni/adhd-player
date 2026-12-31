"""Fallback backend of the desktop adapter for non-Windows systems (development machines, CI).

Same interface as desktop/windows; global hotkeys and system volume are not provided here, so the player is
controlled from its window only.
"""
import os
import shutil
import subprocess
import webbrowser

NO_WINDOW = 0


def hide_child_consoles():
    pass


def fine_timer():
    """Other systems already end short waits within about a millisecond."""
    return True


def single_instance(path):
    import fcntl
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle = open(path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def lock_handle(f):
    import fcntl
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock_handle(f):
    import fcntl
    fcntl.flock(f, fcntl.LOCK_UN)


def is_locked(path):
    import fcntl
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
    return False


def spawn_detached(argv, cwd):
    return subprocess.Popen(argv, cwd=cwd, start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_player(url):
    from desktop import app_window_args
    chrome = chrome_path()
    if shutil.which(chrome):
        try:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            subprocess.Popen(app_window_args(chrome, url, os.path.join(root, "browser", "chrome-player")),
                             start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    webbrowser.open(url)


def ensure_hotkeys(log=print):
    return False


def keys_code_time():
    return 0


def system_volume():
    return None


def set_system_volume(level):
    return None


def system_volume_db():
    return None


def set_system_volume_db(db):
    return None


def wait_volume_event(timeout):
    """No volume events off Windows: just wait."""
    import time
    time.sleep(timeout)


def chrome_path():
    return next(filter(None, map(shutil.which, ("google-chrome", "chromium", "chromium-browser", "chrome"))),
                "chrome")


def firefox_path():
    return shutil.which("firefox")


def system_programs(name):
    """Every copy of a command-line program the system offers: here just the one on PATH."""
    path = shutil.which(name)
    return [path] if path else []


def system_install(package, log=print, timeout=1800):
    """Nothing is installed off Windows: the listener uses their own package manager."""
    return False
