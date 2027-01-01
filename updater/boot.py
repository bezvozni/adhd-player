"""What the player does with updates as a worker starts (#330 step 13, rules U2a and U13).

    recover_at_start(root)  a swap that the last run left half done (a shutdown, a crash) is finished or undone
                            before anything of the player loads; while a writer is still at work (its heartbeat is
                            fresh) it waits for it. One start at a time recovers or swaps: it holds the folder
                            cache/update/recover.lock and beats the heartbeat. Every other writer of a swap (the
                            helper of step 14, updater/helper.py, and the worker after the switch) does the same, or
                            a second worker start would undo a swap in progress. music.py calls it first thing for
                            `worker`
                            and `ensure-worker` whenever a journal exists (a finished swap leaves its journal, so after
                            the first swap that is every start). It never raises: a failure is logged and the worker
                            starts.
    boot(root)              the player always starts on the newest main (owner, 2026-12-31): checks GitHub with a
                            short timeout, downloads and checks anything newer than what the folder holds (a stage
                            already made while music played is used as it is) and swaps it in before the worker
                            starts. Offline, it starts on what it has. The timeouts are urllib's, per socket
                            operation: a slow name lookup or a trickling download can take longer (an overall
                            deadline comes with the switch). A change of the exe's packages waits for the restart
                            helper (step 14), which installs them with the keys stopped. Not called by the player
                            until the switch (step 19): until then updates.py applies updates.

Run by path too, as the exe and the helper will: `python -B updater/boot.py recover|boot`, printing the result as
JSON. Standard library only, and nothing of the player but updater/ (an older or half-swapped folder must still run
it).
"""

import json
import os
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

if __name__ == "__main__":   # run by path: the player folder is the parent of this one
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from updater import rules, source, stage, swap  # noqa: E402

HEARTBEAT = swap.UPDATE / "helper.heartbeat"   # every writer of a swap touches it while it works
LOCK = swap.UPDATE / "recover.lock"   # a folder: whoever made it is recovering or swapping right now
LOCK_STALE = 60            # seconds without a beat after which LOCK was left by a process that died
BEAT_EVERY = 5             # seconds between the beats of whoever holds LOCK
AHEAD = 2                  # seconds a heartbeat may lie in the future (another clock's rounding) and still count
LOG = swap.UPDATE / "boot.log"
SETTINGS = Path("state") / "update-settings.json"
AUTO_CORE = True           # the default of updates.DEFAULTS["auto_core"] (tests/updater/test_rules_match_updates.py)
AGGRESSIVE = False         # the default of updates.DEFAULTS["aggressive"]: aggressive updates apply at a start too
CHECK_TIMEOUT = 5          # seconds the start waits for GitHub's answer before it goes on with what it has
DOWNLOAD_TIMEOUT = 60      # seconds for the zipball, once GitHub has answered that something newer exists
WAIT_FOR_HELPER = rules.BUSY_MAX["write"]   # longest wait for a live helper before recovery goes on without it


def _log(root, line):
    try:
        path = Path(root) / LOG
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as out:
            out.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except OSError:
        pass


def heartbeat_age(root, now=None):
    """Seconds since a writer last touched the heartbeat, or None without one. A heartbeat further in the future than
    AHEAD (a clock set back since) counts as none: it would otherwise look alive until the clock caught up."""
    try:
        touched = os.stat(Path(root) / HEARTBEAT).st_mtime
    except OSError:
        return None
    age = (time.time() if now is None else now) - touched
    return None if age < -AHEAD else max(0.0, age)


def _beat(root):
    """Touch the heartbeat, and LOCK with it, so neither looks left behind while this process works."""
    path = Path(root) / HEARTBEAT
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8"):
        pass
    os.utime(path)
    try:
        os.utime(Path(root) / LOCK)
    except OSError:
        pass


