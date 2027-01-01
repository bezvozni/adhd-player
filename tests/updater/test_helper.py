"""The restart helper's transaction: updater/helper.py and `updates.py restart <pid> --stage <dir>` (#330 step 14, rules
U9 to U12, #581).

Offline, in temporary folders. The old worker, the worker lock, the new worker's process and its /api/ping answer are
stand-ins (helper.Host); the swap, its backup, journal, mark and heartbeat are the real ones. Time is a clock the test
moves: the helper's waits of minutes take no time here.
"""

import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

import server
import updates
from tests.updater.test_stage import OTHER, SHA
from tests.updater.test_swap import OLD, Died, Swap, tree
from updater import boot, helper, rules, swap


class Clock:
    """Wall-clock seconds the test moves; starts now, because the mark and the heartbeat are real files."""

    def __init__(self):
        self.now = self.began = time.time()

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.now - self.began > 20000:   # a wait that never ends fails instead of hanging the suite
            raise AssertionError("the helper waited more than 20000 s of test time")


class Child:
    def __init__(self, world, pid, answer_at=0, exit_at=None, code=1):
        self.world, self.pid = world, pid
        self.born = world.clock()
        self.answer_at, self.exit_at, self.code = answer_at, exit_at, code
        self.loaded = (world.root / ".source-sha").read_text(encoding="utf-8")[:7]   # what it imported as it started
        self.killed = False

    def poll(self):
        if self.killed:
            return -9
        if self.exit_at is not None and self.world.clock() - self.born >= self.exit_at:
            return self.code
        return None

    def answers(self):
        return self.poll() is None and self.answer_at is not None and self.world.clock() - self.born >= self.answer_at


class World:
    """The machine as the helper sees it. `starts` says how each started worker behaves, in order; a start past the
    list comes up at once."""

    def __init__(self, test, starts=(), old_goes=True, lock_free=True):
        self.test, self.root, self.clock = test, test.root, test.clock
        self.starts, self.old_goes, self.lock_free = list(starts), old_goes, lock_free
        self.children, self.events, self.lines = [], [], []
        self.locked = False

    def host(self):
        return helper.Host(old_gone=self.old_gone, take_lock=self.take_lock, packages=self.packages,
                           start=self.start, ping=self.ping, stop=self.stop, log=self.lines.append,
                           locked=lambda: self.held())

    def old_gone(self):
        # U10: the old worker exits only once the helper beats, so the heartbeat and the mark are there by now.
        self.events.append(("old_gone", boot.heartbeat_age(self.root) is not None and (self.root / boot.LOCK).is_dir()))
        return self.old_goes

    def held(self):
        """Someone else holds the worker lock: a stand-in for desktop.is_locked."""
        return self.locked or not self.lock_free

    def take_lock(self):
        self.events.append(("lock", self.lock_free))
        if not self.lock_free:
            return None
        self.locked = True

        def release():
            self.events.append(("unlock",))
            self.locked = False
        return release

    def packages(self):
        self.events.append(("packages", self.locked, (self.root / ".source-sha").read_text(encoding="utf-8")))

    def start(self):
        self.test.assertFalse(self.locked, "a worker starts only once the helper has let the lock go")
        behaviour = self.starts.pop(0) if self.starts else {}
        child = Child(self, 4000 + len(self.children), **behaviour)
        self.children.append(child)
        self.events.append(("start", child.pid, child.loaded))
        return child

    def ping(self):
        for child in reversed(self.children):
            if child.answers():
                return {"ok": True, "root": str(self.root), "pid": child.pid, "loaded_sha": child.loaded}
        return None

    def stop(self, child):
        self.events.append(("stop", child.pid))
        child.killed = True


class Folder(Swap):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.installed()
        self.old = tree(self.root)
        self.folder = self.staged(self.new_files(music_dot_py="new()\n", ui__new_dot_js="n()\n"))

    def run_helper(self, world, folder=None):
        self.started = self.clock()
        return helper.run(self.root, 1234, folder or self.folder, world.host(), clock=self.clock,
                          sleep=self.clock.sleep, monotonic=self.clock)

    def assert_new(self):
        self.assertEqual((self.root / "music.py").read_text(encoding="utf-8"), "new()\n")
        self.assertEqual((self.root / ".source-sha").read_text(encoding="utf-8"), SHA)

    def assert_old(self):
        self.assertEqual(tree(self.root), self.old)

    def assert_released(self):
        self.assertFalse((self.root / boot.LOCK).exists())
        self.assertFalse((self.root / boot.HEARTBEAT).exists())


