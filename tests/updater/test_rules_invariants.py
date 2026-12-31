"""Invariant walks of the update rules (updater/rules.py, the plan in #330, #412), written from the plan alone.

Each walk drives a rule with seeded random histories and checks what the plan promises, against a model of the
history kept here, never against the module's own helpers: a quiet moment never follows recent sound, keys or a sleep;
boundary_at never decreases; a slow worker is never rolled back; a waiting exe is never starved; an update never
writes what it did not bring. Seeds are fixed, so a failure reproduces.
"""

import random
import unittest

from updater import rules as r

T0 = 2_000_000.0
SEEDS = range(12)


class QuietWalk(unittest.TestCase):
    """The loop looks about every 10 s; between looks pages poll and report, keys are pressed, holds open and close,
    pages open and close, and now and then the computer sleeps. At every look, quiet() must agree with the plan's
    conditions computed from the history, and must come once those conditions have held long enough."""

    def walk(self, seed):
        rnd = random.Random(seed)
        now = T0
        started = now
        awake = looked = None
        last_sound = last_key = None
        woke = None                 # the first look, or the end of the last sleep the model saw
        hold = False
        pages = {}                  # id -> {"polled": time, "reported": bool}
        next_id = 0
        quiet_seen = 0
        for _ in range(900):
            step = rnd.choice([10, 10, 10, 10, 11, 9, 12.9]) if rnd.random() > 0.03 else rnd.choice([60, 600, 3600])
            now += step
            if woke is None or step > 13:   # LOOK 10 + SLEPT 3 of the plan
                woke = now          # the first look, or slept: whatever was reported before is stale
            # what happened during the step, at times within it
            for _ in range(rnd.randint(0, 3)):
                at = now - rnd.random() * min(step, 10)
                what = rnd.random()
                if what < 0.12 and len(pages) < 3:
                    pages[next_id] = {"polled": at, "reported": rnd.random() < 0.7}
                    next_id += 1
                elif what < 0.2 and pages:
                    pages.pop(rnd.choice(list(pages)))
                elif what < 0.5 and pages:
                    page = pages[rnd.choice(list(pages))]
                    page["polled"] = max(page["polled"], at)
                    page["reported"] = True
                    if rnd.random() < 0.25:
                        last_sound = max(last_sound or at, at)
                elif what < 0.55:
                    last_key = max(last_key or at, at)
                elif what < 0.58:
                    hold = not hold
            awake = r.awake_since(now, awake, looked)
            looked = now
            views = [(now - p["polled"], p["reported"]) for p in pages.values()]
            got = r.quiet(now, started, awake, last_sound, last_key, hold, views)
            expect = (now - started >= 60 and now - woke >= 60
                      and (last_sound is None or now - last_sound >= 60)
                      and (last_key is None or now - last_key >= 10) and not hold
                      and all(p["reported"] and now - p["polled"] < 30 for p in pages.values()))
            self.assertEqual(got, expect, f"seed {seed} at +{now - T0:.1f}")
            quiet_seen += got
        return quiet_seen

    def test_quiet_follows_the_plan_and_comes(self):
        total = 0
        for seed in SEEDS:
            with self.subTest(seed=seed):
                total += self.walk(seed)
        self.assertGreater(total, 50, "the walks never reached a quiet moment: they test nothing")


class BootWalk(unittest.TestCase):
    def test_boot_only_at_the_start_before_any_sound(self):
        rnd = random.Random(7)
        for _ in range(3000):
            started = T0
            now = T0 + rnd.uniform(-5, 400)
            sounded = rnd.random() < 0.3
            ready = r.boot_ready(now, started, sounded)
            if ready:
                self.assertFalse(sounded)
                self.assertGreaterEqual(now - started, 8)
                self.assertLess(now - started, 180)
                self.assertTrue(r.booting(now, started, sounded))
            elif not sounded and 8 <= now - started < 180:
                self.fail(f"a start {now - started:.1f} s in with no sound must be a boot moment")


