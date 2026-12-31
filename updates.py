# -*- coding: utf-8 -*-
"""Updates from GitHub main, shown in the exe's title bar (2026-12-08: the title bar shows that an update is available and
offers to install it).

Two kinds of player folder:
  git    a checkout (a developer's): `git fetch origin main` every 10 minutes; updating = `git merge --ff-only origin/main`.
  token  the folder the exe unpacked (no .git): the GitHub API with a read-only token (2026-12-07: the token
         is read-only and kept locally): github-token.txt beside ADHDPlayer.exe, or state/github-token.txt. The commit the
         folder holds is in .source-sha (written here after an update) or .payload-id (written by the exe build).
         Updating = download the commit of main the last check saw (latest_sha) as a zip and write its files over the
         folder, so the restart decision of that check fits what is written. The listener's data folders are never in
         the zip, so they are never touched.

After an update the worker restarts itself (a detached helper waits for its lock to free and starts it again);
player.html changes reach the open page by themselves (live UI, /api/ui-version). When the update changed the exe's
package lock, that helper installs the packages before the worker starts (sync_packages).

Updates never interrupt a track (dev/SPEC.md H9). The button ("Обновить сейчас", action apply) for an update that
restarts the worker waits, while music plays, for the next track boundary, and then downloads, writes and restarts
in one go (issue #108); with no music for a minute it applies at once.

  GET  /api/update             {mode, current, latest, behind, subjects, error, checked, busy, waiting, pressed}
  POST /api/update {action: check|apply}
"""
import importlib.util, io, json, os, subprocess, sys, threading, time, zipfile
from pathlib import Path
from urllib.request import Request, urlopen

import page_bus

HERE = Path(__file__).resolve().parent
REPO = "bezvozni/adhd-player"
BRANCH = "main"
EVERY = 600            # seconds between checks
LOOK = 10              # seconds between looks whether a pressed update may apply because the music has stopped
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Never written by a token update, even if a future main ever held them.
KEEP = ("cache/", "auth/", "state/", "library/", "browser/", "runtime/", "webview/", "models/", ".git/")

_lock = threading.Lock()
# waiting: an update is to apply at the next track boundary; pressed: because the listener pressed the button.
_state = {"mode": "", "current": "", "latest": "", "latest_sha": "", "behind": 0, "subjects": [], "files": [],
          "restart": False, "error": "", "checked": 0, "busy": "", "waiting": False, "pressed": False, "boundary_at": 0.0}

# The owner 2026-12-08: a checkbox for auto-updating the web part, and settings for the rest.
#   auto_web   pull and apply at once when the new commits change only the page (player.html, ui/, app/, docs, tests):
#              no restart, the open page swaps itself in place.
#   auto_core  also apply commits that change the worker's Python; the worker restarts between tracks
#              (right after a track ends or is skipped), never in the middle of one.
#   auto_exe   update ADHDPlayer.exe itself from GitHub Releases (the shell does it, SelfUpdate.cs), right after a track
#              boundary, which the shell reads here as boundary_at.
DEFAULTS = {"auto_web": True, "auto_core": False, "auto_exe": False}
SETTINGS = HERE / "state" / "update-settings.json"


def settings():
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    return {k: bool(saved.get(k, v)) for k, v in DEFAULTS.items()}


def save_settings(change):
    now = settings()
    now.update({k: bool(v) for k, v in (change or {}).items() if k in DEFAULTS})
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(now, indent=1), encoding="utf-8")
    return now


def needs_restart(files):
    """True when a changed file is code the running worker (or its key process) has loaded."""
    for f in files:
        name = f.rsplit("/", 1)[-1]
        if name.startswith("test_") or f.startswith(("tests/", "docs/", "dev/", ".github/", "app/", "experiments/")):
            continue
        if f.endswith((".py", ".json", ".txt")) or f.startswith(("rules/", "sources/", "platforms/", "desktop/")):
            return True
    return False


def _log(msg):
    try:
        import music
        music.log("updates: " + msg)
    except Exception:
        pass


def mode(root=HERE):
    if (root / ".git").exists():
        return "git"
    return "token" if token_file(root) else "none"


