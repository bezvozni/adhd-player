# -*- coding: utf-8 -*-
"""Updates from GitHub main. They install themselves (the owner, 2027-01-01, #486); the exe's tray menu «Обновления» shows
the versions and what is under way.

Two kinds of player folder:
  git    a checkout (a developer's): `git fetch origin main` every 10 minutes; updating = `git merge --ff-only origin/main`.
  token  the folder the exe unpacked (no .git): the GitHub API with a read-only token (2026-12-07: the token
         is read-only and kept locally): github-token.txt beside ADHDPlayer.exe, or state/github-token.txt. The commit the
         folder holds is in .source-sha (written here after an update) or .payload-id (written by the exe build).
         Updating = download the commit of main the last check saw (latest_sha) as a zip and write its files over the
         folder, so the restart decision of that check fits what is written. The listener's data folders are never in
         the zip, so they are never touched.

After an update the worker restarts itself (a detached helper waits for its process to end and its lock to free, and
starts it again; it never leaves the player without a worker, #374);
player.html changes reach the open page by themselves (live UI, /api/ui-version). When the update changed the exe's
package lock, that helper installs the packages before the worker starts (sync_packages).

Updates never interrupt a track (dev/SPEC.md H9). An automatic update that restarts the worker (auto_core) applies at
the player's start, before any page has reported sound to this worker (boot), or at a quiet moment (quiet(): nothing
has played for a minute and every open page can say so); never at a track change (#368, the update module plan in
#330). The button of exes before #486 ("Обновить сейчас", action apply) for such an update waits, while music plays, for the next track
boundary, and then downloads, writes and restarts in one go (issue #108); with no music for a minute it applies at
once.

Every update leaves lines in cache/update/history.jsonl (record): what was applied, by what trigger, and for a restart
when the old worker exited, whether the helper started the new one, when that one served and when it first sounded
(#401, U23 of the plan in #330). Each write is best effort: a failed write never stops an update or its restart.

  GET  /api/update             {mode, current, latest, behind, subjects, error, checked, busy, waiting, pressed,
                                loaded_sha, history, last_restart, settings}
  POST /api/update {action: check|apply}
"""
import importlib.util, io, json, os, subprocess, sys, tempfile, threading, time, zipfile
from pathlib import Path
from urllib.request import Request, urlopen

import page_bus

HERE = Path(__file__).resolve().parent
REPO = "bezvozni/adhd-player"
BRANCH = "main"
EVERY = 600            # seconds between checks
AGGRESSIVE_EVERY = 60  # and with aggressive updates on (#444)
LOOK = 10              # seconds between looks whether a waiting update may apply because the music has stopped
BOOT_GRACE = 8         # a page that kept playing across a worker restart polls again within this (it retries every 3 s)
BOOT_WINDOW = 180      # a worker update found this early, before any page has reported sound, applies at once
QUIET_FOR = 60         # quiet: no sound reported, and the worker awake and watching, for this many seconds
KEY_QUIET = 10         # quiet: no key command for this many seconds
PAUSE_FOR = 60         # U3 (updater.rules.PAUSE_FOR): every open page has reported the listener's pause this long
START_PAUSED_WITHIN = 120   # U19: a swap or reload made in the listener's pause this recently starts the page paused
POLL_FRESH = 30        # quiet: every open page has polled within this (it polls at least every 25 s)
SLEPT = 3              # a look this much later than LOOK means the computer slept: the quiet clock starts again
RETRY_FIRST = 60       # a restart whose helper did not start is tried again after this, then after twice as long
HISTORY_MAX = 256 * 1024   # bytes of cache/update/history.jsonl before it moves to history.jsonl.old
HISTORY_TAIL = 32 * 1024   # bytes of its end that status() reads
HISTORY_SHOWN = 5          # lines /api/update shows
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Never written by a token update, even if a future main ever held them.
KEEP = ("cache/", "auth/", "state/", "library/", "browser/", "runtime/", "webview/", "models/", ".git/")

_lock = threading.Lock()
# waiting: an update is to apply at its next moment (after_silence; a press also at the next track boundary);
# pressed: because the listener pressed the button.
_state = {"mode": "", "current": "", "latest": "", "latest_sha": "", "behind": 0, "subjects": [], "files": [],
          "restart": False, "error": "", "checked": 0, "busy": "", "waiting": False, "pressed": False, "boundary_at": 0.0,
          "queued": False, "restart_due": False, "restart_error": "", "restart_at": 0.0, "restart_tries": 0}
# queued: a press that came while a check ran, served when it ends; restart_due: the files are written but the helper
# did not start, so the restart is tried again at the player's start or a quiet moment, not before restart_at, each
# failure doubling the wait from RETRY_FIRST up to EVERY (#386). restart_error is shown in place of a check's error but
# kept apart from it: a check's error stops automatic updates (auto), a failed restart does not.
# started: when the worker's server began to listen (serving()), so pages could reach it; until then no automatic
# worker update applies. awake: since when the update loop has looked every LOOK seconds with no gap (a sleep starts it
# again); looked: its last look.
_clock = {"started": None, "awake": None, "looked": None}
# loaded: the commit this worker loaded (serving()), when it began to serve, and whether its first sound is recorded.
_loaded = {"sha": "", "at": 0.0, "sounded": False}
_performed = [None]   # U19: the last swap or reload this module made, {"kind", "at", "moment"}; none before stage 5
# held: this worker has begun to write an update that needs a restart, which it will not run itself. Until the new
# worker serves the new files, the page must not see them: server answers the page, its blocks and their versions from
# `snap`, the files as they were right before the first write (#455). Never cleared in this process once anything was
# written: the restart replaces it. Later page-only updates wait for that restart too.
_page = {"held": False, "snap": None, "since": 0.0}
# since: when an update last changed the page files in this process (0.0: they are the ones the worker started with)


def file_version(path):
    """The version the page polls for a file: its modification time and size, "" when it is missing."""
    try:
        st = Path(path).stat()
    except OSError:
        return ""
    return f"{st.st_mtime_ns:x}-{st.st_size:x}"