class MomentWalk(unittest.TestCase):
    def test_a_track_event_never_makes_a_moment(self):
        for boot in (False, True):
            for is_quiet in (False, True):
                bare = r.worker_moment(boot, is_quiet)
                self.assertEqual(bare, "boot" if boot else "quiet" if is_quiet else "")
                for event in (None, "early", "alt_x", "end", "skip", "start"):
                    self.assertEqual(r.worker_moment(boot, is_quiet, event), bare)


class AggressiveWalk(unittest.TestCase):
    def test_aggressive_only_fills_the_moments_that_were_not(self):
        for boot in (False, True):
            for is_quiet in (False, True):
                for event in (None, "early", "alt_x", "end"):
                    plain = r.worker_moment(boot, is_quiet, event)
                    self.assertEqual(r.worker_moment(boot, is_quiet, event, True), plain or "aggressive")
                    self.assertEqual(r.worker_moment(boot, is_quiet, event, False), plain)
        for aggressive in (False, True):
            self.assertEqual(r.check_every(aggressive), 60 if aggressive else 600)
            for auto_web in (False, True):
                self.assertEqual(r.page_applies(auto_web, aggressive), auto_web or aggressive)


class PauseWalk(unittest.TestCase):
    def test_pause_moment_matches_the_pages(self):
        rnd = random.Random(3)
        seen = {"pause": 0, "no_page": 0, "": 0}
        for _ in range(4000):
            now = T0
            up = None if rnd.random() < 0.1 else now - rnd.uniform(0, 200)
            pages = []
            for _ in range(rnd.choice([0, 0, 1, 1, 2, 3])):
                paused = None if rnd.random() < 0.2 else now - rnd.uniform(0, 200)
                pages.append((paused, rnd.random() < 0.1))
            got = r.pause_moment(now, up, pages)
            seen[got] += 1
            if pages:
                every = all(not stalled and paused is not None and now - paused >= 60 for paused, stalled in pages)
                self.assertEqual(got, "pause" if every else "")
            else:
                self.assertEqual(got, "no_page" if up is not None and now - up >= 60 else "")
        self.assertTrue(all(seen.values()), seen)


class ClassWalk(unittest.TestCase):
    SEGMENTS = ["ui", "app", "tests", "docs", "dev", ".github", "experiments", "desktop", "windows", "exe", "volume",
                "sources", "cache", "state", "a", "b"]
    NAMES = ["x.py", "test_x.py", "x.md", "x.json", "x.js", "player.html", "runtime-lock.json", "x.cs", ".gitignore"]

    def test_unknown_is_worker_and_known_folders_keep_their_class(self):
        rnd = random.Random(11)
        for _ in range(5000):
            parts = [rnd.choice(self.SEGMENTS) for _ in range(rnd.randint(0, 3))] + [rnd.choice(self.NAMES)]
            path = "/".join(parts)
            name = parts[-1]
            kind = r.classify(path)
            if path == "desktop/windows/runtime-lock.json":
                self.assertEqual(kind, "packages")
            elif (parts[0] in ("tests", "docs", "dev", ".github", "experiments") and len(parts) > 1
                  or path.startswith("desktop/windows/exe/") or name.startswith("test_") or name.endswith(".md")
                  or path in (".gitignore", ".gitattributes")):
                self.assertEqual(kind, "none", path)
            elif path == "player.html" or parts[0] in ("ui", "app") and len(parts) > 1:
                self.assertEqual(kind, "page", path)
                if path == "player.html":
                    self.assertEqual(r.classify(path, host_differs=True), "host")
            else:
                self.assertEqual(kind, "worker", path)   # fail-safe: anything else restarts the worker

    def test_a_change_waits_for_its_strongest_class(self):
        rnd = random.Random(12)
        paths = ["README.md", "ui/a.js", "player.html", "music.py", "desktop/windows/runtime-lock.json"]
        for _ in range(500):
            change = rnd.sample(paths, rnd.randint(0, len(paths)))
            host = rnd.random() < 0.5
            kinds = r.classes(change, host)
            self.assertEqual(r.needs_restart(kinds), "music.py" in change or "desktop/windows/runtime-lock.json" in change)
            in_place = r.page_in_place(kinds)
            if in_place:
                self.assertTrue(set(change) & {"ui/a.js", "player.html"})
                self.assertFalse(r.needs_restart(kinds) or r.needs_pause(kinds))


