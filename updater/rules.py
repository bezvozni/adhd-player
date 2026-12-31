"""The update rules (#330, #412): the decisions of the update module as pure functions.

No I/O, no clock, no threads, no randomness: every time is an argument (seconds, as time.time() gives them), every
fact about pages, keys, files and processes comes in as plain values, and every function only returns. The adapters
(source, stage, swap, recover, helper, owner) do the rest. The rule numbers are the plan's in #330; each rule has a
pinned test in tests/updater/test_rules.py, invariant walks in test_rules_invariants.py check them from the plan
alone, and tests/updater/test_mutations.py fails when breaking any one of them passes every test.

This step covers U1, U2/U2a, U3, U5-U8, U11-U15, U17-U21, U24 and U25 (aggressive updates, #444). The rest are
adapters' duties (U2b exit, U4 prepare first, U9/U10 the helper's order, U16 the snapshot, U22 old clients, U23 the
history), which their own steps test;
U3's cap on a resume that starts paused waits for the page's pause reports (stage 4).
"""

import re

# U1 quiet
LOOK = 10              # seconds between two looks of the update loop (today's updates.py; at the switch it follows
                       # the owner's tick, the plan's "tick gap over 3 s")
SLEPT = 3              # a look this much later than LOOK means the computer slept: the quiet clock starts again
QUIET_FOR = 60         # no sound reported, and the worker awake and watching, for this many seconds
KEY_QUIET = 10         # no key command for this many seconds
POLL_FRESH = 30        # every open page has polled within this many seconds (it polls at least every 25 s)

# U2a boot
BOOT_GRACE = 8         # a page that kept playing across a worker restart polls again within this (it retries every 3 s)
BOOT_WINDOW = 180      # a worker update found this early, before any page has reported sound, applies at once

# U3 the moments of an exe swap, a page reload and a package install
PAUSE_FOR = 60         # every open page has reported the listener's pause for this long, or no page is open this long

# U11 health
HEALTH_ALIVE = 120     # a new worker that answers as itself is healthy after it stayed up this long
HEALTH_GIVE_UP = 600   # no answer for this long (or 3 times the p90 of measured restarts, if longer) is a failure
HEALTH_P90_TIMES = 3

# U12 quarantine
QUARANTINE_FOR = 24 * 3600   # a commit whose worker crashed is not tried again for this long, unless update-now

# U13 recovery
HEARTBEAT_LIVE = 15    # a restart helper whose heartbeat is younger than this is alive: recovery waits for it

# U14 busy
BUSY_MAX = {"check": 120, "download": 1800, "write": 300, "restart": 900}

# U15 back-off
BACKOFF = (60, 120, 300, 600)   # seconds before the next try after 1, 2, 3, 4 or more failures in a row
FAILING_SHOWN = 3600            # checks failing this long shows in the status

# U17 boundary_at
BOUNDARY_EVERY = 300           # while a pause lasts, boundary_at moves again every this many seconds
BOUNDARY_AFTER_RESTART = 300   # and never this soon after a worker restart

# U18 the exe's own swap
DEAD_S = 300           # a new exe swaps itself after this long with no worker answer and no live helper or lease
LEASE_MAX = 180        # a swap-begin lease blocks worker swaps for at most this long

# U19 start paused
START_PAUSED_WITHIN = 120   # a swap or reload the module made in the listener's pause this recently starts paused

# U25 aggressive updates (#444): the listener's tray checkbox; every update applies as soon as it is seen
CHECK_EVERY = 600       # seconds between two checks of main
AGGRESSIVE_EVERY = 60   # and with aggressive updates on

# U21 spacing
RESTART_SPACING = 600  # two worker restarts at least this far apart, unless the second is a rollback

# U8 backups
BACKUPS_KEPT = 3

# U24 never written by an update
KEEP = ("cache/", "auth/", "state/", "library/", "browser/", "runtime/", "webview/", "models/", ".git/")