def token_file(root=HERE):
    for f in (root.parent / "github-token.txt", root / "state" / "github-token.txt"):
        if f.is_file() and f.read_text(encoding="utf-8-sig").strip():
            return f
    return None


# ---------------- git checkout ----------------

def git(root, *args, timeout=60):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env=env, creationflags=NO_WINDOW)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip() else f"git {args[0]} failed")
    return r.stdout.strip()


def check_git(root):
    git(root, "fetch", "--quiet", "origin", BRANCH, timeout=120)
    current = git(root, "rev-parse", "--short=7", "HEAD")
    latest = git(root, "rev-parse", "--short=7", f"origin/{BRANCH}")
    behind = int(git(root, "rev-list", "--count", f"HEAD..origin/{BRANCH}") or 0)
    subjects = git(root, "log", "--format=%s", "-8", f"HEAD..origin/{BRANCH}").splitlines() if behind else []
    files = git(root, "diff", "--name-only", f"HEAD...origin/{BRANCH}").splitlines() if behind else []
    return {"current": current, "latest": latest, "behind": behind, "subjects": subjects, "files": files}


def apply_git(root):
    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if branch != BRANCH:
        raise RuntimeError(f"the checkout is on {branch}, not {BRANCH}")
    git(root, "merge", "--ff-only", f"origin/{BRANCH}", timeout=120)


# ---------------- unpacked folder + read-only token ----------------

def api(path, token, raw=False):
    req = Request(f"https://api.github.com/repos/{REPO}/{path}", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "adhd-player-update"})
    with urlopen(req, timeout=60) as r:
        data = r.read()
    return data if raw else json.loads(data)


def source_sha(root):
    for name in (".source-sha", ".payload-id"):
        f = root / name
        if f.is_file():
            return f.read_text(encoding="utf-8").strip().split("-")[0]
    return ""


def check_token(root):
    token = token_file(root).read_text(encoding="utf-8-sig").strip()
    head = api(f"commits/{BRANCH}", token)
    current = source_sha(root)
    latest = head["sha"]
    if not current:
        return {"current": "?", "latest": latest[:7], "latest_sha": latest, "behind": 1,
                "subjects": [head["commit"]["message"].splitlines()[0]], "files": ["?"]}
    if latest.startswith(current):
        return {"current": current[:7], "latest": latest[:7], "latest_sha": latest, "behind": 0, "subjects": [], "files": []}
    cmp = api(f"compare/{current}...{latest}", token)
    subjects = [c["commit"]["message"].splitlines()[0] for c in reversed(cmp.get("commits", []))][:8]
    files = [f["filename"] for f in cmp.get("files", [])] or ["?"]
    return {"current": current[:7], "latest": latest[:7], "latest_sha": latest, "behind": int(cmp.get("ahead_by") or 0),
            "subjects": subjects, "files": files}


def apply_token(root, sha):
    """Write the commit the check saw, not whatever main is now: a newer main gets its own check and restart decision."""
    token = token_file(root).read_text(encoding="utf-8-sig").strip()
    archive = zipfile.ZipFile(io.BytesIO(api(f"zipball/{sha}", token, raw=True)))
    write_tree(archive, root)
    (root / ".source-sha").write_text(sha, encoding="utf-8")


def write_tree(archive, root):
    """Write a GitHub zipball (one top folder) over root; data folders are never written."""
    written = 0
    for info in archive.infolist():
        name = info.filename.split("/", 1)[1] if "/" in info.filename else ""
        if not name or info.is_dir() or name.startswith(KEEP) or ".." in name.split("/"):
            continue
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".update")
        tmp.write_bytes(archive.read(info))
        os.replace(tmp, dest)
        written += 1
    return written


# ---------------- shared ----------------

def status():
    with _lock:
        out = dict(_state)
    out["settings"] = settings()
    out.pop("files", None)
    return out


