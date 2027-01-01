"""The restart helper's transaction (#330 step 14, rules U9 to U13).

    run(root, old_pid, folder, host)   swap the stage in `folder` into `root` once the old worker has exited, start the
                                       new worker and judge its health; on evidence of failure put the previous
                                       version back and start it again. Returns what happened as a dict.

The helper is `updates.py restart <pid> --stage <dir>`, started by the old worker, which exits only once the helper's
heartbeat is fresh (U10). In order:

1. It takes cache/update/recover.lock and beats cache/update/helper.heartbeat from then on (boot.Mark), like every
   writer of a swap: a worker that starts meanwhile waits for it instead of undoing a swap in progress (U13).
2. It waits for the old worker's process to end and its lock to free, then holds that lock while it writes, so no
   worker runs on a half-written folder and the new worker is the first to serve the new page (U9).
3. A swap that a crash left half done is finished or undone first. A commit in quarantine is not written (U12).
4. swap.swap writes the stage exactly, with its backup and journal, beating the heartbeat after each file. The
   packages step runs as the helper always ran it (installing with the keys stopped is #582).
5. It starts the worker and watches it (rules.health): healthy once it answers /api/ping as a new process of this
   folder that has loaded the new commit and stays up HEALTH_ALIVE seconds. Only evidence of failure rolls back: the
   process exited with an error, a traceback in cache/worker.err before its first answer, or no answer after
   rules.give_up_after (U11). A slow start that answers in time is never rolled back.
6. To roll back it makes sure the new process is gone, holds the worker lock again, restores the backup
   (swap.restore), quarantines the commit after a crash but not after a timeout (rules.quarantines, U12) and starts the
   previous version.

What it needs from the operating system comes in `host` (updates.py gives the real one), so it is tested anywhere and
updater/ stays standard library only: an older or half-swapped folder must still run it.
"""

import json
import os
import time
from pathlib import Path

from updater import boot, rules, stage, swap

QUARANTINE = swap.UPDATE / "quarantine.json"
UPDATE_NOW = Path("state") / "update-now"
WORKER_ERR = Path("cache") / "worker.err"
GO = swap.UPDATE / "helper.go"        # the old worker's pid: the helper that beats is the one it started (U10)
MARK_WAIT = 20                        # longest wait for another start that holds the mark: the old worker waits
                                      # updates.HEARTBEAT_WAIT for this helper, then stays and tries again later
LOCK_WAIT = 60                        # longest wait for the worker lock once the old or a killed worker has gone
OTHER_WAIT = 30                       # a child that ended without an error: how long another worker may take to answer
LOOK_EVERY = 1                        # seconds between two looks at the new worker


class Host:
    """The helper's view of the machine. updates.py fills it with the real calls; tests with stand-ins.

    old_gone()          True once the old worker's process has ended and its lock is free (or the wait is over)
    take_lock()         the worker lock, held: returns a release callable, or None while a worker holds it
    locked()            someone holds the worker lock now (desktop.is_locked, holding it an instant; True when it
                        cannot tell, which only makes the helper wait longer)
    packages()          the packages step, as the helper ran it before this transaction
    start()             starts music.py ensure-worker; returns the child (pid, poll()) or None when it did not start
    ping()              the worker's /api/ping answer, or None
    stop(child)         makes sure the child process is gone (it may have ended already)
    log(line)           cache/update/helper.log
    """

    def __init__(self, old_gone, take_lock, packages, start, ping, stop, log, locked):
        self.old_gone, self.take_lock, self.packages, self.locked = old_gone, take_lock, packages, locked
        self.start, self.ping, self.stop, self.log = start, ping, stop, log