class Transaction(Folder):
    def test_a_healthy_update_is_written_after_the_old_worker_left_and_checked_for_two_minutes(self):
        world = World(self, starts=[{"answer_at": 40}])
        result = self.run_helper(world)
        self.assertEqual(result, {"sha": SHA, "result": "healthy"})
        self.assert_new()
        self.assertEqual(swap.journal(self.root)["phase"], "done")
        kinds = [e[0] for e in world.events]
        self.assertEqual(kinds, ["old_gone", "lock", "packages", "unlock", "start"])
        self.assertTrue(world.events[0][1], "the heartbeat and the mark come before the wait for the old worker (U10)")
        self.assertEqual(world.events[2], ("packages", True, SHA))   # written, and under the worker lock (U9)
        self.assertEqual(world.events[-1][2], SHA[:7])               # the new worker loads the new commit
        self.assertGreaterEqual(self.clock() - world.children[0].born, 40 + rules.HEALTH_ALIVE)
        self.assertEqual(len(world.children), 1)
        self.assertIsNone(helper.read_quarantine(self.root))
        self.assert_released()

    def test_the_heartbeat_is_beaten_after_each_file(self):
        beats = []
        real = boot._beat
        with mock.patch.object(boot, "_beat", side_effect=lambda root: (beats.append(swap.journal(root)), real(root))):
            self.run_helper(World(self))
        during = [b for b in beats if b and b.get("phase") == "begun"]
        self.assertGreaterEqual(len(during), 2)   # one per written file, while the journal says "begun"

    def test_a_worker_that_crashes_at_its_start_is_rolled_back_and_its_commit_quarantined(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 3, "code": 1}, {"answer_at": 5}])
        result = self.run_helper(world)
        self.assertEqual((result["result"], result["reason"], result["started"]), ("rolled_back", "exited", True))
        self.assert_old()
        self.assertEqual([e[0] for e in world.events],
                         ["old_gone", "lock", "packages", "unlock", "start", "stop", "lock", "packages", "unlock",
                          "start"])
        self.assertEqual(world.events[-3], ("packages", True, OLD))   # the previous version's packages, under the lock
        self.assertEqual(world.events[-1][2], OLD[:7])   # the previous version comes back
        entry = helper.read_quarantine(self.root)
        self.assertEqual((entry["sha"], entry["reason"]), (SHA, "exited"))
        self.assertTrue(helper.held_back(self.root, SHA, self.clock()))
        self.assertFalse(helper.held_back(self.root, SHA, self.clock() + rules.QUARANTINE_FOR))
        self.assert_released()

    def test_a_worker_that_crashes_after_it_answered_is_rolled_back_too(self):
        world = World(self, starts=[{"answer_at": 10, "exit_at": 60, "code": 3}])
        self.assertEqual(self.run_helper(world)["reason"], "exited")
        self.assert_old()

    def test_a_traceback_before_the_first_answer_rolls_back(self):
        err = self.root / helper.WORKER_ERR
        err.parent.mkdir(parents=True, exist_ok=True)
        err.write_text("Traceback (most recent call last):\n  an old one, before this start\n", encoding="utf-8")
        world = World(self, starts=[{"answer_at": None}])
        real = world.start

        def start():
            child = real()
            if len(world.children) == 1:   # the new commit writes its traceback and hangs
                with open(err, "a", encoding="utf-8") as out:
                    out.write("Traceback (most recent call last):\n  File \"music.py\"\nImportError: x\n")
            return child
        world.start = start
        result = self.run_helper(world)
        self.assertEqual((result["result"], result["reason"]), ("rolled_back", "traceback"))
        self.assertEqual(helper.read_quarantine(self.root)["reason"], "traceback")
        self.assert_old()

    def test_a_traceback_after_the_first_answer_is_no_evidence(self):
        # A background thread of a worker that already answers can log a traceback and play on.
        err = self.root / helper.WORKER_ERR
        world = World(self, starts=[{"answer_at": 5}])
        real = world.ping

        def ping():
            answer = real()
            if answer:
                err.parent.mkdir(parents=True, exist_ok=True)
                err.write_text("Traceback (most recent call last):\n  in a thread\n", encoding="utf-8")
            return answer
        world.ping = ping
        self.assertEqual(self.run_helper(world)["result"], "healthy")

    def test_an_old_traceback_in_the_error_file_is_no_evidence(self):
        err = self.root / helper.WORKER_ERR
        err.parent.mkdir(parents=True, exist_ok=True)
        err.write_text("Traceback (most recent call last):\n  from an earlier run\n", encoding="utf-8")
        self.assertEqual(self.run_helper(World(self, starts=[{"answer_at": 30}]))["result"], "healthy")
        self.assert_new()

    def test_no_answer_rolls_back_at_the_limit_without_a_quarantine(self):
        world = World(self, starts=[{"answer_at": None}])
        result = self.run_helper(world)
        self.assertEqual((result["result"], result["reason"]), ("rolled_back", "timeout"))
        self.assertGreaterEqual(self.clock() - world.children[0].born, rules.give_up_after())
        self.assertIsNone(helper.read_quarantine(self.root))   # U12: a timeout is no crash
        self.assert_old()

    def test_a_slow_start_that_answers_in_time_is_never_rolled_back(self):
        world = World(self, starts=[{"answer_at": rules.HEALTH_GIVE_UP - 5}])
        self.assertEqual(self.run_helper(world)["result"], "healthy")
        self.assert_new()

    def test_an_answer_from_the_old_commit_is_not_health(self):
        # A worker that answers but still reports the previous commit (an older folder started) is not the new one.
        world = World(self, starts=[{"answer_at": 1}])
        real = world.start

        def start():
            child = real()
            child.loaded = OLD[:7]
            return child
        world.start = start
        self.assertEqual(self.run_helper(world)["reason"], "timeout")

    def test_a_quarantined_commit_is_not_written_and_update_now_clears_it(self):
        helper._put_in_quarantine(self.root, SHA, self.clock(), "exited")
        world = World(self)
        self.assertEqual(self.run_helper(world)["result"], "refused")
        self.assertEqual(world.events, [])   # the old worker is never told to go: it stays and leads (U10)
        self.assertFalse((self.root / helper.GO).exists())
        self.assert_old()
        self.put({"state/update-now": ""})
        self.assertEqual(self.run_helper(World(self))["result"], "healthy")
        self.assert_new()

    def test_only_the_new_worker_of_this_folder_counts_as_the_answer(self):
        key = str(self.root)
        self.assertTrue(helper._as_new({"root": key, "pid": 5, "loaded_sha": SHA}, 1234, self.root, SHA))
        self.assertTrue(helper._as_new({"root": key + os.sep + ".", "pid": 5, "loaded_sha": SHA[:7]}, 1234, self.root,
                                       SHA))   # another spelling of the same folder, a short sha
        self.assertFalse(helper._as_new({"root": key, "pid": 1234, "loaded_sha": SHA}, 1234, self.root, SHA))
        self.assertFalse(helper._as_new({"root": str(self.root.parent), "pid": 5, "loaded_sha": SHA}, 1234,
                                        self.root, SHA))
        self.assertFalse(helper._as_new({"root": key, "pid": 5, "loaded_sha": SHA[:6]}, 1234, self.root, SHA))
        self.assertFalse(helper._as_new(None, 1234, self.root, SHA))

    def test_a_thread_traceback_before_the_first_answer_is_no_evidence(self):
        err = self.root / helper.WORKER_ERR
        err.parent.mkdir(parents=True, exist_ok=True)
        err.write_text("", encoding="utf-8")
        world = World(self, starts=[{"answer_at": 20}])
        real = world.start

        def start():
            child = real()
            with open(err, "a", encoding="utf-8") as out:
                out.write("Exception in thread collect:\nTraceback (most recent call last):\n  x\nOSError: y\n")
            return child
        world.start = start
        self.assertEqual(self.run_helper(world)["result"], "healthy")

    def test_a_chained_thread_traceback_is_no_evidence_but_a_later_main_one_is(self):
        err = self.root / helper.WORKER_ERR
        err.parent.mkdir(parents=True, exist_ok=True)
        thread = ("Exception in thread volume:\nTraceback (most recent call last):\n  x\nKeyError: 1\n\n"
                  "During handling of the above exception, another exception occurred:\n\n"
                  "Traceback (most recent call last):\n  y\nValueError: 2\n")
        err.write_text(thread, encoding="utf-8")
        self.assertFalse(helper._traceback_since(self.root, 0))
        err.write_text(thread + "Traceback (most recent call last):\n  File \"music.py\"\nImportError: z\n",
                       encoding="utf-8")
        self.assertTrue(helper._traceback_since(self.root, 0))

    def test_a_refused_update_takes_no_mark_and_names_no_worker(self):
        helper._put_in_quarantine(self.root, SHA, self.clock(), "exited")
        with mock.patch.object(boot.Mark, "take") as take, mock.patch.object(helper, "_signal") as signal:
            self.assertEqual(self.run_helper(World(self))["result"], "refused")
        take.assert_not_called()
        signal.assert_not_called()

    def test_the_old_worker_is_named_after_the_beat_and_forgotten_at_the_end(self):
        world = World(self)
        real, seen = world.old_gone, []

        def old_gone():
            go = self.root / helper.GO
            seen.append((go.read_text(encoding="ascii") if go.exists() else None, boot.heartbeat_age(self.root)))
            return real()
        world.old_gone = old_gone
        order = []
        real_beat, real_signal = boot.Mark.beat, helper._signal
        with mock.patch.object(boot.Mark, "beat", lambda mark: (order.append("beat"), real_beat(mark))), \
                mock.patch.object(helper, "_signal", lambda *a: (order.append("signal"), real_signal(*a))):
            self.assertEqual(self.run_helper(world)["result"], "healthy")
        self.assertEqual(order, ["beat", "signal"])
        self.assertEqual(seen[0][0], "1234")
        self.assertFalse((self.root / helper.GO).exists())

    def test_another_commit_is_not_held_back_by_a_quarantine(self):
        helper._put_in_quarantine(self.root, OTHER, self.clock(), "exited")
        self.assertEqual(self.run_helper(World(self))["result"], "healthy")

    def test_nothing_is_written_or_started_while_the_old_worker_runs(self):
        world = World(self, old_goes=False)
        self.assertEqual(self.run_helper(world)["result"], "busy")
        self.assertEqual([e[0] for e in world.events], ["old_gone"])
        self.assertEqual(world.children, [])
        self.assert_old()
        self.assert_released()

    def test_nothing_is_written_or_started_while_an_answering_worker_holds_the_lock(self):
        world = World(self, lock_free=False)
        world.ping = lambda: {"ok": True, "root": str(self.root), "pid": 99, "loaded_sha": OLD[:7]}
        self.assertEqual(self.run_helper(world)["result"], "busy")
        self.assertGreaterEqual(sum(1 for e in world.events if e[0] == "lock"), 2)   # it waited for the lock
        self.assertEqual(world.children, [])
        self.assert_old()
        self.assert_released()

    def test_a_lock_that_stays_held_with_no_worker_answering_still_starts_one(self):
        # The old worker is gone; silence is the worst outcome, so the previous version is started (ensure-worker
        # decides for itself whether one already runs).
        world = World(self, lock_free=False)
        result = self.run_helper(world)
        self.assertEqual((result["result"], result["started"]), ("not_written", True))
        self.assertGreaterEqual(self.clock() - self.started, helper.LOCK_WAIT)
        self.assertEqual(world.events[-1][2], OLD[:7])
        self.assert_old()

    def test_a_lock_that_cannot_be_taken_at_all_writes_nothing(self):
        world = World(self)

        def take_lock():
            raise OSError("the lock file cannot be opened")
        world.take_lock = take_lock
        result = self.run_helper(world)
        self.assertEqual((result["result"], result["started"]), ("not_written", True))
        self.assert_old()

    def test_it_waits_for_another_start_that_holds_the_mark(self):
        other = boot.Mark(self.root)
        self.assertTrue(other.take(time.time()))
        world = World(self)
        with mock.patch.object(boot.Mark, "take", lambda mark, now: False if mark is not other else True):
            self.assertEqual(self.run_helper(world)["result"], "busy")
        self.assertEqual(world.events, [])   # the old worker is not told to go: it never saw a heartbeat
        self.assert_old()
        other.release()

    def test_a_half_swap_is_recovered_before_the_new_one(self):
        cut = self.staged(self.new_files(server_dot_py="half()\n", ui__half_dot_js="h()\n"), sha=OTHER)
        beats = iter([None, Died()])

        def beat():
            step = next(beats)
            if step:
                raise step   # the process ends here: the journal stays "begun"
        with self.assertRaises(Died):
            swap.swap(cut, self.root, beat=beat)
        self.assertEqual(swap.journal(self.root)["phase"], "begun")
        folder = self.staged(self.new_files(music_dot_py="new()\n", ui__new_dot_js="n()\n"))   # one stage at a time
        world = World(self)
        self.assertEqual(self.run_helper(world, folder)["result"], "healthy")
        self.assert_new()
        self.assertEqual((self.root / "server.py").read_text(encoding="utf-8"), self.old["server.py"])
        self.assertTrue(any("half swap was undone" in line for line in world.lines))

    def test_a_broken_stage_writes_nothing_and_the_old_worker_stays(self):
        broken = self.root.parent / "not-a-stage"
        broken.mkdir()
        world = World(self)
        self.assertEqual(self.run_helper(world, broken)["result"], "refused")
        self.assertEqual(world.events, [])
        self.assert_old()

    def test_a_checkout_is_never_written(self):
        (self.root / ".git").mkdir()
        world = World(self)
        self.assertEqual(self.run_helper(world)["result"], "refused")
        self.assertEqual(world.events, [])
        self.assertEqual((self.root / "music.py").read_text(encoding="utf-8"), self.old["music.py"])

    def assert_no_wait_at_start(self, world):
        """Each worker the helper starts recovers at once: its music.py never waits for this helper's heartbeat."""
        real = world.start
        waits = []

        def start():
            began = self.clock()
            done = boot.recover_at_start(self.root, sleep=self.clock.sleep, clock=self.clock, monotonic=self.clock)
            waits.append((done, self.clock() - began))
            return real()
        world.start = start
        return waits

    def test_a_swap_whose_finish_failed_is_undone_before_a_worker_starts(self):
        world = World(self)
        waits = self.assert_no_wait_at_start(world)
        with mock.patch.object(swap, "finish", side_effect=OSError("held by a scanner")):
            result = self.run_helper(world)
        self.assertEqual((result["result"], result["started"]), ("not_written", True))
        self.assertEqual(swap.journal(self.root)["phase"], "done")
        self.assert_old()
        self.assertEqual([w[1] for w in waits], [0])

    def test_a_swap_left_pending_lets_the_worker_recover_it_at_once(self):
        world = World(self)
        waits = self.assert_no_wait_at_start(world)
        with mock.patch.object(swap, "finish", side_effect=OSError("held")), \
                mock.patch.object(swap, "undo", side_effect=OSError("held too")):
            result = self.run_helper(world)
            self.assertEqual(swap.journal(self.root)["phase"], "written")
        self.assertEqual(result["result"], "not_written")
        # The mark was let go first: the start's own recovery tries at once (it fails here too: finish is broken).
        self.assertEqual(waits, [("error", 0)])

    def test_a_restore_cut_off_half_way_is_completed_before_the_worker_starts(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 2}, {"answer_at": 1}])
        real = swap._put_back
        calls = []

        def put_back(root, record, backup):
            calls.append(1)
            if len(calls) == 1:   # the restore's own put-back stops after the first file
                target = Path(root) / record["saved"][0]
                target.write_bytes((backup / "files" / record["saved"][0]).read_bytes())
                raise OSError("cut off")
            return real(root, record, backup)
        waits = []
        with mock.patch.object(swap, "_put_back", side_effect=put_back):
            real_start = world.start

            def start():
                if len(world.children) == 1:
                    waits.append(boot.recover_at_start(self.root, sleep=self.clock.sleep, clock=self.clock,
                                                       monotonic=self.clock))
                return real_start()
            world.start = start
            result = self.run_helper(world)
        self.assertEqual((result["result"], result["started"]), ("restore_failed", True))
        self.assertEqual(waits, ["none"])   # the helper completed it while it held the lock
        self.assert_old()

    def successor(self, world, sha=SHA, answers_after=0, root=None):
        """Another worker answers `answers_after` seconds after the first child has ended (ensure-worker found one
        running, or the child restarted itself); until then it holds the worker lock, preparing its database."""
        ping, held = world.ping, world.held
        other = {"ok": True, "root": str(root or self.root), "pid": 5000, "loaded_sha": sha[:7]}

        def ended_for():
            child = world.children[0] if world.children else None
            return None if child is None or child.poll() != 0 else self.clock() - child.born - child.exit_at
        world.ping = lambda: other if (ended_for() or -1) >= answers_after else ping()
        world.held = lambda: ended_for() is not None or held()

    def test_a_worker_that_holds_the_lock_but_answers_minutes_later_is_left_running(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 1, "code": 0}])
        self.successor(world, answers_after=300)
        self.assertEqual(self.run_helper(world)["result"], "other")
        self.assertEqual(len(world.children), 1)
        self.assert_new()

    def test_another_worker_of_this_folder_is_left_running(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 1, "code": 0}])
        self.successor(world)
        self.assertEqual(self.run_helper(world)["result"], "other")
        self.assert_new()

    def test_a_restart_that_takes_the_lock_a_few_seconds_later_is_left_running(self):
        # The child restarted itself: its helper installs packages, then starts a worker that takes the lock.
        world = World(self, starts=[{"answer_at": 2, "exit_at": 5, "code": 0}])
        child_ended = lambda: world.children and world.children[0].poll() == 0
        world.held = lambda: bool(child_ended()) and self.clock() - world.children[0].born >= 5 + 10
        ping = world.ping
        successor = {"ok": True, "root": str(self.root), "pid": 5000, "loaded_sha": SHA[:7]}
        # Its successor holds the lock from 10 s after the exit and answers only after its database, 120 s after.
        world.ping = lambda: successor if child_ended() and self.clock() - world.children[0].born >= 5 + 120 else ping()
        self.assertEqual(self.run_helper(world)["result"], "other")
        self.assert_new()

    def test_a_successor_that_holds_the_lock_and_crashes_is_rolled_back(self):
        # The exe's own start won the lock after the write, and the new commit crashes in it before it answers.
        world = World(self, starts=[{"answer_at": None, "exit_at": 1, "code": 0}, {"answer_at": 1}])
        err = self.root / helper.WORKER_ERR
        crashed = []

        def held():
            child = world.children[0]
            if self.clock() - child.born < 100:
                return child.poll() == 0
            if not crashed:
                crashed.append(1)
                err.parent.mkdir(parents=True, exist_ok=True)
                with open(err, "a", encoding="utf-8") as out:
                    out.write("Traceback (most recent call last):\n  File \"worker.py\"\nImportError: x\n")
            return False
        world.held = held
        result = self.run_helper(world)
        self.assertEqual((result["result"], result["reason"], result["started"]), ("rolled_back", "traceback", True))
        self.assertEqual(helper.read_quarantine(self.root)["reason"], "traceback")
        self.assert_old()

    def test_a_request_traceback_of_a_worker_that_then_restarted_itself_is_no_crash(self):
        # socketserver prints a failed request's traceback to stderr; the worker plays on and later restarts itself.
        world = World(self, starts=[{"answer_at": 5, "exit_at": 60, "code": 0}])
        err = self.root / helper.WORKER_ERR
        real = world.ping

        def ping():
            answer = real()
            if answer and not err.exists():
                err.parent.mkdir(parents=True, exist_ok=True)
                err.write_text("Exception occurred during processing of request from ('127.0.0.1', 5)\n"
                               "Traceback (most recent call last):\n  x\nConnectionAbortedError: y\n",
                               encoding="utf-8")
            return answer
        world.ping = ping
        self.successor(world, answers_after=20)
        self.assertEqual(self.run_helper(world)["result"], "other")
        self.assertIsNone(helper.read_quarantine(self.root))
        self.assert_new()

    def test_a_successor_that_vanishes_without_a_trace_is_rolled_back(self):
        # A lock that lingers after the child's own exit, then nobody: not "other".
        world = World(self, starts=[{"answer_at": None, "exit_at": 1, "code": 0}, {"answer_at": 1}])
        world.held = lambda: world.children[0].poll() == 0 and self.clock() - world.children[0].born < 20
        result = self.run_helper(world)
        self.assertEqual((result["result"], result["reason"]), ("rolled_back", "ended"))
        self.assertIsNone(helper.read_quarantine(self.root))
        self.assert_old()

    def test_a_lock_held_for_ever_without_an_answer_times_out(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 1, "code": 0}, {"answer_at": 1}])
        world.held = lambda: world.children[0].poll() == 0
        real, calls = world.take_lock, []
        world.take_lock = lambda: calls.append(1) or (real() if len(calls) == 1 or not world.held() else None)
        result = self.run_helper(world)
        self.assertEqual(result["reason"], "timeout")
        self.assertGreaterEqual(self.clock() - world.children[0].born, 1 + rules.give_up_after())

    def test_a_worker_that_ended_without_an_error_and_left_nobody_is_rolled_back(self):
        # ensure-worker ended at once (a false "another worker runs", or a bug of the new commit): silence otherwise.
        world = World(self, starts=[{"answer_at": None, "exit_at": 1, "code": 0}, {"answer_at": 1}])
        result = self.run_helper(world)
        self.assertGreaterEqual(world.children[1].born - world.children[0].born, 1 + helper.OTHER_WAIT)
        self.assertEqual((result["result"], result["reason"], result["started"]), ("rolled_back", "ended", True))
        self.assertIsNone(helper.read_quarantine(self.root))   # no crash was seen
        self.assertEqual(world.events[-1][2], OLD[:7])
        self.assert_old()

    def test_a_worker_of_another_folder_is_no_answer(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 1, "code": 0}, {"answer_at": 1}])
        stranger = {"ok": True, "root": str(self.root.parent), "pid": 5000, "loaded_sha": SHA[:7]}
        ping = world.ping
        world.ping = lambda: ping() or stranger
        result = self.run_helper(world)
        self.assertEqual((result["reason"], result["started"]), ("ended", True))
        self.assertEqual(len(world.children), 2)

    def test_a_stranger_on_the_port_does_not_stop_a_start_when_the_lock_stays_held(self):
        world = World(self, lock_free=False, starts=[{"answer_at": None}])
        world.ping = lambda: {"ok": True, "root": str(self.root.parent), "pid": 5000, "loaded_sha": OLD[:7]}
        result = self.run_helper(world)
        self.assertEqual((result["result"], len(world.children)), ("not_written", 1))
        self.assertFalse(result["started"])   # the stranger's answer is not this folder's worker coming up

    def test_a_stranger_on_the_port_does_not_stop_the_start_after_a_rollback(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 2}])
        stranger = {"ok": True, "root": str(self.root.parent), "pid": 5000, "loaded_sha": OLD[:7]}
        real, calls = world.take_lock, []
        world.take_lock = lambda: calls.append(1) or (real() if len(calls) == 1 else None)
        world.ping = lambda: stranger
        result = self.run_helper(world)
        self.assertEqual((result["result"], len(world.children)), ("restore_failed", 2))

    def test_a_worker_that_answered_and_ended_itself_is_not_watched_on(self):
        world = World(self, starts=[{"answer_at": 2, "exit_at": 5, "code": 0}])
        self.successor(world)
        self.assertEqual(self.run_helper(world)["result"], "other")
        self.assertLess(self.clock() - world.children[0].born, rules.HEALTH_ALIVE)
        self.assert_released()

    def test_a_start_that_fails_is_tried_again(self):
        world = World(self)
        real, calls = world.start, []
        world.start = lambda: calls.append(1) or (None if len(calls) == 1 else real())
        self.assertEqual(self.run_helper(world)["result"], "healthy")

    def test_a_worker_that_never_starts_puts_back_the_previous_version_without_a_quarantine(self):
        world = World(self)
        real, calls = world.start, []
        world.start = lambda: calls.append(1) or (None if len(calls) <= 2 else real())
        result = self.run_helper(world)
        self.assertEqual((result["result"], result["reason"], result["started"]), ("rolled_back", "not_started", True))
        self.assertIsNone(helper.read_quarantine(self.root))   # no process, no evidence against the commit
        self.assert_old()

    def test_a_clock_step_does_not_roll_back_a_slow_start(self):
        world = World(self, starts=[{"answer_at": 100}])
        steady = Clock()
        world.clock = steady   # the worker comes up 100 s after its start, whatever the wall clock says
        real = self.clock.sleep

        def sleep(seconds):
            real(seconds)
            steady.sleep(seconds)
            if len(world.events) == 5 and not getattr(sleep, "stepped", False):
                sleep.stepped = True
                self.clock.now += 3600   # the wall clock jumps an hour ahead (a time sync)
        result = helper.run(self.root, 1234, self.folder, world.host(), clock=self.clock, sleep=sleep,
                            monotonic=steady)
        self.assertEqual(result["result"], "healthy")

    def test_a_failed_restore_still_starts_a_worker(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 2}, {"answer_at": 1}])
        with mock.patch.object(swap, "restore", side_effect=swap.SwapError("in the way")):
            result = self.run_helper(world)
        self.assertEqual((result["result"], result["started"]), ("restore_failed", True))
        self.assertEqual(helper.read_quarantine(self.root)["sha"], SHA)   # a crash all the same
        self.assertEqual(len(world.children), 2)

    def test_a_rollback_waits_for_the_killed_workers_lock(self):
        # Windows lets a killed process's lock go only after a while.
        world = World(self, starts=[{"answer_at": None, "exit_at": 2}])
        real, calls = world.take_lock, []

        def take_lock():
            calls.append(1)
            return real() if len(calls) == 1 or len(calls) > 4 else None
        world.take_lock = take_lock
        result = self.run_helper(world)
        self.assertEqual((result["result"], result["started"]), ("rolled_back", True))
        self.assert_old()
        self.assert_released()

    def test_a_lock_file_held_for_a_moment_by_a_scanner_is_waited_for(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 2}])
        real, calls = world.take_lock, []

        def take_lock():
            calls.append(1)
            if len(calls) == 2:
                raise OSError("sharing violation")
            return real()
        world.take_lock = take_lock
        self.assertEqual(self.run_helper(world)["result"], "rolled_back")
        self.assert_old()

    def test_an_unexpected_error_in_the_restore_lets_the_lock_go(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 2}])
        with mock.patch.object(swap, "restore", side_effect=RuntimeError("bug")):
            with self.assertRaises(RuntimeError):
                self.run_helper(world)
        self.assertFalse(world.locked)   # updates._restart_staged then starts a worker that can take it
        self.assert_released()

    def test_a_rollback_whose_lock_stays_held_still_quarantines_and_starts_a_worker(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 2}])
        real, calls = world.take_lock, []

        def take_lock():
            calls.append(1)
            return real() if len(calls) == 1 else None
        world.take_lock = take_lock
        result = self.run_helper(world)
        self.assertEqual((result["result"], result["started"]), ("restore_failed", True))
        self.assertEqual(helper.read_quarantine(self.root)["sha"], SHA)
        self.assertEqual(len(world.children), 2)   # nobody answered, so a worker was started
        self.assert_released()

    def test_a_rollback_whose_lock_is_held_by_an_answering_worker_leaves_it(self):
        world = World(self, starts=[{"answer_at": None, "exit_at": 2}])
        real, calls = world.take_lock, []
        other = {"ok": True, "root": str(self.root), "pid": 99, "loaded_sha": SHA[:7]}
        ping, answering = world.ping, []
        world.ping = lambda: other if answering else ping()

        def take_lock():
            calls.append(1)
            if len(calls) == 1:
                return real()
            answering.append(1)   # ensure-worker started one meanwhile
            return None
        world.take_lock = take_lock
        self.assertEqual(self.run_helper(world)["result"], "restore_failed")
        self.assertEqual(len(world.children), 1)
        self.assertEqual(helper.read_quarantine(self.root)["sha"], SHA)
        self.assert_released()