def check(root=HERE):
    m = mode(root)
    with _lock:
        _state["mode"] = m
        busy = _state["busy"]
        if not busy:
            _state["busy"] = "check"
    if busy:   # still status(): the exe keeps this reply as its update state, and its menu reads the settings from it
        return status()
    try:
        found = check_git(root) if m == "git" else check_token(root) if m == "token" else {}
        error = "" if m != "none" else "нет входа в GitHub (кнопка в меню обновлений)"
    except Exception as e:  # network, auth, git: shown in the bar, retried next round
        found, error = {}, f"{type(e).__name__}: {e}"[:200]
        _log("check " + error)
    with _lock:
        _state.update(found, error=error, checked=int(time.time()), busy="")
        _state["restart"] = needs_restart(_state.get("files") or []) or "?" in (_state.get("files") or [])
    auto(root)
    return status()


def auto(root=HERE):
    """Apply what the settings allow: page-only changes at once, worker changes at the next track boundary."""
    s = settings()
    with _lock:
        if not _state["behind"]:
            _state.update(waiting=False, pressed=False)
            return
        if _state["error"]:
            _state["waiting"] = _state["pressed"]   # a failed check keeps a press: the commit it saw is still known
            return
        if not _state["restart"]:
            go = s["auto_web"]
        else:
            go = False
            _state["waiting"] = s["auto_core"] or _state["pressed"]   # applied by track_boundary()
    if go:
        apply_now(root, restart=False)


def track_boundary(root=HERE):
    """Called by the player when a track ends or is skipped: the moment a worker restart interrupts nothing."""
    with _lock:
        _state["boundary_at"] = time.time()
        ready = _state["waiting"] and not _state["busy"]
        pressed = _state["pressed"]
        if ready or not pressed:   # a press waits on through a check that runs right now
            _state.update(waiting=False, pressed=False)
    if ready and (pressed or settings()["auto_core"]):
        threading.Thread(target=apply_now, args=(root,), daemon=True).start()


def after_silence(root=HERE):
    """A pressed update does not wait for ever: once no page has sounded for page_bus.PLAYED_FOR seconds (the listener
    paused, or closed the window), it applies. The update loop calls this every LOOK seconds."""
    if page_bus.playing():
        return
    with _lock:
        ready = _state["waiting"] and _state["pressed"] and not _state["busy"]
        if ready:
            _state.update(waiting=False, pressed=False)
    if ready:
        apply_now(root)


def apply(root=HERE):
    """The button: "Обновить сейчас" in the exe's update menu (POST /api/update {action: apply}). An update that
    restarts the worker waits, while a page plays, for the next track boundary (track_boundary, or after_silence once
    the music has stopped), as auto_core does, whatever auto_core says. It is downloaded and written only then: written
    now, the open page would swap to the new code and talk to the old worker for the rest of the track (#109)."""
    if mode(root) == "token" and not _state["latest_sha"]:
        check(root)   # no check since the worker started: learn which commit to write and whether it needs a restart
        if not _state["latest_sha"] or not _state["behind"]:
            return status()   # the check failed, found nothing new, or auto() has already applied it
    with _lock:
        restarts = _state["behind"] and _state["restart"] and not _state["busy"]
    if restarts and page_bus.playing():
        with _lock:
            _state.update(waiting=True, pressed=True)
        _log("update waits for the end of the track")
        return status()
    return apply_now(root)


def apply_now(root=HERE, restart=None):
    """Download, write and, when needed, restart, now. restart None: restart the worker only when the update changes
    code it runs. Its callers come after a check: apply() makes sure of one in a token folder."""
    with _lock:
        busy = _state["busy"]
        if not busy:
            _state["busy"] = "apply"
        sha = _state["latest_sha"]
    if busy:
        return status()
    try:
        m = mode(root)
        if m == "git":
            apply_git(root)
        elif m == "token":
            apply_token(root, sha)
        else:
            raise RuntimeError("no github-token.txt")
        _log(f"updated to {BRANCH} ({m})")
    except Exception as e:
        with _lock:
            _state.update(error=f"{type(e).__name__}: {e}"[:200], busy="")
        _log("apply " + _state["error"])
        return status()
    with _lock:
        if restart is None:
            restart = _state["restart"]
        _state.update(behind=0, subjects=[], files=[], error="", waiting=False, pressed=False,
                      busy="restart" if restart else "", current=_state["latest"] or _state["current"], restart=False)
    if restart:
        threading.Thread(target=restart_worker, daemon=True).start()
    return status()


