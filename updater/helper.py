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
MARK_WAIT = rules.BUSY_MAX["write"]   # longest wait for another start that recovers or swaps
LOOK_EVERY = 1                        # seconds between two looks at the new worker


class Host:
    """The helper's view of the machine. updates.py fills it with the real calls; tests with stand-ins.

    old_gone()          True once the old worker's process has ended and its lock is free (or the wait is over)
    take_lock()         the worker lock, held: returns a release callable, or None while a worker holds it
    packages()          the packages step, as the helper ran it before this transaction
    start()             starts music.py ensure-worker; returns the child (pid, poll()) or None when it did not start
    ping()              the worker's /api/ping answer, or None
    stop(child)         makes sure the child process is gone (it may have ended already)
    log(line)           cache/update/helper.log
    """

    def __init__(self, old_gone, take_lock, packages, start, ping, stop, log):
        self.old_gone, self.take_lock, self.packages = old_gone, take_lock, packages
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


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _traceback_since(root, size):
    """A traceback written to cache/worker.err after it was `size` bytes long."""
    try:
        with open(Path(root) / WORKER_ERR, "rb") as err:
            err.seek(size)
            return b"Traceback (most recent call last)" in err.read()
    except OSError:
        return False


def _err_size(root):
    try:
        return os.path.getsize(Path(root) / WORKER_ERR)
    except OSError:
        return 0


def _watch(root, old_pid, sha, child, host, clock, sleep, err_at, p90=None):
    """rules.health until a verdict: ("healthy", ""), ("rollback", reason), or ("other", "") when the start found
    another worker of this folder running and left it. err_at: cache/worker.err's size before the start."""
    began, answered = clock(), None
    while True:
        answer = host.ping()
        if answered is None and _as_new(answer, old_pid, root, sha):
            answered = clock()
            host.log(f"restart: the new worker {child.pid} answers with {sha[:12]}")
        code = child.poll()
        if code == 0 and answered is None:   # ensure-worker ends at once when another worker runs
            return "other", ""
        traceback = answered is None and _traceback_since(root, err_at)
        verdict, reason = rules.health(clock(), began, answered, code not in (None, 0), traceback, p90)
        if verdict in ("healthy", "rollback"):
            return verdict, reason
        sleep(LOOK_EVERY)


def _start_and_wait(host, clock, sleep, wait=rules.HEALTH_GIVE_UP):
    """Start the worker of what the folder holds now and wait until some worker of this folder answers."""
    child = host.start()
    if child is None:
        return False
    end = clock() + wait
    while clock() < end:
        if host.ping() is not None:
            return True
        if child.poll() is not None:
            return host.ping() is not None
        sleep(LOOK_EVERY)
    return False


def run(root, old_pid, folder, host, clock=time.time, sleep=time.sleep, monotonic=time.monotonic, p90=None):
    """The transaction. Returns {"result": ..., "sha": ...}. Results: "busy" (another start held the mark, or a worker
    still held its lock: nothing written or started), "healthy", "rolled_back", "restore_failed", "not_written" (a
    quarantined commit, a broken stage or a failed swap: the previous version was started), "other" (another worker of
    this folder runs)."""
    root, folder = Path(root), Path(folder)
    manifest = stage.read_manifest(folder)
    sha = manifest["sha"] if manifest else ""
    out = {"sha": sha}
    mark = boot.Mark(root)
    began = monotonic()
    while not mark.take(clock()):
        if monotonic() - began >= MARK_WAIT:
            host.log(f"restart: another start recovers or swaps after {MARK_WAIT} s; nothing was written")
            return dict(out, result="busy")
        sleep(1)
    try:
        mark.beat()   # the old worker exits once it sees this (U10)
        if not host.old_gone():
            host.log("restart: the old worker still runs; nothing was written")
            return dict(out, result="busy")
        release = host.take_lock()
        if release is None:
            host.log("restart: a worker holds the lock; nothing was written")
            return dict(out, result="busy")
        written = None
        try:
            done = swap.recover(root, None)
            if done != "none":
                host.log(f"restart: a half swap was {'finished' if done == 'finish' else 'undone'} first")
            if not manifest:
                host.log("restart: the stage is not finished; starting what the folder holds")
            elif held_back(root, sha, clock()):
                host.log(f"restart: {sha[:12]} crashed at its start lately (quarantine); starting what the folder holds")
            else:
                try:
                    written = swap.swap(folder, root, beat=lambda: boot._beat(root))
                    host.log(f"restart: wrote {sha[:12]} ({written['written']} written, {written['deleted']} deleted)")
                except swap.SwapError as error:
                    host.log(f"restart: the swap failed: {error}")
            try:
                host.packages()
            except Exception as error:   # it catches its own failures; anything else must not stop the start
                host.log(f"restart: packages step failed: {type(error).__name__}: {error}")
        finally:
            release()
        if written is None:
            return dict(out, result="not_written", started=_start_and_wait(host, clock, sleep))
        err_at = _err_size(root)   # only what the new worker writes counts
        child = host.start()
        if child is None:
            verdict, reason = "rollback", "exited"
        else:
            verdict, reason = _watch(root, old_pid, sha, child, host, clock, sleep, err_at, p90)
        if verdict == "healthy":
            host.log(f"restart: {sha[:12]} is healthy")
            return dict(out, result="healthy")
        if verdict == "other":
            host.log("restart: another worker of this folder runs; it is left running")
            return dict(out, result="other")
        host.log(f"restart: rolling back {sha[:12]}: {reason}")
        if child is not None:
            host.stop(child)
        release = host.take_lock()
        if release is None:
            host.log("restart: a worker holds the lock; the rollback waits for the next start")
            return dict(out, result="restore_failed", reason=reason)
        failed = False
        try:
            swap.restore(root, written["backup"])
        except (OSError, swap.SwapError) as error:
            host.log(f"restart: the restore failed: {error}; starting what the folder holds")
            failed = True
        finally:
            release()
        if rules.quarantines(reason):   # a crash, restored or not: the next update does not try this commit again
            try:
                _put_in_quarantine(root, sha, clock(), reason)
            except OSError as error:
                host.log(f"restart: the quarantine was not written: {error}")
        if failed:   # silence is worse than one more try: a start that failed once may still come up
            return dict(out, result="restore_failed", reason=reason, started=_start_and_wait(host, clock, sleep))
        host.log(f"restart: put back the previous version ({reason})")
        return dict(out, result="rolled_back", reason=reason, started=_start_and_wait(host, clock, sleep))
    finally:
        mark.release()