# U6 classes of a changed file
NONE_FOLDERS = ("desktop/windows/exe/", "docs/", "dev/", "tests/", ".github/", "experiments/")
NONE_FILES = (".gitignore", ".gitattributes")
PAGE_FOLDERS = ("ui/", "app/")
PACKAGES_FILES = ("desktop/windows/runtime-lock.json",)
TRACK_EVENTS = ("early", "alt_x", "end")   # never a moment by themselves (#318)
LIVE_HOST = re.compile(r'<script id="live-host">(.*?)</script>', re.S)


# U1 ---------------------------------------------------------------------------------------------------------------

def awake_since(now, awake, looked):
    """When the quiet clock began after this look: a first look, or one much later than LOOK (the computer slept, and
    the page's last report is stale rather than a pause), starts it again at `now`."""
    if awake is None or looked is None or now - looked > LOOK + SLEPT:
        return now
    return awake


def can_report(page):
    """A page counts as able to say it is silent only after it has sent an explicit report this worker's life and its
    last poll is fresh. `page` is (seconds since its last poll, reported)."""
    polled, reported = page
    return reported and polled < POLL_FRESH


def quiet(now, started, awake, last_sound, last_key, hold_open, pages):
    """U1: a moment a worker restart interrupts nothing, fail-safe. No page has reported sound for QUIET_FOR seconds of
    awake time, this worker has watched QUIET_FOR seconds, no key command for KEY_QUIET seconds, no hold of the volume
    key is open, and every open page can report silence (can_report). With no page open it is quiet. `last_sound` and
    `last_key` are times or None for never."""
    if started is None or awake is None:
        return False
    if now - started < QUIET_FOR or now - awake < QUIET_FOR:
        return False
    if last_sound is not None and now - last_sound < QUIET_FOR:
        return False
    if last_key is not None and now - last_key < KEY_QUIET:
        return False
    if hold_open:
        return False
    return all(can_report(page) for page in pages)


# U2, U2a ----------------------------------------------------------------------------------------------------------

def booting(now, started, ever_sounded):
    """The player's start: the worker began less than BOOT_WINDOW ago and no page has reported sound to it yet."""
    return started is not None and now - started < BOOT_WINDOW and not ever_sounded


def boot_ready(now, started, ever_sounded):
    """booting(), and the worker has been up BOOT_GRACE seconds, so a page that kept playing across a restart has
    polled again and said so."""
    return booting(now, started, ever_sounded) and now - started >= BOOT_GRACE


def worker_moment(is_boot_ready, is_quiet, event=None, aggressive=False):
    """U2: "boot", "quiet" or "" (not now) for a worker update. A track event (early, alt_x, end) is never a moment by
    itself: the owner hardly ever pauses, so the start is the main moment, and a skipped track may still sound. `event`
    is taken and never read, on purpose: the callers may pass it, and it changes nothing. U25: with aggressive updates
    on, every moment that is neither is "aggressive": the update applies now, mid-track too."""
    if is_boot_ready:
        return "boot"
    if is_quiet:
        return "quiet"
    if aggressive:
        return "aggressive"
    return ""


# U3 ---------------------------------------------------------------------------------------------------------------

def pause_moment(now, worker_up, pages):
    """U3: "pause", "no_page" or "" for an exe swap, a live-host reload or a package install. Every open page has
    reported the listener's pause for PAUSE_FOR seconds ("pause"), or no page is open and the worker has been up that
    long ("no_page"). A stall is not a pause. `pages` holds (paused_since or None, stalled) for each open page."""
    if not pages:
        return "no_page" if worker_up is not None and now - worker_up >= PAUSE_FOR else ""
    for paused_since, stalled in pages:
        if stalled or paused_since is None or now - paused_since < PAUSE_FOR:
            return ""
    return "pause"


# U6 ---------------------------------------------------------------------------------------------------------------