def _snapshot(root):
    """Everything the page loads from the player folder, as it is now: {"page": (version, bytes or None), "blocks":
    {name: (version, bytes)}, "app": {name: bytes}} for player.html, ui/*.js and app/* (the manifest, the icons and
    the card's video frame)."""
    def read(path):
        try:
            return file_version(path), Path(path).read_bytes()
        except OSError:
            return "", None
    blocks, app = {}, {}
    for path in sorted((Path(root) / "ui").glob("*.js")):
        version, data = read(path)
        if data is not None:
            blocks[path.stem] = (version, data)
    for path in sorted((Path(root) / "app").glob("*")):
        data = read(path)[1] if path.is_file() else None
        if data is not None:
            app[path.name] = data
    return {"page": read(Path(root) / "player.html"), "blocks": blocks, "app": app}


def _contents(snap):
    return snap["page"][1], {name: data for name, (_version, data) in snap["blocks"].items()}, snap["app"]


def hold_page(root=HERE):
    """Right before the first write of an update that needs a restart: keep the page on the files it has (#455). A
    page already held keeps its first snapshot: the files on disk may already be a newer update's."""
    if page_held():
        return
    snap = _snapshot(root)   # read outside the lock: status() and the page's requests do not wait for it
    if snap["page"][1] is None:   # nothing to serve in its place: the page behaves as before #455
        _log("page hold skipped: player.html could not be read")
        return
    with _lock:
        if not _page["held"]:
            snap.update(sha=_page_sha(), since=_page.get("since") or _loaded["at"])
            _page.update(snap=snap, held=True)


def _release_if_untouched(root, held_before):
    """After an apply that failed: drop a hold this apply took when no file the page loads was written after all."""
    with _lock:
        snap = _page["snap"]
    try:
        if held_before or snap is None or _contents(_snapshot(root)) != _contents(snap):
            return
    except Exception as e:   # unsure what is on disk: keep the hold, and let the apply report its own error
        _log(f"page hold kept: {type(e).__name__}: {e}"[:200])
        return
    with _lock:
        _page.update(held=False, snap=None)


def page_held():
    """Must the open page keep the interface it has? True once a worker update has begun to be written (#455)."""
    return _page["held"]


def page_snapshot():
    """The files the page keeps while it is held, or None."""
    with _lock:
        return _page["snap"] if _page["held"] else None

# The owner 2026-12-08: a checkbox for auto-updating the web part, and settings for the rest.
#   auto_web   pull and apply at once when the new commits change only the page (player.html, ui/, app/, docs, tests):
#              no restart, the open page swaps itself in place.
#   auto_core  also apply commits that change the worker's Python; the worker restarts at the player's start or at a
#              quiet moment (#368), never in the middle of a track and never at a track change.
#   auto_exe   read only by exes before #486: swap ADHDPlayer.exe when the worker stamps boundary_at (nothing stamps
#              it since #368). Exes since #486 ignore it: without «Агрессивные обновления» the exe downloads a new
#              release quietly and swaps it in when the listener quits or at the next start (#485).
# The owner 2027-01-01 (#486): updates install themselves, so the exe's menu shows only «Агрессивные обновления» and the
# versions; auto_core is on by default, and the other settings stay for whoever edits update-settings.json.
# The owner 2026-12-31 (#444): a tray checkbox «Агрессивные обновления».
#   aggressive every update applies as soon as it is seen, mid-track too: a check every AGGRESSIVE_EVERY seconds, a
#              page-only change at once whatever auto_web says, a worker change at once with a restart; a restart that
#              failed keeps its back-off. The exe swaps itself at once too, with its own 10-minute wait after a
#              failed swap (Frame.cs AutoExe, #444).
#              Off: as above.
DEFAULTS = {"auto_web": True, "auto_core": True, "auto_exe": False, "aggressive": False}
SETTINGS = HERE / "state" / "update-settings.json"


def settings():
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):   # a file the tray cannot read back must not stop the update loop
        saved = {}
    return {k: bool(saved.get(k, v)) for k, v in DEFAULTS.items()}


_settings_lock = threading.Lock()


def save_settings(change):
    """Whole or not at all, since the loop reads the file at every look: written beside it, then moved over it. Two
    saves at once (two tray clicks) keep both changes; on Windows a reader holding the file open makes the move fail
    for a moment, so it is tried a few times."""
    with _settings_lock:
        now = settings()
        now.update({k: bool(v) for k, v in (change or {}).items() if k in DEFAULTS})
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        fd, part = tempfile.mkstemp(dir=SETTINGS.parent, prefix=SETTINGS.name + ".", suffix=".part")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(now, indent=1))
            for attempt in range(6):
                try:
                    os.replace(part, SETTINGS)
                    break
                except PermissionError:
                    if attempt == 5:
                        raise
                    time.sleep(0.05)
        finally:
            try:
                os.remove(part)   # gone after a move; a remove that fails must not hide why the save failed
            except OSError:
                pass
    return now


# What a changed file asks of a running player (#393, U6 of the plan in #330). none: nothing the worker or the page
# loads (the exe's own sources: a new exe comes as a release of its own, docs, tests, CI, notes); page: what the open
# page swaps in place; anything else, an unknown path included, is worker code and needs a restart.
COMPARE_MAX = 300   # files GitHub's compare lists at most
NONE_FOLDERS = ("desktop/windows/exe/", "docs/", "dev/", "tests/", ".github/", "experiments/")
NONE_FILES = (".gitignore", ".gitattributes")
PAGE_FOLDERS = ("ui/", "app/")


def classify(path):
    """"none", "page" or "worker" for one changed file, path relative to the root with forward slashes."""
    name = path.rsplit("/", 1)[-1]
    if path.startswith(NONE_FOLDERS) or name.startswith("test_") or name.endswith(".md") or path in NONE_FILES:
        return "none"
    if path == "player.html" or path.startswith(PAGE_FOLDERS):
        return "page"
    return "worker"


def needs_restart(files):
    """True when a changed file is code the running worker (or its key process) has loaded, or may have: an unknown
    kind of file counts as worker code (classify)."""
    return any(classify(f) == "worker" for f in files)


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
    # --no-renames: a moved file lists both its paths, so worker code moved into tests/ still counts as worker code
    files = git(root, "diff", "--name-only", "--no-renames", f"HEAD...origin/{BRANCH}").splitlines() if behind else []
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
    listed = cmp.get("files", [])
    files = [name for f in listed for name in (f.get("previous_filename"), f["filename"]) if name] or ["?"]
    if len(listed) >= COMPARE_MAX:   # GitHub lists at most this many: a worker file may be among the rest
        files.append("?")
    return {"current": current[:7], "latest": latest[:7], "latest_sha": latest, "behind": int(cmp.get("ahead_by") or 0),
            "subjects": subjects, "files": files}