def _retire_volume_owner():
    """The volume owner settles a raise by hand the listener has just made and publishes it, then follows: the page
    stores the level it set, so the next worker's owner keeps it instead of taking the raise off while a track plays
    (#285). Waits half a second at most; a failure is logged and the restart goes on."""
    try:
        from volume import owner
        running = owner.running()
        if running is not None and not running.retire():
            _log("restart: the volume owner did not answer")
    except Exception as e:
        _log(f"restart: volume owner {type(e).__name__}: {e}"[:200])


def _unretire_volume_owner():
    """The restart does not go ahead: the volume owner leads again, or the worker that keeps running would keep no
    rule for good (no silence clamp, no return to 50%, taps that raise the gain alone)."""
    try:
        from volume import owner
        running = owner.running()
        if running is not None and not running.unretire():
            _log("restart: the volume owner did not answer the undo")
    except Exception as e:
        _log(f"restart: volume owner {type(e).__name__}: {e}"[:200])


def restart_worker(root=HERE):
    """Start a detached helper that waits for this worker's lock to free and starts the worker again, then exit."""
    _retire_volume_owner()
    try:
        time.sleep(1)   # let the HTTP answer leave, and the page store what the volume owner published
        cmd = [sys.executable, "-X", "utf8", "-B", str(root / "updates.py"), "restart", str(os.getpid())]
        exe = Path(sys.executable)
        if exe.name.lower() == "python.exe" and (exe.parent / "pythonw.exe").exists():
            cmd[0] = str(exe.parent / "pythonw.exe")
        flags = (NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        subprocess.Popen(cmd, cwd=root, creationflags=flags, close_fds=True)
    except Exception as e:
        # The helper did not start (a blocked or missing pythonw): this worker runs on, so its volume owner leads again.
        _log(f"restart: the helper did not start: {type(e).__name__}: {e}"[:200])
        _unretire_volume_owner()
        raise
    os._exit(0)


def watch(root=HERE):
    """Worker thread: check at start and every EVERY seconds; in between, every LOOK seconds, apply a pressed update
    once the music has stopped (after_silence)."""
    def loop():
        time.sleep(20)
        while True:
            check(root)
            for _ in range(EVERY // LOOK):
                time.sleep(LOOK)
                after_silence(root)
    threading.Thread(target=loop, daemon=True, name="updates").start()


def sync_packages(python=None, root=HERE):
    """The exe's own Python (docs/adr/0005): an update may have changed desktop/windows/runtime-lock.json. Bring the
    packages to it while no worker runs. Returns how many were installed. A failure is logged and the worker starts
    with the packages it has; the exe tries again at its next start."""
    python = Path(python or sys.executable).parent
    lock = root / "desktop" / "windows" / "runtime-lock.json"
    installer = root / "desktop" / "windows" / "runtime_packages.py"
    if python != root / "runtime" / "python" or not lock.exists() or not installer.exists():
        return 0    # a checkout runs on the developer's own Python: its packages are not the player's to change
    try:
        spec = importlib.util.spec_from_file_location("runtime_packages", installer)
        packages = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(packages)
        marker = python / ".runtime-lock"
        if marker.exists() and marker.read_text(encoding="ascii").strip() == packages.lock_id(lock):
            return 0
        done = packages.sync(lock, python / "Lib" / "site-packages", marker)
        if done:
            _log("packages installed: " + ", ".join(f"{item['name']} {item['version']}" for item in done))
        return len(done)
    except Exception as error:   # no network, a file in use: play with what is there
        _log(f"packages not updated: {type(error).__name__}: {error}")
        return 0


def _restart_main(pid):
    sys.path.insert(0, str(HERE))
    import desktop
    lock = HERE / "cache" / "worker.lock"
    for _ in range(120):
        if not desktop.is_locked(str(lock)):
            break
        time.sleep(0.5)
    sync_packages()
    flags = NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen([sys.executable, "-X", "utf8", "-B", str(HERE / "music.py"), "ensure-worker"], cwd=HERE,
                     creationflags=flags, close_fds=True)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "restart":
        _restart_main(sys.argv[2] if len(sys.argv) > 2 else "")
    else:
        print(json.dumps(check(), ensure_ascii=False, indent=1))