def live_host(html):
    """The text of <script id="live-host"> in a player.html, or None when it has none: what every open page compares
    after an update, and reloads on when it differs."""
    found = LIVE_HOST.search(html)
    return found.group(1) if found else None


def host_changed(old_html, new_html):
    return live_host(old_html) != live_host(new_html)


def classify(path, host_differs=False):
    """U6: "none", "page", "host", "packages" or "worker" for one changed file, relative to the root with forward
    slashes. none: nothing the worker or the page loads; page: swapped in place by the open page; host: player.html
    with another live host, so every open page reloads; packages: the runtime's lock, installed in the transaction;
    anything else, an unknown path included, is worker code."""
    name = path.rsplit("/", 1)[-1]
    if path in PACKAGES_FILES:
        return "packages"
    if path.startswith(NONE_FOLDERS) or name.startswith("test_") or name.endswith(".md") or path in NONE_FILES:
        return "none"
    if path == "player.html":
        return "host" if host_differs else "page"
    if path.startswith(PAGE_FOLDERS):
        return "page"
    return "worker"


def classes(paths, host_differs=False):
    """The set of classes a change asks for, "none" left out."""
    return frozenset(classify(p, host_differs) for p in paths) - {"none"}


def needs_restart(kinds):
    """A worker change or a package install needs the restart transaction."""
    return "worker" in kinds or "packages" in kinds


def needs_pause(kinds):
    """A live-host reload or a package install waits for a U3 moment."""
    return "host" in kinds or "packages" in kinds


# U5, U7 -----------------------------------------------------------------------------------------------------------

def page_in_place(kinds):
    """U5/U7: a page update is written in place as soon as it is staged, also while music plays, only when nothing
    else waits in the same commits: a page change behind a pending worker change (or a reload) waits for it."""
    return kinds == {"page"}


def write_order(paths):
    """U7: ui/ and app/ first, player.html last, every other file between them, each group in path order."""
    def rank(path):
        if path.startswith(PAGE_FOLDERS):
            return 0
        if path == "player.html":
            return 2
        return 1
    return sorted(paths, key=lambda p: (rank(p), p))


# U8, U24 ----------------------------------------------------------------------------------------------------------

def writable(path):
    """U24: an update never writes KEEP or runtime/ (package installs go through their own install lock). A path must
    be plain: relative, forward slashes, no empty, "." or ".." part, no drive, no part ending in a dot or a space and
    nothing but ASCII (Windows strips those ends and folds case, so "state./x" or "STATE/x" would land in state/); KEEP is
    compared without case."""
    parts = path.split("/")
    if "\\" in path or ":" in path or not path.isascii() or any(part in ("", ".", "..") for part in parts):
        return False
    if any(part.endswith((".", " ")) for part in parts):
        return False
    return not path.lower().startswith(KEEP)


def exact_writes(previous_manifest, new_files, current):
    """U8: (writes, deletes). `new_files` and `current` map paths to content hashes, the staged commit's and what the
    disk holds now. Only files whose bytes differ are written; only files in the previous manifest that the new
    commit no longer has are deleted, never a file the update did not bring; nothing in KEEP either way. Windows
    folds case: a path the new commit has under another case is never deleted (it is the same file there), and the
    new name is written, so the disk follows the commit."""
    folded = {p.casefold(): p for p in new_files}
    renamed = {folded[p.casefold()] for p in previous_manifest if p not in new_files and p.casefold() in folded}
    writes = sorted(p for p, h in new_files.items() if (current.get(p) != h or p in renamed) and writable(p))
    deletes = sorted(p for p in previous_manifest
                     if p not in new_files and p.casefold() not in folded and p in current and writable(p))
    return writes, deletes


FINISH_ORDER = (".source-manifest", ".source-sha")   # U8: written after every file, .source-sha last


def backups_to_drop(names):
    """U8: the backups beyond the newest BACKUPS_KEPT. Names sort by time (they start with a sortable timestamp)."""
    return sorted(names)[:-BACKUPS_KEPT] if len(names) > BACKUPS_KEPT else []