class Deferred(Exception):
    """The moment passed while the update downloaded (a page started to sound): nothing was written."""


def apply_token(root, sha, still=None, before=None):
    """Write the commit the check saw, not whatever main is now: a newer main gets its own check and restart decision.
    still: asked after the download, right before the first write; False stops with Deferred and writes nothing.
    before: called right before the first write (hold_page)."""
    token = token_file(root).read_text(encoding="utf-8-sig").strip()
    archive = zipfile.ZipFile(io.BytesIO(api(f"zipball/{sha}", token, raw=True)))
    if still is not None and not still():
        raise Deferred
    if before is not None:
        before()
    write_tree(archive, root)
    (root / ".source-sha").write_text(sha, encoding="utf-8")


def write_tree(archive, root):
    """Write a GitHub zipball (one top folder) over root; data folders are never written. Only files whose bytes
    differ are written, so an unchanged file keeps its modification time: the page and its UI blocks swap when theirs
    moves (server.ui_version), and would otherwise swap after every update for nothing (#397). Returns how many files
    it wrote."""
    written = 0
    for info in archive.infolist():
        name = info.filename.split("/", 1)[1] if "/" in info.filename else ""
        if not name or info.is_dir() or name.startswith(KEEP) or ".." in name.split("/"):
            continue
        dest = root / name
        data = archive.read(info)
        try:
            if dest.stat().st_size == len(data) and dest.read_bytes() == data:
                continue
        except OSError:   # not there yet, or unreadable: write it
            pass
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".update")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        written += 1
    return written


# ---------------- shared ----------------

def status(root=HERE):
    with _lock:
        out = dict(_state)
    out["settings"] = settings()
    for inner in ("files", "queued", "restart_at", "restart_tries"):
        out.pop(inner, None)
    restart_error = out.pop("restart_error", "")
    out["error"] = out["error"] or restart_error   # the menu shows a restart still to retry
    try:   # the history never stops the update menu (#401)
        lines = history(root)
        out.update(history=lines[-HISTORY_SHOWN:], last_restart=last_restart(lines))
    except Exception:
        out.update(history=[], last_restart={})
    out["loaded_sha"] = _loaded["sha"]
    out["versions"] = versions()
    return out


def _backing_off(now=None):
    """A restart that failed waits for restart_at: a newer worker update does not restart before it either (U25)."""
    now = time.time() if now is None else now
    return _state["restart_due"] and now < _state["restart_at"]


def _page_sha():
    """The commit the folder holds, as the last check saw it, or as the worker started ("?" is unknown). Under _lock."""
    current = _state["current"]
    return current if current and current != "?" else _loaded["sha"]


def versions():
    """What the tray shows (#444): the commit the page runs and the worker runs, each with when it began, in seconds
    since the epoch. The page runs the files on disk, or the held ones while a worker update waits for its restart."""
    with _lock:
        held = _page["snap"] if _page["held"] else None
        page = ({"sha": held.get("sha", ""), "at": held.get("since", 0.0)} if held else
                {"sha": _page_sha(), "at": _page.get("since") or _loaded["at"]})
        return {"page": page, "worker": {"sha": _loaded["sha"], "at": _loaded["at"]}}


# ---------------- history (#401) ----------------

def _history_file(root):
    return root / "cache" / "update" / "history.jsonl"