class Mark:
    """LOCK, the one-at-a-time mark of whoever recovers or swaps: a folder holding the holder's own random name in
    `owner`. A mark is made whole beside LOCK and renamed onto it, which fails while LOCK exists, so no start ever sees
    a mark without its owner. A mark that nobody has touched for LOCK_STALE seconds (either way, for a clock set back)
    was left by a process that died: a start buries it by making a tombstone folder named after its owner and moving
    the mark into it; a second start that saw the same stale mark cannot make that folder again, and tombstones older
    than LOCK_STALE are cleared later. While it works,
    the holder beats the heartbeat and the mark every BEAT_EVERY seconds from a thread, so a long undo or swap never
    looks left behind. It removes only its own mark, and its heartbeat only if it beat."""

    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / LOCK
        self.name = uuid.uuid4().hex
        self.held = False
        self._stop = self._thread = None

    @staticmethod
    def _owner(path):
        try:
            return (path / "owner").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None

    @staticmethod
    def _touched(path):
        times = []
        for each in (path, path / "owner"):
            try:
                times.append(os.stat(each).st_mtime)
            except OSError:
                pass
        return max(times) if times else None

    def _clear(self, now):
        """Tombstones and half-made marks older than LOCK_STALE."""
        for each in self.path.parent.glob(self.path.name + ".*"):
            touched = self._touched(each)
            if touched is not None and abs(now - touched) >= LOCK_STALE:
                shutil.rmtree(each, ignore_errors=True)

    def take(self, now):
        """True when this process holds the mark now."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clear(now)
        new = self.path.with_name(f"{self.path.name}.new-{self.name}")
        try:
            os.mkdir(new)
            (new / "owner").write_text(self.name, encoding="utf-8")
        except OSError:
            shutil.rmtree(new, ignore_errors=True)
            return False
        try:
            for _ in range(2):
                try:
                    os.rename(new, self.path)
                    self.held = True
                    return True
                except OSError:
                    pass
                seen, touched = self._owner(self.path), self._touched(self.path)
                if touched is None:            # gone in between: try again
                    continue
                if abs(now - touched) < LOCK_STALE:
                    return False
                tomb = self.path.with_name(f"{self.path.name}.dead-{seen or 'unnamed'}")
                try:   # the tombstone is made first, fresh as it appears: only one start buries this mark
                    os.mkdir(tomb)
                except OSError:
                    return False
                try:
                    os.rename(self.path, tomb / "mark")
                except OSError:
                    return False
                if self._owner(tomb / "mark") != seen:   # not the mark it saw: give it back if the place is free
                    try:
                        os.rename(tomb / "mark", self.path)
                    except OSError:
                        pass
                    return False
            return False
        finally:
            if not self.held:
                shutil.rmtree(new, ignore_errors=True)

    def beat(self):
        """Start beating: now, and every BEAT_EVERY seconds until release()."""
        _beat(self.root)
        self._stop = stop = threading.Event()

        def run():
            while not stop.wait(BEAT_EVERY):
                try:
                    _beat(self.root)
                except OSError:
                    pass
        thread = threading.Thread(target=run, name="update-beat", daemon=True)
        thread.start()
        self._thread = thread

    def release(self):
        if self._stop is not None:
            self._stop.set()
            if self._thread is not None:
                self._thread.join(5)   # a beat already under way must not bring the heartbeat back
            try:
                os.remove(self.root / HEARTBEAT)
            except OSError:
                pass
            self._stop = self._thread = None
        if self.held and self._owner(self.path) == self.name:
            gone = self.path.with_name(f"{self.path.name}.dead-{self.name}")
            try:
                os.rename(self.path, gone)     # out of the way at once, removed after
            except OSError:
                gone = self.path
            shutil.rmtree(gone, ignore_errors=True)
        self.held = False


def recover_at_start(root, sleep=time.sleep, clock=time.time, monotonic=time.monotonic):
    """Finish or undo a swap that is not done; returns what happened: "none", "finish", "undo", "busy" (a writer
    still at work, or another start holding LOCK, after WAIT_FOR_HELPER) or "error". The journal and the heartbeat
    are read again once LOCK is held. The wait is measured on the monotonic clock, so a clock set
    back does not stretch it; the heartbeat's age is wall-clock time, like its modification time."""
    root = Path(root)
    try:
        began = monotonic()
        while True:
            action = rules.recover_action(swap.journal(root), swap._key(root), heartbeat_age(root, clock()))
            if action == "none":
                return "none"
            mark = Mark(root)
            if action != "wait" and mark.take(clock()):
                try:   # read again under the mark: another start may have recovered it in between
                    action = rules.recover_action(swap.journal(root), swap._key(root), heartbeat_age(root, clock()))
                    if action == "none":
                        return "none"
                    if action != "wait":
                        mark.beat()
                        done = swap.recover(root, None)
                        _log(root, f"recover: {done} of the swap to "
                                   f"{(swap.journal(root) or {}).get('sha', '?')[:12]}")
                        return done
                finally:
                    mark.release()
            if monotonic() - began >= WAIT_FOR_HELPER:
                _log(root, f"recover: a writer is still at work after {WAIT_FOR_HELPER} s; starting without it")
                return "busy"
            sleep(1)
    except Exception as error:   # the worker must start whatever happens here
        _log(root, f"recover failed: {type(error).__name__}: {error}")
        return "error"