# U11, U12 ---------------------------------------------------------------------------------------------------------

def give_up_after(p90=None):
    """U11: how long a new worker may take to answer before that counts as a failure."""
    return max(HEALTH_GIVE_UP, HEALTH_P90_TIMES * p90) if p90 else HEALTH_GIVE_UP


def answers_as_new(answer, old_pid, root, sha):
    """U11: /api/ping answered by a new process of this root that has loaded the new commit."""
    return (answer is not None and answer.get("pid") not in (None, old_pid) and answer.get("root") == root
            and answer.get("loaded_sha") == sha)


def health(now, started_at, answered_since, exited, traceback, p90=None):
    """U11: (verdict, reason) for a new worker the helper started at `started_at`. Verdicts: "wait", "alive" (it
    answers as new since `answered_since`), "healthy" (and has stayed up HEALTH_ALIVE), "rollback". Roll back only on
    evidence of failure: the process exited ("exited"), a traceback in worker-start.err ("traceback"), or no answer
    after give_up_after ("timeout"). A slow start that still answers in time is never rolled back."""
    if exited:
        return "rollback", "exited"
    if traceback:
        return "rollback", "traceback"
    if answered_since is not None:
        return ("healthy", "") if now - answered_since >= HEALTH_ALIVE else ("alive", "")
    if now - started_at >= give_up_after(p90):
        return "rollback", "timeout"
    return "wait", ""


def rollback_action(mode):
    """U11: a token-mode player restores its backup; a git checkout is never reset, the helper only logs."""
    return "log" if mode == "git" else "restore"


def quarantines(reason):
    """U12: only a crash quarantines the commit, never a timeout."""
    return reason in ("exited", "traceback")


def quarantine(now, sha):
    return {"sha": sha, "until": now + QUARANTINE_FOR}


def quarantined(now, entry, sha, update_now=False):
    """U12: `sha` is held back by `entry` until it expires; state/update-now clears it at once."""
    return bool(entry) and not update_now and entry.get("sha") == sha and now < entry.get("until", 0)


# U13 --------------------------------------------------------------------------------------------------------------

def recover_action(journal, root, heartbeat_age):
    """U13: what `updates.py recover` and music.py's first lines do with a swap journal: "none", "wait" (a live helper
    is still at work), "finish" (every file is written, only the manifest and .source-sha are left) or "undo". The
    journal's phases: "begun" (files are being written), "written" (every file is written) and "done"; any other
    phase is undone, the safe way. A journal from another root (Migrate.cs copies cache/) is ignored."""
    if not journal or journal.get("root") != root or journal.get("phase") == "done":
        return "none"
    if heartbeat_age is not None and heartbeat_age < HEARTBEAT_LIVE:
        return "wait"
    return "finish" if journal.get("phase") == "written" else "undo"


# U14, U15 ---------------------------------------------------------------------------------------------------------

def busy_expired(now, busy, since):
    """U14: every busy state times out, an unknown one after the longest limit."""
    return bool(busy) and since is not None and now - since >= BUSY_MAX.get(busy, max(BUSY_MAX.values()))


def backoff(failures):
    """U15: seconds before the next try after `failures` failures in a row; updating never stops."""
    if failures <= 0:
        return 0
    return BACKOFF[min(failures, len(BACKOFF)) - 1]


def failing_shown(now, failing_since):
    """U15: "checks failing for 1 h" shows in the status."""
    return failing_since is not None and now - failing_since >= FAILING_SHOWN


# U17 --------------------------------------------------------------------------------------------------------------