def record(event, root=HERE, at=None, **fields):
    """One line in cache/update/history.jsonl: {"at": seconds since the epoch (now unless given), "event": event,
    **fields}. Best effort:
    any failure is swallowed, so a full disk or a locked file never stops an update or its restart. The helper calls it
    too, so it imports nothing of the player. The previous file is kept as history.jsonl.old past HISTORY_MAX."""
    try:
        entry = {"at": round(time.time() if at is None else at, 1), "event": event}
        entry.update(fields)
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        path = _history_file(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > HISTORY_MAX:
            os.replace(path, path.with_name("history.jsonl.old"))
        # The helper and the new worker may append at about the same moment; one write of a short line keeps them
        # whole in practice, and a line lost to that or to a move aside is the price of best effort.
        with open(path, "a", encoding="utf-8", errors="replace") as f:   # a lone surrogate in an error text: "?"
            f.write(line)
    except Exception:
        pass


def _since(began):
    """Seconds since `began`, for the history; None when they cannot be told."""
    try:
        return round(time.time() - began, 1)
    except Exception:
        return None


_tail = {"key": None, "lines": []}


def _plain(entry):
    """A line as record() writes it: a flat object with an event and a numeric time, whose values are text, numbers,
    true/false or null, and that goes out as UTF-8 again. Anything else came from a hand edit, and could make the
    answer fail (a lone surrogate) or the exe reject it (nesting past its limit of 100)."""
    if not isinstance(entry, dict) or "event" not in entry or type(entry.get("at")) not in (int, float):
        return False
    if any(not isinstance(k, str) or not (v is None or type(v) in (str, int, float, bool)) for k, v in entry.items()):
        return False
    try:
        json.dumps(entry, ensure_ascii=False).encode("utf-8")
    except Exception:
        return False
    return True


def _no_constant(name):
    raise ValueError(f"{name} is no JSON number")


NUMBER_MAX = 1e15   # a number of a history line beyond this is no time, count or duration: the line was edited by hand


def _finite(text, kind=float):
    """A number of a history line. One too big for a float (1e400) would come back as Infinity, which the exe rejects,
    and two huge times would subtract to it; a huge integer would not convert to a float at all."""
    number = kind(text)
    if not -NUMBER_MAX <= number <= NUMBER_MAX:   # also False for NaN
        raise ValueError(f"{text[:20]} is out of range")
    return number


def history(root=HERE):
    """The lines at the end of history.jsonl (its last HISTORY_TAIL bytes), oldest first; read again only when the
    file changed, since the exe asks every 10 seconds. A line that does not parse is left out."""
    path = _history_file(root)
    try:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        if _tail["key"] != key:
            with open(path, "rb") as f:
                f.seek(max(0, st.st_size - HISTORY_TAIL - 1))   # one byte more: a line that starts at the cut is kept
                # Only a newline ends a line: an error text may hold U+2028 or U+0085, which splitlines() splits at.
                # A "\r" that Windows writes before it is JSON whitespace.
                text = f.read().decode("utf-8", "replace").split("\n")
            if st.st_size > HISTORY_TAIL:
                text = text[1:]   # the first piece is cut, or empty when a line starts right at the cut
            lines = []
            for line in text:
                try:   # a hand-edited line may be deeply nested (RecursionError) or hold NaN, which the exe rejects
                    entry = json.loads(line, parse_constant=_no_constant, parse_float=_finite,
                                       parse_int=lambda text: _finite(text, int))
                except Exception:
                    continue
                if _plain(entry):
                    lines.append(entry)
            _tail.update(key=key, lines=lines)
        return list(_tail["lines"])
    except OSError:
        return []


def last_restart(lines):
    """The last update that restarted the worker, with what followed it: {from, to, trigger, applied_at, exit_at,
    helper_ok, serving_at, first_sound_at, down (seconds from the old worker's exit to the new one serving), retries
    (restarts that failed and were tried again)}. A step not recorded yet is left out; {} when no restart is known."""
    start = next((i for i in range(len(lines) - 1, -1, -1)
                  if lines[i].get("event") == "applied" and lines[i].get("restart")), None)
    if start is None:
        return {}
    applied = lines[start]
    out = {"from": applied.get("from", ""), "to": applied.get("to", ""), "trigger": applied.get("trigger", ""),
           "applied_at": applied.get("at"), "retries": 0}
    for entry in lines[start + 1:]:
        event, at = entry.get("event"), entry.get("at")
        if event == "applied":
            break
        if event == "restart_failed":
            out["retries"] += 1
        elif event == "exit" and "exit_at" not in out:
            out["exit_at"] = at
        elif event == "helper" and "helper_ok" not in out:
            out["helper_ok"] = bool(entry.get("ok"))
        elif event == "serving" and "serving_at" not in out:
            out["serving_at"] = at
        elif event == "first_sound" and "serving_at" in out and "first_sound_at" not in out:
            out["first_sound_at"] = at
    if isinstance(out.get("exit_at"), (int, float)) and isinstance(out.get("serving_at"), (int, float)):
        out["down"] = round(out["serving_at"] - out["exit_at"], 1)
    return {k: v for k, v in out.items() if v is not None}


def loaded():
    """The commit this worker started with (serving() reads it), for /api/ping: the restart helper tells by it that
    the new commit runs (#330 step 14, U11). Empty until the server listens."""
    return _loaded["sha"]


def loaded_sha(root=HERE):
    """The commit the folder holds as this worker starts: HEAD in a checkout, .source-sha or .payload-id otherwise."""
    try:
        if (root / ".git").exists():
            return git(root, "rev-parse", "--short=7", "HEAD", timeout=10)
        return source_sha(root)[:7]
    except Exception:
        return ""


def check(root=HERE):
    with _lock:
        busy = _state["busy"]
        if not busy:
            _state["busy"] = "check"
    if busy:   # still status(): the exe keeps this reply as its update state, and its menu reads the settings from it
        return status()
    try:   # mode() reads the token file too: a file in use must not leave busy set for ever (#386)
        m = mode(root)
        with _lock:
            _state["mode"] = m
        found = check_git(root) if m == "git" else check_token(root) if m == "token" else {}
        error = "" if m != "none" else "нет входа в GitHub (в меню трея: «GitHub (обновления): войти»)"
    except Exception as e:  # network, auth, git: shown in the bar, retried next round
        found, error = {}, f"{type(e).__name__}: {e}"[:200]
        _log("check " + error)
    with _lock:
        _state.update(found, error=error, checked=int(time.time()), busy="")
        _state["restart"] = needs_restart(_state.get("files") or []) or "?" in (_state.get("files") or [])
        queued, _state["queued"] = _state["queued"], False
    auto(root)
    with _lock:
        queued = queued and bool(_state["behind"])   # what auto() applied, or nothing found, leaves nothing to press
    if queued:   # the listener pressed while this check ran: serve the press now, on what it found
        return apply(root)
    return status()


def auto(root=HERE):
    """Apply what the settings allow: page-only changes at once, worker changes at the next track boundary."""
    s = settings()
    with _lock:
        if not _state["behind"]:
            _state.update(waiting=False, pressed=False)
            return
        if _state["error"]:
            # A failed check keeps a waiting update, pressed or automatic: the commit it saw is still known (#386).
            _state["waiting"] = _state["waiting"] or _state["pressed"]
            return
        if not _state["restart"]:
            go = "auto_web" if s["auto_web"] else "aggressive" if s["aggressive"] else ""
        elif s["aggressive"] and _clock["started"] is not None and not _backing_off():   # U25: now, mid-track too
            go = "aggressive_worker"
            _state.update(waiting=False, pressed=False)
        elif s["aggressive"]:   # not before the server listens (#368), nor in a failed restart's back-off: after_silence()
            go = ""
            _state["waiting"] = True
        else:
            go = ""
            _state["waiting"] = s["auto_core"] or _state["pressed"]   # applied by after_silence(), a press also by track_boundary()
    if go == "aggressive_worker":
        apply_now(root, why="aggressive")
    elif go:
        apply_now(root, restart=False, why=go)


def track_boundary(root=HERE):
    """Called by the player when a track ends or is skipped. Only a press of the button waits for this moment (#108,
    #325); an automatic update never applies here, because a skipped track may still sound (#318), and the boundary is
    no longer stamped for the exe's swap (#368)."""
    with _lock:
        ready = _state["waiting"] and _state["pressed"] and not _state["busy"]
        if ready:
            _state.update(waiting=False, pressed=False)
    if ready:
        threading.Thread(target=apply_now, args=(root,), kwargs={"why": "press_boundary"}, daemon=True).start()


def _look(now):
    """One look of the update loop: a look much later than LOOK means the computer slept, and the page's last report
    is stale rather than a pause, so the quiet clock starts again."""
    if _clock["awake"] is None or _clock["looked"] is None or now - _clock["looked"] > LOOK + SLEPT:
        _clock["awake"] = now
    _clock["looked"] = now


def booting(now=None):
    """The player's start: the update loop began less than BOOT_WINDOW ago and no page has reported sound to this
    worker yet. A worker update applied now delays the first sound by one worker start and cuts nothing."""
    now = time.time() if now is None else now
    started = _clock["started"]
    return started is not None and now - started < BOOT_WINDOW and not page_bus.ever_sounded()


def boot_ready(now=None):
    """booting(), and the worker has been up BOOT_GRACE seconds, so a page that kept playing across a restart has
    polled again and said so."""
    now = time.time() if now is None else now
    return booting(now) and now - _clock["started"] >= BOOT_GRACE


def quiet(now=None):
    """A moment a worker restart interrupts nothing, fail-safe: no page has reported sound for QUIET_FOR seconds of
    awake time, the worker has watched for QUIET_FOR seconds, no key command for KEY_QUIET seconds, and every open page
    can say it is silent (it has reported sound once to this worker and polled within POLL_FRESH seconds). With no
    page open it is quiet; any open page that has never reported sound blocks it."""
    now = time.time() if now is None else now
    started, awake = _clock["started"], _clock["awake"]
    if started is None or awake is None or now - awake < QUIET_FOR:   # awake never begins before started
        return False
    if page_bus.playing() or now - page_bus.last_key() < KEY_QUIET:
        return False
    return all(reported and polled < POLL_FRESH for polled, reported in page_bus.open_pages())


def pause_moment(now=None):
    """U3 (updater.rules.pause_moment): "pause" once every open page has reported the listener's pause for PAUSE_FOR
    seconds, "no_page" when no page is open and the worker has served that long, else "". Nothing waits on it before
    stage 5 of #330."""
    now = time.time() if now is None else now
    pages = page_bus.pauses()
    if not pages:
        started = _clock["started"]
        return "no_page" if started is not None and now - started >= PAUSE_FOR else ""
    if all(since is not None and not stalled and now - since >= PAUSE_FOR for since, stalled in pages):
        return "pause"
    return ""


def start_paused(now=None):
    """U19 (updater.rules.start_paused): a page starts paused only after a swap or reload this module made in the
    listener's reported pause (a lease from an exe that reports, or a host write) within START_PAUSED_WITHIN seconds.
    Never after a moment with no page open, so opening the window after login plays. False until stage 5 of #330
    records such a swap."""
    now = time.time() if now is None else now
    performed = _performed[0]
    if not performed or performed.get("kind") not in ("lease", "host_write") or performed.get("moment") != "pause":
        return False
    return now - performed.get("at", float("-inf")) <= START_PAUSED_WITHIN


def after_silence(root=HERE):
    """The update loop calls this every LOOK seconds. A pressed update applies once no page has sounded for
    page_bus.PLAYED_FOR seconds (the listener paused, or closed the window). An automatic worker update (auto_core)
    applies at the player's start (boot_ready) or at a quiet moment (quiet)."""
    now = time.time()
    _look(now)
    aggressive = settings()["aggressive"]
    heard = page_bus.first_sound()
    if _loaded["at"] and not _loaded["sounded"] and heard:   # recorded at the next look, stamped when it was heard
        _loaded["sounded"] = True
        # The server listens a moment before serving() runs: a page heard in that moment counts as heard at once.
        record("first_sound", root, at=max(heard, _loaded["at"]), after=round(max(0.0, heard - _loaded["at"]), 1))
    with _lock:
        due = _state["restart_due"] and not _state["busy"] and now >= _state["restart_at"]
        moment = "boot" if due and boot_ready(now) else "quiet" if due and quiet(now) else ""
        if due and not moment and aggressive and _clock["started"] is not None:
            moment = "aggressive"   # U25: the retry keeps its back-off, but no longer waits for silence
        if moment:
            _state.update(restart_due=False, busy="restart", restart_error="")
        due = bool(moment)
        tries = _state["restart_tries"]
    if due:
        record("restart_retry", root, trigger=moment, tries=tries)
        _restart(root)
        return
    with _lock:
        waiting, pressed, busy = _state["waiting"], _state["pressed"], _state["busy"]
    if not waiting or busy:
        return
    if pressed:
        if page_bus.playing():
            return
        still, why = None, "press_silence"
    elif not (aggressive or settings()["auto_core"]):
        return
    elif boot_ready(now):
        still, why = booting, "boot"   # a page that starts to sound while the update downloads stops it before the write
    elif quiet(now):
        still, why = quiet, "quiet"
    elif aggressive and _clock["started"] is not None and not _backing_off(now):   # U25: boot and quiet keep their names
        still, why = None, "aggressive"
    else:
        return
    with _lock:
        ready = _state["waiting"] and _state["pressed"] == pressed and not _state["busy"]
        if ready:
            _state.update(waiting=False, pressed=False)
    if ready:
        apply_now(root, still=still, why=why)


def apply(root=HERE):
    """The button of exes before #486: "Обновить сейчас" in their update menu (POST /api/update {action: apply}). An update that
    restarts the worker waits, while a page plays, for the next track boundary (track_boundary, or after_silence once
    the music has stopped), as auto_core does, whatever auto_core says. It is downloaded and written only then: written
    now, the open page would swap to the new code and talk to the old worker for the rest of the track (#109). A press
    while a check runs is kept and served when the check ends (#386)."""
    with _lock:
        if _state["busy"] == "check":
            _state["queued"] = True
            during_check = True
        else:
            during_check = False
    if during_check:
        return status()
    if mode(root) == "token" and not _state["latest_sha"]:
        check(root)   # no check since the worker started: learn which commit to write and whether it needs a restart
        if not _state["latest_sha"] or not _state["behind"]:
            return status()   # the check failed, found nothing new, or auto() has already applied it
    with _lock:
        restarts = _state["behind"] and _state["restart"] and not _state["busy"]
    if restarts and page_bus.playing() and not settings()["aggressive"]:
        with _lock:
            _state.update(waiting=True, pressed=True)
        _log("update waits for the end of the track")
        return status()
    return apply_now(root, why="press")


def apply_now(root=HERE, restart=None, still=None, why=""):
    """Download, write and, when needed, restart, now. restart None: restart the worker only when the update changes
    code it runs. Its callers come after a check: apply() makes sure of one in a token folder. still: asked right
    before the first write; False leaves everything as it was and the update waiting for the next moment. why: what
    started it, for the history (auto_web, aggressive, boot, quiet, press, press_boundary, press_silence)."""
    with _lock:
        busy = _state["busy"]
        if not busy:
            _state["busy"] = "apply"
        sha = _state["latest_sha"]
        was, files = _state["current"], list(_state["files"] or [])
        will_restart = restart if restart is not None else _state["restart"]
        held_before = _page["held"]
    if busy:
        return status()
    began = time.time()
    try:
        m = mode(root)
        if m == "git":
            if still is not None and not still():
                raise Deferred
            if will_restart:
                hold_page(root)
            apply_git(root)
        elif m == "token":
            apply_token(root, sha, still, before=(lambda: hold_page(root)) if will_restart else None)
        else:
            raise RuntimeError("no github-token.txt")
        _log(f"updated to {BRANCH} ({m})")
    except Deferred:
        with _lock:
            _state.update(busy="", waiting=True)
        _log("update waits: music started before it was written")
        record("deferred", root, trigger=why, to=_state["latest"])
        return status()
    except Exception as e:
        _release_if_untouched(root, held_before)
        with _lock:
            _state.update(error=f"{type(e).__name__}: {e}"[:200], busy="")
        _log("apply " + _state["error"])
        record("failed", root, trigger=why, to=_state["latest"], error=_state["error"])
        return status()
    with _lock:
        if restart is None:
            restart = _state["restart"]
        now = _state["latest"] or _state["current"]
        _state.update(behind=0, subjects=[], files=[], error="", waiting=False, pressed=False,
                      busy="restart" if restart else "", current=now, restart=False)
        if restart:   # a new restart: a failure of it counts its retries from the first again
            _state.update(restart_due=False, restart_error="", restart_tries=0)
    kind = "worker" if restart else "page" if any(classify(f) == "page" for f in files) else "none"
    if kind != "worker" and not page_held():   # the page's commit moved, its files too for a page update
        with _lock:
            _page["since"] = time.time()
    record("applied", root, kind=kind, trigger=why, mode=m, restart=bool(restart), took=_since(began),
           **{"from": was, "to": now})
    if restart:
        try:
            threading.Thread(target=_restart, args=(root,), daemon=True).start()
        except Exception as e:   # no thread to start: busy must not stay "restart" for ever
            _restart_failed(e, root)
    return status()


def _restart(root=HERE):
    """restart_worker, and when its helper does not start, an updater that goes on: busy is cleared, the error shown,
    and the restart tried again at the player's start or the next quiet moment (after_silence), since the new files
    are written (#386). Until then status() shows the error: the new files are not running yet."""
    try:
        restart_worker()
    except Exception as e:
        _restart_failed(e, root)


def _restart_failed(e, root=HERE):
    error = f"restart: {type(e).__name__}: {e}"[:200]
    with _lock:
        tries = _state["restart_tries"] + 1
        _state.update(busy="", restart_due=True, restart_error=error, restart_tries=tries,
                      restart_at=time.time() + min(EVERY, RETRY_FIRST * 2 ** (tries - 1)))
    _log(error)
    record("restart_failed", root, error=error, tries=tries)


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
    rule for good (no silence clamp, no drain, taps that raise the gain alone)."""
    try:
        from volume import owner
        running = owner.running()
        if running is not None and not running.unretire():
            _log("restart: the volume owner did not answer the undo")
    except Exception as e:
        _log(f"restart: volume owner {type(e).__name__}: {e}"[:200])


HEARTBEAT = Path("cache") / "update" / "helper.heartbeat"   # updater.boot.HEARTBEAT (tests/updater/test_helper.py)
HELPER_GO = Path("cache") / "update" / "helper.go"   # updater.helper.GO: the pid of the worker the helper replaces
HEARTBEAT_WAIT = 30    # seconds the old worker waits for a staged restart's helper to beat before it gives up (U10)
HEARTBEAT_LIVE = 15    # updater.rules.HEARTBEAT_LIVE: a heartbeat younger than this is a helper at work


def helper_beats(root=HERE, since=0.0, wait=HEARTBEAT_WAIT, clock=time.time, sleep=time.sleep, pid=None):
    """U10: True once this worker's own helper beats: cache/update/helper.go names this worker's pid (the helper writes
    it once it holds the mark, updater.helper.GO), and cache/update/helper.heartbeat has been touched at or after
    `since` (less a second of rounding) and is fresh. Another start's heartbeat alone does not count. Waits `wait`
    seconds at most."""
    pid = os.getpid() if pid is None else pid
    end = clock() + wait
    while True:
        try:
            touched = os.stat(root / HEARTBEAT).st_mtime
            mine = (root / HELPER_GO).read_text(encoding="ascii").strip() == str(pid)
        except (OSError, ValueError):
            touched, mine = None, False
        now = clock()
        if mine and touched is not None and touched >= since - 1 and now - touched < HEARTBEAT_LIVE:
            return True
        if now >= end:
            return False
        sleep(0.25)


def restart_worker(root=HERE, stage=None):
    """Start a detached helper that waits for this worker's lock to free and starts the worker again, then exit.
    stage: a finished stage folder (updater/stage.py) that the helper swaps in once this worker has exited (#330 step
    14, U9); this worker then exits only after the helper's heartbeat (U10), and without it leads again and raises, so
    the restart is retried later. Nothing passes a stage before the switch (step 19)."""
    _retire_volume_owner()
    try:
        time.sleep(1)   # let the HTTP answer leave, and the page store what the volume owner published
        cmd = [sys.executable, "-X", "utf8", "-B", str(root / "updates.py"), "restart", str(os.getpid())]
        if stage is not None:
            cmd += ["--stage", str(stage)]
        exe = Path(sys.executable)
        if exe.name.lower() == "python.exe" and (exe.parent / "pythonw.exe").exists():
            cmd[0] = str(exe.parent / "pythonw.exe")
        flags = (NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        spawned = time.time()
        subprocess.Popen(cmd, cwd=root, creationflags=flags, close_fds=True)
        if stage is not None and not helper_beats(root, spawned):
            raise RuntimeError(f"the helper gave no heartbeat in {HEARTBEAT_WAIT} s")
        record("exit", root, pid=os.getpid())
    except Exception as e:
        # The helper did not start (a blocked or missing pythonw) or, for a stage, never beat: this worker runs on, so
        # its volume owner leads again.
        _log(f"restart: the helper did not start: {type(e).__name__}: {e}"[:200])
        _unretire_volume_owner()
        raise
    os._exit(0)


def serving(root=HERE):
    """The worker's server listens: pages can poll it from now on, so the player's start (BOOT_GRACE) and the quiet
    minute count from here. Before this the database preparation can take long, and a page that keeps playing gets no
    answer, so no automatic worker update applies (worker.run calls this after the server opened, #368). It records the
    commit this worker loaded (#401)."""
    now = time.time()
    _clock.update(started=now, awake=now, looked=now)
    _loaded.update(sha=loaded_sha(root), at=now, sounded=False)
    record("serving", root, sha=_loaded["sha"], pid=os.getpid())


def watch(root=HERE):
    """Worker thread: check at once (the player's start, #368) and every EVERY seconds; in between, every LOOK seconds,
    apply a waiting update when its moment has come (after_silence). A check that failed in the first BOOT_WINDOW
    (no network yet) runs again at the next look, so the start does not miss an update for a whole session."""
    def starting():
        started = _clock["started"]   # BOOT_WINDOW counts from the server's start, as booting() does
        return started is None or time.time() - started < BOOT_WINDOW

    def safely(step):
        """One round's step: an error is logged and the loop goes on, so the updater never stops for good (#386)."""
        try:
            step(root)
        except Exception as e:
            _log(f"{step.__name__}: {type(e).__name__}: {e}"[:200])

    def every():
        """U25: AGGRESSIVE_EVERY with aggressive updates on, else EVERY."""
        try:
            return AGGRESSIVE_EVERY if settings()["aggressive"] else EVERY
        except Exception:
            return EVERY

    def loop():
        while True:
            safely(check)
            safely(after_silence)
            looks = 0
            while looks < every() // LOOK:   # read at every look: the checkbox takes effect at the next look
                time.sleep(LOOK)
                looks += 1
                with _lock:
                    failed = bool(_state["error"])
                if failed and starting():
                    safely(check)
                safely(after_silence)
    threading.Thread(target=loop, daemon=True, name="updates").start()


def sync_packages(python=None, root=HERE, log=None):
    """The exe's own Python (docs/adr/0005): an update may have changed desktop/windows/runtime-lock.json. Bring the
    packages to it while no worker runs. Returns how many were installed. A failure is logged and the worker starts
    with the packages it has; the exe tries again at its next start. log: where its lines go (the restart helper keeps
    its own log and never imports music)."""
    log = log or _log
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
            log("packages installed: " + ", ".join(f"{item['name']} {item['version']}" for item in done))
        return len(done)
    except Exception as error:   # no network, a file in use: play with what is there
        log(f"packages not updated: {type(error).__name__}: {error}")
        return 0


# ---------------- the restart helper (updates.py restart <pid>) ----------------
# It runs while no worker does, so when it fails the player stays silent until the listener starts it again (#294).
# It imports neither music nor anything that does: loading the player here could fail on the very update it applies.

HELPER_WAIT = 180      # seconds it waits for the old worker's process to end and its lock to free
START_WAIT = 300       # seconds it waits for the new worker to answer (its database preparation comes first, #89)
PING = "http://127.0.0.1:8791/api/ping"


def _helper_log(msg, root=HERE):
    """cache/update/helper.log, a line per step; the previous log is kept as helper.log.old once it passes 256 KB."""
    try:
        folder = root / "cache" / "update"
        folder.mkdir(parents=True, exist_ok=True)
        log = folder / "helper.log"
        if log.exists() and log.stat().st_size > 256 * 1024:
            os.replace(log, folder / "helper.log.old")
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {msg}\n")
    except OSError:
        pass


def _pid_alive(pid):
    """Whether the process still runs. A pid that is no number (an older caller passed none) runs no longer."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel.OpenProcess(0x1000 | 0x00100000, False, pid)   # QUERY_LIMITED_INFORMATION | SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 5   # access denied: it runs; anything else: it is gone
        try:
            return kernel.WaitForSingleObject(handle, 0) == 0x102   # WAIT_TIMEOUT: still running
        finally:
            kernel.CloseHandle(handle)
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat.rsplit(")", 1)[1].split()[0] not in ("Z", "X")   # a zombie has ended
    except (OSError, IndexError):
        pass
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _ping():
    """The worker's /api/ping answer, or None. No proxy: it is this machine."""
    from urllib.request import ProxyHandler, build_opener
    try:
        with build_opener(ProxyHandler({})).open(PING, timeout=3) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _ours(answer, pid, root=HERE):
    if not isinstance(answer, dict) or answer.get("pid") != pid:
        return False
    try:
        return os.path.normcase(str(Path(answer.get("root", "")).resolve())) == os.path.normcase(str(root.resolve()))
    except (OSError, ValueError):
        return False


def _start_worker(log, root=HERE, tries=2):
    """Start music.py ensure-worker and wait until it answers /api/ping with this folder and its own pid. A start that
    exits with an error is tried once more; one that exits cleanly found another worker running. A slow start is
    never killed. Its std handles are not redirected, as the exe starts it: a hidden worker with no stdout writes its
    errors to cache/worker.err and keeps its child processes' consoles hidden (worker._prepare_process,
    desktop.hide_child_consoles), both of which a redirected handle would turn off."""
    import desktop
    flags = NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0)
    for attempt in range(1, tries + 1):
        try:
            child = subprocess.Popen([sys.executable, "-X", "utf8", "-B", str(root / "music.py"), "ensure-worker"],
                                     cwd=root, creationflags=flags, close_fds=True)
        except OSError as error:   # pythonw missing or locked for a moment: that try failed
            log(f"restart: the worker did not start (try {attempt}): {error}")
            time.sleep(1)
            continue
        log(f"restart: started the worker (try {attempt}), pid {child.pid}")
        end = time.monotonic() + START_WAIT
        while time.monotonic() < end:
            if _ours(_ping(), child.pid, root):
                log("restart: the new worker answers")
                return True
            code = child.poll()
            if code == 0:
                running = desktop.is_locked(str(root / "cache" / "worker.lock"))
                log("restart: another worker runs" if running else "restart: the worker ended at once without an error")
                return running
            if code is not None:
                log(f"restart: the worker exited with {code} (see cache/worker.err)")
                break
            time.sleep(1)
        else:
            log(f"restart: the new worker has not answered in {START_WAIT} s; it is left running")
            return False
    return False


def _restart_main(pid, root=HERE, log=None, stage=None):
    """The helper: wait for the old worker's process to end and its lock to free (HELPER_WAIT), hold the lock while the
    packages install, then start the new worker and wait for it to answer. A lock still held after the wait means
    another worker runs, so it starts nothing. With a stage it is the transaction of updater/helper.py instead: it
    writes the stage once the old worker is gone, checks the new worker's health and rolls back (#330 step 14). Its
    result goes into the history (#401), whatever happens."""
    began, ok, fields = time.time(), False, {}
    try:
        if stage:
            done = _restart_staged(pid, Path(stage), root, log or (lambda msg: _helper_log(msg, root)))
            fields = {k: done[k] for k in ("result", "reason") if k in done}
            ok = done.get("result") == "healthy"
        else:
            ok = _restart_steps(pid, root, log)
        return ok
    finally:
        record("helper", root, ok=bool(ok), old_pid=str(pid or ""), took=_since(began), **fields)


def _wait_old(pid, root, log):
    """True once the old worker's process has ended and its lock is free, or the lock is free when HELPER_WAIT is
    over (Windows may have given its pid to another process by then)."""
    import desktop
    lock = str(root / "cache" / "worker.lock")
    end = time.monotonic() + HELPER_WAIT
    while time.monotonic() < end:
        try:
            if not (_pid_alive(pid) or desktop.is_locked(lock)):
                return True
        except OSError as error:
            log(f"restart: could not look at the old worker: {error}")
            return True
        time.sleep(0.25)
    try:
        return not desktop.is_locked(lock)
    except OSError:
        return True


def _take_lock(root, log):
    """The worker lock, held, as a release callable; None while a worker holds it. A lock file that cannot be opened
    raises OSError: the staged restart then writes nothing (updater.helper._lock) and starts what the folder holds."""
    import desktop
    held = desktop.single_instance(str(root / "cache" / "worker.lock"))
    if held is None:
        return None

    def release():
        try:
            desktop.unlock_handle(held)   # Windows lets a closed file's lock go only after a while
        except Exception:
            pass
        held.close()
    return release


def _lock_held(root):
    import desktop
    return desktop.is_locked(str(root / "cache" / "worker.lock"))


def _spawn_worker(root, log):
    flags = NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        child = subprocess.Popen([sys.executable, "-X", "utf8", "-B", str(root / "music.py"), "ensure-worker"],
                                 cwd=root, creationflags=flags, close_fds=True)
    except OSError as error:
        log(f"restart: the worker did not start: {error}")
        return None
    log(f"restart: started the worker, pid {child.pid}")
    return child


def _stop_worker(child, log):
    """Make sure a worker the helper started is gone before the folder is put back (U11)."""
    if child.poll() is None:
        try:
            child.kill()
        except OSError as error:
            log(f"restart: could not stop worker {child.pid}: {error}")
    try:
        child.wait(10)
    except Exception:
        log(f"restart: worker {child.pid} has not ended 10 s after it was stopped")


def _restart_staged(pid, stage, root, log):
    sys.path.insert(0, str(root))
    from updater import helper   # a failed import raises before the old worker is told to go, so it stays (U10)
    host = helper.Host(old_gone=lambda: _wait_old(pid, root, log), take_lock=lambda: _take_lock(root, log),
                       packages=lambda: sync_packages(root=root, log=log), start=lambda: _spawn_worker(root, log),
                       ping=_ping, stop=lambda child: _stop_worker(child, log), log=log,
                       locked=lambda: _lock_held(root))
    log(f"restart: waiting for worker {pid or '(none named)'} to write {stage}")
    try:
        return helper.run(root, pid, stage, host)
    except Exception as error:   # the helper must start a worker whatever happens: silence is the worst outcome
        log(f"restart: the transaction failed: {type(error).__name__}: {error}; starting the worker")
        return {"result": "error", "reason": f"{type(error).__name__}", "started": _start_worker(log, root)}


def _restart_steps(pid, root, log):
    log = log or (lambda msg: _helper_log(msg, root))
    sys.path.insert(0, str(root))
    import desktop
    lock = root / "cache" / "worker.lock"
    log(f"restart: waiting for worker {pid or '(none named)'}")
    # A pid Windows gave to another process since the old worker ended keeps this wait going to its end: silence for
    # HELPER_WAIT, never for good.
    end = time.monotonic() + HELPER_WAIT
    while time.monotonic() < end:
        try:
            if not (_pid_alive(pid) or desktop.is_locked(str(lock))):
                break
        except OSError as error:
            log(f"restart: could not look at the old worker: {error}")
            break
        time.sleep(0.25)
    try:
        held = desktop.single_instance(str(lock))
    except OSError as error:   # the lock file cannot be opened: start anyway, ensure-worker finds a running worker
        log(f"restart: could not take the worker lock ({error}); starting the worker without the packages step")
        return _start_worker(log, root)
    if held is None:
        log(f"restart: the worker lock is still held after {HELPER_WAIT} s: a worker runs, so none is started")
        return False
    try:
        try:
            if _pid_alive(pid):
                log(f"restart: worker {pid} still runs after {HELPER_WAIT} s but holds no lock; going on")
        except OSError:
            pass
        try:
            sync_packages(root=root, log=log)
        except Exception as error:   # it catches its own failures; anything else must not stop the start
            log(f"restart: packages step failed: {type(error).__name__}: {error}")
    finally:
        try:
            desktop.unlock_handle(held)   # Windows lets a closed file's lock go only after a while
        except Exception:
            pass
        held.close()
    return _start_worker(log, root)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "restart":
        rest = sys.argv[2:]
        stage = rest[rest.index("--stage") + 1] if "--stage" in rest[:-1] else None
        if stage is not None:
            del rest[rest.index("--stage"):rest.index("--stage") + 2]
        _restart_main(rest[0] if rest else "", stage=stage)
    else:
        print(json.dumps(check(), ensure_ascii=False, indent=1))