class WriteWalk(unittest.TestCase):
    FILES = ["music.py", "ui/a.js", "ui/b.js", "player.html", "cache/x", "state/y", "runtime/z", "old.py", "mine.py",
             "UI/A.js", "OLD.py", "State/y"]   # the last three: other spellings, the same files on Windows
    KEPT = {"cache/x", "state/y", "runtime/z"}   # the listener's data and the runtime: never written (U24)

    def test_an_update_writes_only_what_it_brings(self):
        """Modelled as Windows sees it: the disk holds one file per name folded to one case."""
        rnd = random.Random(5)
        fold = str.casefold
        kept = {fold(f) for f in self.KEPT}
        for _ in range(4000):
            disk = {fold(f): rnd.choice("12") for f in self.FILES if rnd.random() < 0.6}
            previous = {f for f in self.FILES if rnd.random() < 0.5}
            spelling = {}
            for f in rnd.sample(self.FILES, len(self.FILES)):
                spelling.setdefault(fold(f), f)            # a commit spells each file once
            new = {f: rnd.choice("12") for f in spelling.values() if rnd.random() < 0.6}
            current = {f: disk[fold(f)] for f in set(new) | previous if fold(f) in disk}
            writes, deletes = r.exact_writes(previous, new, current)
            folded_new = {fold(f) for f in new}
            for f in writes:
                respelled = any(q != f and fold(q) == fold(f) for q in previous)
                self.assertTrue(fold(f) not in kept and (current.get(f) != new[f] or respelled), f)
            for f in deletes:
                self.assertTrue(fold(f) not in kept and f in previous and fold(f) not in folded_new and f in current, f)
            for f in new:   # a name the previous update spelled otherwise is written, so the disk takes the new one
                if fold(f) not in kept and any(q != f and fold(q) == fold(f) for q in previous):
                    self.assertIn(f, writes)
            after = dict(disk)
            after.update({fold(f): new[f] for f in writes})
            for f in deletes:
                after.pop(fold(f), None)
            for key in {fold(f) for f in self.FILES}:
                if key in kept:
                    self.assertEqual(after.get(key), disk.get(key), key)
                elif key in folded_new:
                    self.assertEqual(after.get(key), new[next(f for f in new if fold(f) == key)], key)
                elif any(fold(q) == key and q in current for q in previous):
                    self.assertNotIn(key, after)
                else:
                    self.assertEqual(after.get(key), disk.get(key), key)

    def test_the_page_order_puts_blocks_before_the_page(self):
        rnd = random.Random(6)
        for _ in range(500):
            paths = rnd.sample(self.FILES + ["app/i.png", "a.py"], rnd.randint(1, 8))
            order = r.write_order(paths)
            self.assertEqual(sorted(order), sorted(paths))
            if "player.html" in order:
                self.assertEqual(order[-1], "player.html")
            blocks = [i for i, p in enumerate(order) if p.startswith(("ui/", "app/"))]
            others = [i for i, p in enumerate(order) if not p.startswith(("ui/", "app/"))]
            if blocks and others:
                self.assertLess(max(blocks), min(others))

    def test_three_newest_backups_stay(self):
        rnd = random.Random(8)
        for _ in range(300):
            names = [f"{rnd.randint(0, 99999):05d}" for _ in range(rnd.randint(0, 8))]
            names = sorted(set(names))
            drop = r.backups_to_drop(list(reversed(names)))
            self.assertEqual(sorted(set(names) - set(drop)), names[-3:])


