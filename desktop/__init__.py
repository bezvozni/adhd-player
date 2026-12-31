"""Desktop adapter: the only place that knows which operating system the player runs on.

The rest of the player (worker, queue, server, page) asks this module for desktop services and never touches
Windows APIs, global keys, browser executables or process flags itself.

Interface (every backend provides the same names):

  NO_WINDOW                  creationflags for a child process that must not flash a console window
  hide_child_consoles()      make every later subprocess windowless (hidden worker under pythonw)
  single_instance(path)      take an exclusive lock for the process lifetime; returns the handle or None if taken
  is_locked(path)            does another process hold that lock right now?
  lock_handle(f) / unlock_handle(f)  non-blocking exclusive lock on an open file (OSError when taken)
  spawn_detached(argv, cwd)  start a background process that outlives the caller, without a window
  open_player(url)           show the player as its own app window (no tabs, no address bar)
  ensure_hotkeys(log)        keep the two global keys running, restarted only for new code; True when started
  keys_code_time()           when the keys' code files were last written (a cue to look again), 0 without global keys
  system_volume()            system master volume 0..100, or None when unavailable
  set_system_volume(level)   set it; returns the new level (or None)
  system_volume_db() / set_system_volume_db(db)  the same volume in decibels (the volume flow's unit), or None
  chrome_path()              Chrome-compatible browser executable (headless TikTok reader)
  firefox_path()             Firefox executable or None (YouTube Music sign-in profile)
  open_signin(url, profile)  open a sign-in page in the player's own Firefox profile; without Firefox open it in
                             the default browser unless fallback=False. Returns False when nothing was opened
  system_programs(name)      every copy of a command-line program the system offers (ffmpeg), first choice first
  system_install(package)    install or update a package with the system's package manager, silently (winget);
                             False when there is none or it failed

Backends: `desktop/windows` (Raw Input two-key listener desktop/windows/hotkeys/keys.py, pycaw master volume, Task Scheduler autostart via
desktop/windows/install-startup.ps1) and `desktop/portable.py` (any other OS: same calls, no global keys or volume).
"""
import sys

PLAYER_URL = "http://127.0.0.1:8791/"

# The player window: Chrome's app mode with the player's own profile (browser/chrome-player). Its own profile
# keeps the player out of the everyday browser, lets it start sound without a click and is what
# resource_usage.py counts as the player's window, like the exe window's WebView2 profiles (player/webview and
# webview-signin).
WINDOW_SIZE = (640, 560)


def app_window_args(chrome, url, profile):
    return [chrome, "--app=" + url, "--user-data-dir=" + str(profile), "--no-first-run",
            "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required",
            "--window-size=%d,%d" % WINDOW_SIZE]


if sys.platform == "win32":
    from .windows import (NO_WINDOW, chrome_path, ensure_hotkeys, fine_timer, firefox_path, hide_child_consoles,
                          is_locked, keys_code_time, lock_handle, open_player, set_system_volume, set_system_volume_db,
                          single_instance, spawn_detached, system_install, system_programs, system_volume,
                          system_volume_db, unlock_handle, wait_volume_event)
else:
    from .portable import (NO_WINDOW, chrome_path, ensure_hotkeys, fine_timer, firefox_path, hide_child_consoles,
                           is_locked, keys_code_time, lock_handle, open_player, set_system_volume, set_system_volume_db,
                           single_instance, spawn_detached, system_install, system_programs, system_volume,
                           system_volume_db, unlock_handle, wait_volume_event)


def open_signin(url, profile, fallback=True, separate=True):
    """separate=False lets an already running Firefox with that profile take the page."""
    import subprocess
    exe = firefox_path()
    if exe:
        try:
            subprocess.Popen([exe, *(["-no-remote"] if separate else []), "-profile", profile, url])
            return True
        except OSError:
            pass
    if fallback:
        open_player(url)
        return True
    return False


__all__ = ["PLAYER_URL", "NO_WINDOW", "chrome_path", "ensure_hotkeys", "fine_timer", "firefox_path",
           "hide_child_consoles", "is_locked", "keys_code_time", "open_player", "open_signin", "set_system_volume",
           "set_system_volume_db", "single_instance", "spawn_detached", "system_install", "system_programs",
           "system_volume", "system_volume_db", "lock_handle", "unlock_handle", "wait_volume_event"]