def _current(root):
    for name in (swap.SOURCE_SHA, ".payload-id"):
        try:
            text = (Path(root) / name).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        commit = text.split("-")[0]
        if swap.HEX.fullmatch(commit):
            return commit
    return ""


def auto_core(root):
    """The listener's "worker updates by themselves" setting (state/update-settings.json, as updates.py keeps it), or
    aggressive updates (#444), which apply worker updates at every moment, a start included."""
    try:
        saved = json.loads((Path(root) / SETTINGS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        return AUTO_CORE
    return bool(saved.get("auto_core", AUTO_CORE)) or bool(saved.get("aggressive", AGGRESSIVE))   # U25 (#444)


def boot(root, latest=source.latest, zipball=source.zipball, now=None):
    """Swap the newest main in before the worker starts. Returns {"result": ..., ...}: "git" (a checkout updates
    through git), "off" (auto_core and aggressive updates are off), "offline", "current", "packages" (left to the
    helper), "busy" (another start is recovering or swapping), "swapped" or "error" (a failed swap is undone; if the
    undo fails too, the journal is left for the next start's recovery). It holds LOCK and beats the heartbeat while it
    swaps."""
    root = Path(root)
    try:
        if (root / ".git").exists():
            return {"result": "git"}
        if not auto_core(root):
            return {"result": "off"}
        recovered = recover_at_start(root)
        if recovered in ("busy", "error"):
            return {"result": "error", "error": f"recovery: {recovered}"}
        token = source.read_token(root)
        try:
            sha, subject = latest(token, timeout=CHECK_TIMEOUT)
        except Exception as error:   # no network, GitHub down, a refused token: start on what the folder holds
            return {"result": "offline", "error": f"{type(error).__name__}: {error}"}
        current = _current(root)
        if current and sha.startswith(current):
            return {"result": "current", "sha": sha}
        folder = stage.staged(root, sha) or stage.stage(zipball(sha, token, timeout=DOWNLOAD_TIMEOUT), sha, root)
        mark = Mark(root)
        if not mark.take(time.time()):
            return {"result": "busy", "sha": sha}
        try:   # what the folder holds is read again under the mark: another start may have swapped it meanwhile
            mark.beat()
            current = _current(root)
            if current and sha.startswith(current):
                return {"result": "current", "sha": sha}
            plan = stage.plan(folder, root)
            if "packages" in plan["classes"]:
                return {"result": "packages", "sha": sha}
            done = swap.swap(folder, root, plan=plan, now=now, beat=lambda: _beat(root))
        finally:
            mark.release()
        _log(root, f"boot: swapped {current[:12] or '?'} -> {sha[:12]} ({done['written']} written, "
                   f"{done['deleted']} deleted): {subject}")
        return {"result": "swapped", "sha": sha, "written": done["written"], "deleted": done["deleted"]}
    except Exception as error:
        _log(root, f"boot failed: {type(error).__name__}: {error}")
        return {"result": "error", "error": f"{type(error).__name__}: {error}"}


def main(argv):
    root = Path(__file__).resolve().parent.parent
    command = argv[1] if len(argv) > 1 else ""
    if command == "recover":
        print(json.dumps({"result": recover_at_start(root)}))
    elif command == "boot":
        print(json.dumps(boot(root)))
    else:
        print("usage: python -B updater/boot.py recover|boot", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