class HealthWalk(unittest.TestCase):
    def test_roll_back_only_on_evidence_and_quarantine_only_a_crash(self):
        rnd = random.Random(9)
        seen = set()
        for _ in range(5000):
            started = T0
            now = T0 + rnd.uniform(0, 1500)
            answered = None if rnd.random() < 0.5 else rnd.uniform(started, now)
            exited, tb = rnd.random() < 0.1, rnd.random() < 0.1
            p90 = None if rnd.random() < 0.5 else rnd.uniform(10, 400)
            verdict, reason = r.health(now, started, answered, exited, tb, p90)
            seen.add(verdict)
            limit = max(600, 3 * p90) if p90 else 600
            if verdict == "rollback":
                self.assertTrue(exited or tb or (answered is None and now - started >= limit))
                self.assertEqual(r.quarantines(reason), exited or tb)
            else:
                self.assertFalse(exited or tb)
                if answered is None:
                    self.assertLess(now - started, limit)
                    self.assertEqual(verdict, "wait")
                else:
                    self.assertEqual(verdict, "healthy" if now - answered >= 120 else "alive")
        self.assertEqual(seen, {"wait", "alive", "healthy", "rollback"})

    def test_quarantine_lifts_itself(self):
        rnd = random.Random(10)
        for _ in range(1000):
            at = T0 + rnd.uniform(0, 1000)
            entry = r.quarantine(at, "bad")
            later = at + rnd.uniform(0, 2 * 86400)
            self.assertEqual(r.quarantined(later, entry, "bad"), later - at < 86400)
            self.assertFalse(r.quarantined(later, entry, "bad", update_now=True))


class BoundaryWalk(unittest.TestCase):
    """A legacy exe swaps when boundary_at moves past its own record: it must move only in the listener's reported
    pause, never back, never right after a restart, and keep moving while a long pause lasts."""

    def test_boundary_at(self):
        for seed in SEEDS:
            rnd = random.Random(seed)
            now, stamp, pause_since, restarted = T0, 0, None, None
            moved_in_pause = 0
            last_move = None   # (time, the pause it moved in)
            for _ in range(2000):
                now += rnd.choice([1, 5, 10, 30])
                if rnd.random() < 0.03:
                    pause_since = None if pause_since is not None else now
                if rnd.random() < 0.01:
                    restarted = now
                new = r.boundary_at(now, stamp, pause_since, restarted)
                self.assertGreater(new, 0)
                self.assertGreaterEqual(new, stamp)
                if new != max(stamp, 1):
                    self.assertIsNotNone(pause_since, f"seed {seed}: moved outside a pause")
                    self.assertTrue(restarted is None or now - restarted >= 300, f"seed {seed}: right after a restart")
                    self.assertEqual(new, now)
                    if last_move is not None and last_move[1] == pause_since:
                        self.assertGreaterEqual(now - last_move[0], 300, f"seed {seed}: moved twice within 300 s")
                    last_move = (now, pause_since)
                    moved_in_pause += 1
                elif pause_since is not None and (restarted is None or now - restarted >= 300):
                    # it may stay only while the last stamp is from this pause and younger than 300 s
                    self.assertTrue(stamp >= pause_since and now - stamp < 300,
                                    f"seed {seed}: did not move in a pause at +{now - T0}")
                stamp = new
            self.assertGreater(moved_in_pause, 0)


class BackoffWalk(unittest.TestCase):
    def test_backoff_grows_and_is_capped(self):
        last = 0
        for n in range(1, 50):
            wait = r.backoff(n)
            self.assertGreaterEqual(wait, last)
            self.assertGreaterEqual(wait, 60)
            self.assertLessEqual(wait, 600)
            last = wait
        self.assertEqual(r.backoff(0), 0)