def read_quarantine(root):
    try:
        entry = json.loads((Path(root) / QUARANTINE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return entry if isinstance(entry, dict) else None


def held_back(root, sha, now):
    """U12: `sha` crashed at its start less than QUARANTINE_FOR ago. state/update-now clears it."""
    update_now = (Path(root) / UPDATE_NOW).exists()
    return rules.quarantined(now, read_quarantine(root), sha, update_now=update_now)


def _put_in_quarantine(root, sha, now, reason):
    entry = dict(rules.quarantine(now, sha), reason=reason, at=now)
    path = Path(root) / QUARANTINE
    path.parent.mkdir(parents=True, exist_ok=True)
    swap._atomic(path, json.dumps(entry, sort_keys=True).encode("utf-8"))
    return entry


def _as_new(answer, old_pid, root, sha):
    """rules.answers_as_new on /api/ping's answer: the same folder however it is spelled, and the commit by the short
    sha a worker reports (updates.loaded_sha gives 7 digits)."""
    if not isinstance(answer, dict):
        return False
    try:
        same = swap._key(answer.get("root") or "") == swap._key(root)
    except (OSError, ValueError, TypeError):
        same = False
    loaded = str(answer.get("loaded_sha") or "")
    pid = answer.get("pid")
    return rules.answers_as_new({"pid": pid, "root": "here" if same else "elsewhere",
                                 "loaded_sha": sha if len(loaded) >= 7 and sha.startswith(loaded) else loaded},
                                _int(old_pid), "here", sha)


def _here(answer, root):
    """/api/ping's answer comes from a worker of this folder (however the folder is spelled)."""
    if not isinstance(answer, dict):
        return False
    try:
        return swap._key(answer.get("root") or "") == swap._key(root)
    except (OSError, ValueError, TypeError):
        return False


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _traceback_since(root, size):
    """A traceback written to cache/worker.err after it was `size` bytes long, other than one of a thread ("Exception
    in thread ..."): a worker whose background thread failed still plays."""
    try:
        with open(Path(root) / WORKER_ERR, "rb") as err:
            err.seek(size)
            lines = err.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    chained = ("During handling of the above exception", "The above exception was the direct cause")
    in_thread, before = False, ""
    for line in lines:
        if line.startswith("Traceback (most recent call last)"):
            if before.startswith("Exception in thread") or (in_thread and before.startswith(chained)):
                in_thread = True   # a thread's traceback, or one chained to it
            else:
                return True
        if line.strip():
            before = line
    return False


def _err_size(root):
    try:
        return os.path.getsize(Path(root) / WORKER_ERR)
    except OSError:
        return 0


def _start(host):
    """host.start(), tried once more when it did not start (a blocked or missing pythonw for a moment)."""
    return host.start() or host.start()


def _watch(root, old_pid, sha, child, host, monotonic, sleep, err_at, p90=None):
    """rules.health until a verdict: ("healthy", ""), ("rollback", reason), or ("other", ""). A child that ended
    without an error found another worker running, or ended itself for its own restart: "other" once a worker of this
    folder answers. While anyone holds the worker lock (a worker preparing its database for minutes, a restart under
    way) the wait goes on, up to rules.give_up_after ("timeout"); a traceback meanwhile is a crash ("traceback"); the
    lock free with nobody answering for OTHER_WAIT in a row is ("rollback", "ended"). The lock only extends the wait,
    never ends it, so a successor that crashes is still rolled back. The look takes the lock for an instant
    (desktop.is_locked), as worker.alive() does: a start that collides with it thinks a worker runs and ends, and
    then the lock stays free and the update is rolled back without a quarantine. err_at:
    cache/worker.err's size before the start. Measured on the monotonic clock, so a clock step judges nothing."""
    began, answered = monotonic(), None
    while True:
        answer = host.ping()
        if answered is None and _as_new(answer, old_pid, root, sha):
            answered = monotonic()
            host.log(f"restart: the new worker {child.pid} answers with {sha[:12]}")
        code = child.poll()
        if code == 0:
            return _after_a_clean_exit(root, host, monotonic, sleep, p90)
        traceback = answered is None and _traceback_since(root, err_at)
        verdict, reason = rules.health(monotonic(), began, answered, code is not None, traceback, p90)
        if verdict in ("healthy", "rollback"):
            return verdict, reason
        sleep(LOOK_EVERY)


def _after_a_clean_exit(root, host, monotonic, sleep, p90):
    # The child ended without an error, so nothing it wrote was its crash (a request's traceback of a worker that
    # played): only what comes after its exit counts, from a successor.
    err_at = _err_size(root)
    ended, free_since = monotonic(), None
    while True:
        if _here(host.ping(), root):
            return "other", ""
        now = monotonic()
        if _traceback_since(root, err_at):
            return "rollback", "traceback"
        if _locked(host):
            free_since = None
        elif free_since is None:
            free_since = now
        if free_since is not None and now - free_since >= OTHER_WAIT:
            return "rollback", "ended"   # no crash seen: no quarantine (rules.quarantines)
        if now - ended >= rules.give_up_after(p90):
            return "rollback", "timeout"
        sleep(LOOK_EVERY)


def _locked(host):
    try:
        return bool(host.locked())
    except OSError:
        return True


def _start_and_wait(root, host, monotonic, sleep, wait=rules.HEALTH_GIVE_UP):
    """Start the worker of what the folder holds now and wait until some worker of this folder answers."""
    child = _start(host)
    if child is None:
        host.log("restart: the worker did not start; the exe starts one when it finds none")
        return False
    end = monotonic() + wait
    while monotonic() < end:
        if _here(host.ping(), root):
            return True
        if child.poll() is not None:
            return _here(host.ping(), root)
        sleep(LOOK_EVERY)
    return False


def _lock(host, monotonic, sleep, wait):
    """host.take_lock(), tried until `wait` seconds are over: a worker killed a moment ago lets its lock go only after a
    while on Windows. Returns the release callable, None while a worker still holds it, or False when the lock cannot be
    taken at all (host.take_lock raised OSError until `wait` was over: a scanner may hold the file for a moment)."""
    end = monotonic() + wait
    while True:
        try:
            release = host.take_lock()
        except OSError as error:
            if monotonic() >= end:
                host.log(f"restart: the worker lock cannot be taken: {error}")
                return False
            release = None
        if release is not None or monotonic() >= end:
            return release
        sleep(0.25)


def _settle(root, host):
    """Finish or undo a swap left pending (a failed finish, a failed undo or restore), while the lock and the mark are
    held. True when the journal is done: a worker may start without its own recovery waiting for this helper."""
    try:
        done = swap.recover(root, None)
        if done != "none":
            host.log(f"restart: a half swap was {'finished' if done == 'finish' else 'undone'}")
    except (OSError, swap.SwapError) as error:
        host.log(f"restart: the half swap could not be finished or undone: {error}")
    return not swap._pending(root)


def _signal(root, old_pid):
    """U10: tell the old worker, and only it, that this helper beats: cache/update/helper.go holds its pid."""
    path = Path(root) / GO
    path.parent.mkdir(parents=True, exist_ok=True)
    swap._atomic(path, str(old_pid).encode("ascii", "replace"))


def run(root, old_pid, folder, host, clock=time.time, sleep=time.sleep, monotonic=time.monotonic, p90=None):
    """The transaction. Returns {"result": ..., "sha": ...}. Results:
    "refused"      a checkout, a broken stage or a quarantined commit: the old worker was never told to go, so it stays
    "busy"         another start held the mark, or the old worker did not go: nothing written or started
    "healthy"      written, and the new worker is healthy
    "rolled_back"  the new worker failed; the previous version is back and started
    "restore_failed", "not_written"  the previous version could not be put back, or the stage not written: a worker
                   was started on what the folder holds (silence is the worst outcome)
    "other"        the new worker ended without an error: another worker of this folder runs, or it restarted itself
    """
    root, folder = Path(root), Path(folder)
    manifest = stage.read_manifest(folder)
    sha = manifest["sha"] if manifest else ""
    out = {"sha": sha}
    # What would write nothing is decided before the old worker is told to go: it stays and leads again (U10).
    if (root / ".git").exists():
        host.log("restart: a checkout updates through git; the stage is not written here")
        return dict(out, result="refused")
    if not manifest:
        host.log("restart: the stage is not finished; nothing was written")
        return dict(out, result="refused")
    if held_back(root, sha, clock()):
        host.log(f"restart: {sha[:12]} crashed at its start lately (quarantine); nothing was written")
        return dict(out, result="refused")
    mark = boot.Mark(root)
    began = monotonic()
    while not mark.take(clock()):
        if monotonic() - began >= MARK_WAIT:
            host.log(f"restart: another start recovers or swaps after {MARK_WAIT} s; nothing was written")
            return dict(out, result="busy")
        sleep(1)
    try:
        mark.beat()
        _signal(root, old_pid)   # the old worker exits once it sees this and the heartbeat (U10)
        if not host.old_gone():
            host.log("restart: the old worker still runs; nothing was written")
            return dict(out, result="busy")
        release = _lock(host, monotonic, sleep, LOCK_WAIT)
        if not release:
            host.log("restart: the worker lock is not free; nothing was written")
            if not _here(host.ping(), root):   # the old worker is gone: someone must play
                mark.release()
                return dict(out, result="not_written", started=_start_and_wait(root, host, monotonic, sleep))
            return dict(out, result="busy")
        written = None
        try:
            if _settle(root, host):
                try:
                    written = swap.swap(folder, root, beat=lambda: boot._beat(root))
                    host.log(f"restart: wrote {sha[:12]} ({written['written']} written, {written['deleted']} deleted)")
                except swap.SwapError as error:
                    host.log(f"restart: the swap failed: {error}")
                    try:   # the previous version ran: put it back rather than finish a write that failed
                        if swap.undo(root):
                            host.log("restart: the failed swap was undone")
                    except (OSError, swap.SwapError) as failed:
                        host.log(f"restart: the failed swap could not be undone: {failed}")
            try:
                host.packages()
            except Exception as error:   # it catches its own failures; anything else must not stop the start
                host.log(f"restart: packages step failed: {type(error).__name__}: {error}")
            settled = not swap._pending(root)
        finally:
            release()
        if not settled:   # the worker's own recovery must not wait for this helper's heartbeat
            mark.release()
        if written is None:
            return dict(out, result="not_written", started=_start_and_wait(root, host, monotonic, sleep))
        err_at = _err_size(root)   # only what the new worker writes counts
        child = _start(host)
        if child is None:   # no process: no evidence against the commit, so no quarantine
            verdict, reason = "rollback", "not_started"
        else:
            verdict, reason = _watch(root, old_pid, sha, child, host, monotonic, sleep, err_at, p90)
        if verdict == "healthy":
            host.log(f"restart: {sha[:12]} is healthy")
            return dict(out, result="healthy")
        if verdict == "other":
            host.log("restart: the new worker ended without an error; another worker of this folder runs, or it "
                     "restarted itself")
            return dict(out, result="other")
        host.log(f"restart: rolling back {sha[:12]}: {reason}")
        if rules.quarantines(reason):   # a crash, restored or not: no update tries this commit again for a while
            try:
                _put_in_quarantine(root, sha, clock(), reason)
            except OSError as error:
                host.log(f"restart: the quarantine was not written: {error}")
        if child is not None:
            host.stop(child)
        release = _lock(host, monotonic, sleep, LOCK_WAIT)
        if not release:
            host.log("restart: the worker lock is not free; the previous version was not put back")
            if _here(host.ping(), root):
                return dict(out, result="restore_failed", reason=reason)
            mark.release()
            return dict(out, result="restore_failed", reason=reason,
                        started=_start_and_wait(root, host, monotonic, sleep))
        failed = False
        try:
            try:
                swap.restore(root, written["backup"])
            except (OSError, swap.SwapError) as error:
                host.log(f"restart: the restore failed: {error}")
                failed = True
                _settle(root, host)
            if not failed:
                try:   # the previous version's packages: the step above installed the new commit's
                    host.packages()
                except Exception as error:
                    host.log(f"restart: packages step failed: {type(error).__name__}: {error}")
            settled = not swap._pending(root)
        finally:
            release()
        if not settled:
            mark.release()
        if failed:   # silence is worse than one more try: a start that failed once may still come up
            return dict(out, result="restore_failed", reason=reason,
                        started=_start_and_wait(root, host, monotonic, sleep))
        host.log(f"restart: put back the previous version ({reason})")
        return dict(out, result="rolled_back", reason=reason, started=_start_and_wait(root, host, monotonic, sleep))
    finally:
        try:
            os.remove(root / GO)   # a worker that still waits for this helper runs on (U10)
        except OSError:
            pass
        mark.release()