def boundary_at(now, previous, pause_since, restarted_at):
    """U17: the stamp a legacy exe swaps on. Above 0 from the first status, never decreases, moves (to `now`) only in a
    reported pause of the listener (`pause_since`, the start of the current pause moment; never "no page open", since
    a legacy swap opens the window): at its start and every BOUNDARY_EVERY while it lasts, and never within
    BOUNDARY_AFTER_RESTART of a worker restart. A track event never moves it."""
    kept = max(previous or 0, 1)
    if pause_since is None:
        return kept
    if restarted_at is not None and now - restarted_at < BOUNDARY_AFTER_RESTART:
        return kept
    if kept >= pause_since and now - kept < BOUNDARY_EVERY:
        return kept
    return max(kept, now)


# U18 --------------------------------------------------------------------------------------------------------------

def lease_live(now, lease_at):
    """U18: a swap-begin lease from a caps=2 exe; while it lives, worker swaps wait (at most LEASE_MAX)."""
    return lease_at is not None and now - lease_at < LEASE_MAX


def exe_swap_allowed(moment, worker_busy, auto_exe, aggressive=False):
    """U18: a new exe may swap on the worker's grant: a U3 moment, no worker transaction, auto_exe on. U25: with
    aggressive updates on, at any moment and whatever auto_exe says, but still never during a worker transaction."""
    if worker_busy:
        return False
    return aggressive or (moment in ("pause", "no_page") and auto_exe)


def exe_swap_dead(now, started, last_answer, heartbeat_age, lease_at):
    """U18: a new exe swaps by itself after DEAD_S with no worker answer (counted from its last answer, or from the
    exe's own start when none came), no live helper heartbeat and no live lease."""
    since = started if last_answer is None else max(started, last_answer)
    if now - since < DEAD_S:
        return False
    if heartbeat_age is not None and heartbeat_age < HEARTBEAT_LIVE:
        return False
    return not lease_live(now, lease_at)


# U19 --------------------------------------------------------------------------------------------------------------

def start_paused(now, performed):
    """U19: the player comes back as it was. True only after a swap or reload the module actually performed in the
    listener's reported pause: a lease from a caps=2 exe or a host write, within START_PAUSED_WITHIN. Never after a
    grant alone, never after a "no page open" moment, so opening the window after login still plays. `performed` is
    None or {"kind", "at", "moment"}."""
    if not performed:
        return False
    if performed.get("kind") not in ("lease", "host_write") or performed.get("moment") != "pause":
        return False
    return now - performed.get("at", float("-inf")) <= START_PAUSED_WITHIN


# U20, U21 ---------------------------------------------------------------------------------------------------------

def restart_spaced(now, last_restart, rollback=False, disk_changed_silent=False, aggressive=False, last_failed=False):
    """U21: two worker restarts are RESTART_SPACING apart, unless the second is a rollback, or (U20) the disk changed
    under the worker and no page sounds, or (U25) aggressive updates are on and the last restart did not fail (was not
    rolled back): a commit whose worker never answers is not swapped in again every minute."""
    if rollback or disk_changed_silent or (aggressive and not last_failed) or last_restart is None:
        return True
    return now - last_restart >= RESTART_SPACING


def next_action(period_used, worker_ready, exe_ready, exe_owed):
    """U21: what the current quiet period goes to: "worker", "exe" or "". A worker restart and an exe moment never
    share one period. No starvation: once a restart has proven healthy while an exe waited (`exe_owed`), the next
    qualifying pause goes to the exe even if a newer worker change is pending."""
    if period_used:
        return ""
    if exe_ready and (exe_owed or not worker_ready):
        return "exe"
    if worker_ready:
        return "worker"
    return ""


# U25 --------------------------------------------------------------------------------------------------------------

def check_every(aggressive):
    """U25: seconds between two checks of main: AGGRESSIVE_EVERY with aggressive updates on, else CHECK_EVERY."""
    return AGGRESSIVE_EVERY if aggressive else CHECK_EVERY


def page_applies(auto_web, aggressive):
    """U25: a page-only update applies by itself when auto_web or aggressive updates are on."""
    return bool(auto_web or aggressive)