class RealProcesses(Folder):
    """updates.py's side: the command line, the history line, and the old worker waiting for the heartbeat."""

    def test_the_command_line_passes_the_stage(self):
        with mock.patch.object(updates, "_restart_staged", return_value={"result": "healthy"}) as staged, \
                mock.patch.object(updates, "_restart_steps") as plain, mock.patch.object(updates, "record") as record:
            self.assertTrue(updates._restart_main("1234", root=self.root, stage=str(self.folder)))
        staged.assert_called_once()
        self.assertEqual(staged.call_args.args[:2], ("1234", Path(self.folder)))
        plain.assert_not_called()
        self.assertEqual(record.call_args.kwargs["result"], "healthy")
        with mock.patch.object(updates, "_restart_steps", return_value=True) as plain, \
                mock.patch.object(updates, "record"):
            self.assertTrue(updates._restart_main("1234", root=self.root))   # U22: without --stage, as before
        plain.assert_called_once()

    def test_the_command_line_is_read_as_the_helper_is_started(self):
        import runpy
        for argv, want in ((["restart", "1234", "--stage", "S"], ("1234", "S")),
                           (["restart", "--stage", "S", "1234"], ("1234", "S")),
                           (["restart", "1234"], ("1234", None)), (["restart"], ("", None))):
            calls = []
            with mock.patch.object(updates.sys, "argv", ["updates.py"] + argv), \
                    mock.patch("builtins.print"):
                namespace = runpy.run_path(updates.__file__, init_globals={"__builtins__": __builtins__},
                                           run_name="not-main")
                namespace["_restart_main"] = lambda pid, stage=None: calls.append((pid, stage))
                code = compile(Path(updates.__file__).read_text(encoding="utf-8").split('if __name__ == "__main__":')[1]
                               .replace("\n    ", "\n"), "updates-main", "exec")
                exec(code, namespace)
            self.assertEqual(calls, [want], argv)

    def test_the_transaction_runs_with_the_real_calls_of_updates(self):
        calls = {}

        def run(root, pid, stage, host):
            calls.update(root=root, pid=pid, stage=stage, host=host)
            return {"result": "healthy", "sha": SHA}
        with mock.patch.object(helper, "run", side_effect=run):
            done = updates._restart_staged("77", self.folder, self.root, lambda msg: None)
        self.assertEqual(done["result"], "healthy")
        self.assertEqual((calls["root"], calls["pid"], calls["stage"]), (self.root, "77", self.folder))
        self.assertIs(calls["host"].ping, updates._ping)

    def test_a_transaction_that_raises_still_starts_the_worker(self):
        with mock.patch.object(helper, "run", side_effect=RuntimeError("bug")), \
                mock.patch.object(updates, "_start_worker", return_value=True) as start:
            done = updates._restart_staged("77", self.folder, self.root, lambda msg: None)
        self.assertEqual((done["result"], done["started"]), ("error", True))
        start.assert_called_once()

    def test_the_old_worker_waits_for_the_heartbeat_before_it_exits(self):
        clock = Clock()
        self.assertFalse(updates.helper_beats(self.root, clock(), wait=3, clock=clock, sleep=clock.sleep))
        path = self.root / boot.HEARTBEAT
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        os.utime(path, (clock() - 60, clock() - 60))   # an old heartbeat of another writer is not this helper's
        self.assertFalse(updates.helper_beats(self.root, clock(), wait=3, clock=clock, sleep=clock.sleep))
        os.utime(path, (clock(), clock()))
        self.assertFalse(updates.helper_beats(self.root, clock(), wait=3, clock=clock, sleep=clock.sleep, pid=77),
                         "a fresh heartbeat of another start is not this worker's helper")
        go = self.root / updates.HELPER_GO
        go.write_text("78", encoding="ascii")
        os.utime(path, (clock(), clock()))
        self.assertFalse(updates.helper_beats(self.root, clock(), wait=3, clock=clock, sleep=clock.sleep, pid=77))
        go.write_text("77", encoding="ascii")
        os.utime(path, (clock(), clock()))
        self.assertTrue(updates.helper_beats(self.root, clock(), wait=3, clock=clock, sleep=clock.sleep, pid=77))

    def test_without_a_heartbeat_the_old_worker_stays_and_leads_again(self):
        with mock.patch.object(updates, "_retire_volume_owner"), \
                mock.patch.object(updates, "_unretire_volume_owner") as unretire, \
                mock.patch.object(updates.time, "sleep"), mock.patch.object(updates.subprocess, "Popen") as popen, \
                mock.patch.object(updates, "helper_beats", return_value=False), \
                mock.patch.object(updates.os, "_exit") as exit_:
            with self.assertRaises(RuntimeError):
                updates.restart_worker(self.root, stage=self.folder)
        self.assertEqual(popen.call_args.args[0][-4:], ["restart", str(os.getpid()), "--stage", str(self.folder)])
        unretire.assert_called_once()
        exit_.assert_not_called()

    def test_with_a_heartbeat_the_old_worker_exits(self):
        with mock.patch.object(updates, "_retire_volume_owner"), mock.patch.object(updates.time, "sleep"), \
                mock.patch.object(updates.subprocess, "Popen"), mock.patch.object(updates, "record"), \
                mock.patch.object(updates, "helper_beats", return_value=True) as beats, \
                mock.patch.object(updates.os, "_exit") as exit_:
            updates.restart_worker(self.root, stage=self.folder)
        beats.assert_called_once()
        exit_.assert_called_once_with(0)

    def test_a_restart_without_a_stage_does_not_wait_for_a_heartbeat(self):
        with mock.patch.object(updates, "_retire_volume_owner"), mock.patch.object(updates.time, "sleep"), \
                mock.patch.object(updates.subprocess, "Popen") as popen, mock.patch.object(updates, "record"), \
                mock.patch.object(updates, "helper_beats") as beats, mock.patch.object(updates.os, "_exit"):
            updates.restart_worker(self.root)
        beats.assert_not_called()
        self.assertEqual(popen.call_args.args[0][-2:], ["restart", str(os.getpid())])

    def test_the_copies_of_the_updater_constants_agree(self):
        self.assertEqual(updates.HEARTBEAT, boot.HEARTBEAT)
        self.assertEqual(updates.HELPER_GO, helper.GO)
        self.assertEqual(updates.HEARTBEAT_LIVE, rules.HEARTBEAT_LIVE)
        # The helper gives up on the mark before the old worker gives up on the helper, so it never holds the mark for
        # an old worker that already stayed.
        self.assertLess(helper.MARK_WAIT, updates.HEARTBEAT_WAIT)

    def test_ping_tells_the_commit_this_worker_loaded(self):
        sent = {}

        class Handler:
            def _json(self, body):
                sent.update(body)
        with mock.patch.dict(updates._loaded, {"sha": "abc1234"}):
            server.get_ping(Handler(), {})
        self.assertEqual(sent["loaded_sha"], "abc1234")
        self.assertIn("pid", sent)


if __name__ == "__main__":
    unittest.main()