class SpacingWalk(unittest.TestCase):
    """Quiet periods come one after another; worker changes keep arriving and an exe waits. A period goes to one
    action at most; once a restart has proven healthy, the next period the exe can use goes to it."""

    def test_no_starvation_and_no_shared_period(self):
        for seed in SEEDS:
            rnd = random.Random(seed)
            exe_waiting, owed = True, False
            for period in range(200):
                worker_ready = rnd.random() < 0.8
                exe_ready = exe_waiting and rnd.random() < 0.7
                used = False
                actions = []
                for _ in range(3):   # the loop asks again within the same period
                    action = r.next_action(used, worker_ready, exe_ready, owed)
                    if action:
                        actions.append(action)
                        used = True
                self.assertLessEqual(len(actions), 1)
                if exe_ready and owed:
                    self.assertEqual(actions, ["exe"], f"seed {seed}: the exe starved in period {period}")
                elif worker_ready and not exe_ready:
                    self.assertEqual(actions, ["worker"], f"seed {seed}: the worker starved in period {period}")
                if actions == ["exe"]:
                    exe_waiting, owed = rnd.random() < 0.5, False
                elif actions == ["worker"]:
                    owed = exe_waiting   # the restart proved healthy while the exe waited
                if not exe_waiting and rnd.random() < 0.3:
                    exe_waiting = True
                if not worker_ready and not exe_ready:
                    self.assertEqual(actions, [])

    def test_restarts_are_spaced(self):
        rnd = random.Random(4)
        for _ in range(3000):
            last = None if rnd.random() < 0.1 else T0 - rnd.uniform(0, 1200)
            rollback, disk, aggressive = rnd.random() < 0.1, rnd.random() < 0.1, rnd.random() < 0.3
            failed = rnd.random() < 0.5
            ok = r.restart_spaced(T0, last, rollback, disk, aggressive, failed)
            self.assertEqual(ok, rollback or disk or (aggressive and not failed) or last is None or T0 - last >= 600)


class ExeWalk(unittest.TestCase):
    def test_an_exe_swaps_only_on_a_grant_or_when_the_worker_is_dead(self):
        rnd = random.Random(13)
        for _ in range(3000):
            now = T0
            started = now - rnd.uniform(0, 600)
            answer = None if rnd.random() < 0.2 else rnd.uniform(started - 100, now)
            beat = None if rnd.random() < 0.5 else rnd.uniform(0, 30)
            lease = None if rnd.random() < 0.5 else now - rnd.uniform(0, 400)
            dead = r.exe_swap_dead(now, started, answer, beat, lease)
            silent_since = started if answer is None or answer < started else answer
            self.assertEqual(dead, now - silent_since >= 300 and (beat is None or beat >= 15)
                             and (lease is None or now - lease >= 180))
            moment = rnd.choice(["pause", "no_page", "", "quiet", "boot"])
            busy, auto, aggressive = rnd.random() < 0.3, rnd.random() < 0.7, rnd.random() < 0.3
            self.assertEqual(r.exe_swap_allowed(moment, busy, auto, aggressive),
                             not busy and (aggressive or (moment in ("pause", "no_page") and auto)))

    def test_start_paused_only_after_what_the_module_did_in_a_pause(self):
        rnd = random.Random(14)
        for _ in range(3000):
            performed = None if rnd.random() < 0.1 else {
                "kind": rnd.choice(["lease", "host_write", "grant", "restart"]),
                "at": T0 - rnd.uniform(0, 300), "moment": rnd.choice(["pause", "no_page", "quiet"])}
            got = r.start_paused(T0, performed)
            if got:
                self.assertIn(performed["kind"], ("lease", "host_write"))
                self.assertEqual(performed["moment"], "pause")
                self.assertLessEqual(T0 - performed["at"], 120)
            elif performed and performed["kind"] in ("lease", "host_write") and performed["moment"] == "pause":
                self.assertGreater(T0 - performed["at"], 120)


class RecoveryWalk(unittest.TestCase):
    def test_recovery_never_acts_on_another_root_or_beside_a_live_helper(self):
        rnd = random.Random(15)
        for _ in range(2000):
            journal = None if rnd.random() < 0.1 else {"root": rnd.choice(["R", "other"]),
                                                       "phase": rnd.choice(["begun", "written", "done", "odd"])}
            beat = None if rnd.random() < 0.4 else rnd.uniform(0, 40)
            action = r.recover_action(journal, "R", beat)
            if not journal or journal["root"] != "R" or journal["phase"] == "done":
                self.assertEqual(action, "none")
            elif beat is not None and beat < 15:
                self.assertEqual(action, "wait")
            else:
                self.assertEqual(action, "finish" if journal["phase"] == "written" else "undo")


if __name__ == "__main__":
    unittest.main()
