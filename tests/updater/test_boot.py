"""What the player does with updates as a worker starts: updater/boot.py and music.py's first lines (#330 step 13,
#435).

Offline, in temporary folders: GitHub is a function given to boot(), and music.py's first lines run in a child Python
against a copy of the folder.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.paths import ROOT
from tests.updater.test_stage import BASE, OTHER, SHA, zipball
from tests.updater.test_swap import OLD, PAST, Died, Swap, tree
from updater import boot, rules, source, stage, swap


class Clock:
    def __init__(self, start=PAST):
        self.now = start

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Started(Swap):
    def cut_off(self, files=None, sha=SHA):
        """A swap that died while writing: its journal says "begun"."""
        folder = self.staged(files or self.new_files(music_dot_py="m()\n", ui__new_dot_js="n()\n"), sha=sha)
        beats = iter([None, Died()])

        def beat():
            step = next(beats)
            if step:
                raise step
        with self.assertRaises(Died):
            swap.swap(folder, self.root, beat=beat)
        return folder

    def heartbeat(self, at):
        path = self.root / boot.HEARTBEAT
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        os.utime(path, (at, at))


class Recover(Started):
    def test_nothing_to_do_without_a_journal(self):
        self.installed()
        self.assertEqual(boot.recover_at_start(self.root), "none")

    def test_a_swap_cut_off_while_writing_is_undone(self):
        self.installed()
        before = tree(self.root)
        self.cut_off()
        self.assertEqual(boot.recover_at_start(self.root), "undo")
        self.assertEqual(tree(self.root), before)
        self.assertIn("undo", (self.root / boot.LOG).read_text(encoding="utf-8"))

    def test_a_swap_cut_off_after_its_last_file_is_finished(self):
        self.installed()
        with mock.patch.object(swap, "finish", side_effect=Died()), self.assertRaises(Died):
            swap.swap(self.staged(self.new_files(music_dot_py="m()\n")), self.root)
        self.assertEqual(boot.recover_at_start(self.root), "finish")
        self.assertEqual((self.root / ".source-sha").read_text(encoding="utf-8"), SHA)

    def test_a_live_helper_is_waited_for_and_then_left_to_finish_its_work(self):
        self.installed()
        self.cut_off()
        clock = Clock()
        self.heartbeat(clock.now)   # touched just now: the helper is at work
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            clock.sleep(seconds)
            if len(sleeps) == 5:      # the helper dies without a word: its heartbeat goes stale
                self.heartbeat(clock.now - 60)
        self.assertEqual(boot.recover_at_start(self.root, sleep=sleep, clock=clock, monotonic=clock), "undo")
        self.assertEqual(len(sleeps), 5)

    def test_a_helper_still_at_work_after_the_longest_write_is_not_touched(self):
        self.installed()
        self.cut_off()
        clock = Clock()

        def sleep(seconds):
            clock.sleep(seconds)
            self.heartbeat(clock.now)   # it keeps beating
        self.heartbeat(clock.now)
        self.assertEqual(boot.recover_at_start(self.root, sleep=sleep, clock=clock, monotonic=clock), "busy")
        self.assertEqual(clock.now - PAST, boot.WAIT_FOR_HELPER)
        self.assertEqual(swap.journal(self.root)["phase"], "begun")

    def test_a_clock_set_back_does_not_stretch_the_wait(self):
        self.installed()
        self.cut_off()
        wall, steady = Clock(), Clock(0)

        def sleep(seconds):
            steady.sleep(seconds)
            wall.now = wall.now - 3600 if steady.now == 1 else wall.now + seconds   # a time sync an hour back
            self.heartbeat(wall.now)
        self.heartbeat(wall.now)
        self.assertEqual(boot.recover_at_start(self.root, sleep=sleep, clock=wall, monotonic=steady), "busy")
        self.assertEqual(steady.now, boot.WAIT_FOR_HELPER)

    def test_a_heartbeat_in_the_future_is_no_heartbeat(self):
        self.installed()
        self.cut_off()
        self.heartbeat(PAST + 3600)   # stamped before the clock was set back an hour
        clock = Clock()
        self.assertEqual(boot.recover_at_start(self.root, sleep=clock.sleep, clock=clock, monotonic=clock), "undo")
        self.assertEqual(clock.now, PAST)   # no wait
        self.heartbeat(PAST + 1)      # a clock a second ahead still counts
        self.assertEqual(boot.heartbeat_age(self.root, PAST), 0)

    def test_one_start_at_a_time_recovers(self):
        self.installed()
        self.cut_off()
        clock = Clock()
        lock = self.stale_mark("another")
        os.utime(lock, (clock.now - 5, clock.now - 5))   # another start took it a moment ago

        def sleep(seconds):   # and keeps working
            clock.sleep(seconds)
            os.utime(lock, (clock.now, clock.now))
            os.utime(lock / "owner", (clock.now, clock.now))
        self.assertEqual(boot.recover_at_start(self.root, sleep=sleep, clock=clock, monotonic=clock), "busy")
        self.assertEqual(swap.journal(self.root)["phase"], "begun")
        for path in (lock, lock / "owner"):   # left by a start that died
            os.utime(path, (PAST - boot.LOCK_STALE, PAST - boot.LOCK_STALE))
        clock = Clock()
        self.assertEqual(boot.recover_at_start(self.root, sleep=clock.sleep, clock=clock, monotonic=clock), "undo")
        self.assertEqual(clock.now, PAST)
        self.assertFalse(lock.exists())
        self.assertFalse((self.root / boot.HEARTBEAT).exists())

    def test_the_journal_and_the_heartbeat_are_read_again_under_the_mark(self):
        self.installed()
        self.cut_off()
        real_take, clock, undone = boot.Mark.take, Clock(), []

        def take(mark, now):   # between this start's look and its mark, a writer beat once, and then died
            if not undone and not (self.root / boot.HEARTBEAT).exists() and clock.now == PAST:
                self.heartbeat(clock.now)
            return real_take(mark, now)
        with mock.patch.object(boot.Mark, "take", take), \
                mock.patch.object(swap, "undo", side_effect=undone.append):
            self.assertEqual(boot.recover_at_start(self.root, sleep=clock.sleep, clock=clock, monotonic=clock),
                             "undo")
        self.assertEqual(len(undone), 1)
        self.assertGreaterEqual(clock.now - PAST, rules.HEARTBEAT_LIVE)   # its heartbeat was waited out, not removed

    def test_a_mark_from_the_future_goes_stale_too(self):
        self.installed()
        self.cut_off()
        lock = self.stale_mark()
        for path in (lock / "owner", lock):
            os.utime(path, (PAST + 3600, PAST + 3600))   # made before the clock was set back an hour
        clock = Clock()
        self.assertEqual(boot.recover_at_start(self.root, sleep=clock.sleep, clock=clock, monotonic=clock), "undo")
        self.assertEqual(clock.now, PAST)

    def stale_mark(self, owner="dead"):
        lock = self.root / boot.LOCK
        lock.mkdir(parents=True)
        (lock / "owner").write_text(owner, encoding="utf-8")
        for path in (lock / "owner", lock):
            os.utime(path, (PAST, PAST))
        return lock

    def test_of_two_starts_that_saw_a_stale_mark_only_one_takes_it(self):
        lock = self.stale_mark()
        first, second, third = boot.Mark(self.root), boot.Mark(self.root), boot.Mark(self.root)
        real = boot.Mark._touched

        def touched(path):   # the second looked, then the first took the mark over before the second acted
            seen = real(path)
            if path == lock and not first.held and not touched.busy:
                touched.busy = True
                self.assertTrue(first.take(time.time()))
            return seen
        touched.busy = False
        with mock.patch.object(boot.Mark, "_touched", staticmethod(touched)):
            self.assertFalse(second.take(time.time()))
        self.assertEqual((lock / "owner").read_text(encoding="utf-8"), first.name)
        self.assertFalse(third.take(time.time()))
        self.assertEqual([p.name for p in lock.parent.iterdir() if p.name.startswith("recover.lock.")],
                         ["recover.lock.dead-dead"])   # the tombstone stays until it is stale itself
        second.held = True    # even believing it holds the mark, a start removes only its own
        second.release()
        self.assertTrue(lock.exists())
        first.release()
        self.assertFalse(lock.exists())

    def test_a_third_start_clearing_old_tombstones_cannot_free_the_burial(self):
        lock = self.stale_mark("X")
        first, second, third = boot.Mark(self.root), boot.Mark(self.root), boot.Mark(self.root)
        real_touched, real_mkdir = boot.Mark._touched, os.mkdir

        def mkdir(path, *args):   # the first made the tombstone; a third start clears old leftovers right then
            real_mkdir(path, *args)
            if str(path).endswith(".dead-X"):
                third._clear(time.time())

        def touched(path):        # the second saw the mark stale, then the first buried it and took over
            seen = real_touched(path)
            if path == lock and not touched.done:
                touched.done = True
                with mock.patch.object(boot.os, "mkdir", mkdir):
                    self.assertTrue(first.take(time.time()))
            return seen
        touched.done = False
        with mock.patch.object(boot.Mark, "_touched", staticmethod(touched)):
            self.assertFalse(second.take(time.time()))
        self.assertEqual((lock / "owner").read_text(encoding="utf-8"), first.name)
        self.assertEqual(boot.Mark._owner(lock.with_name("recover.lock.dead-X") / "mark"), "X")
        first.release()

    def test_no_start_ever_sees_a_mark_without_its_owner(self):
        lock, seen = self.root / boot.LOCK, []
        real = os.rename

        def rename(source, target):
            real(source, target)
            if Path(target) == lock:
                seen.append(boot.Mark._owner(lock))
        mark = boot.Mark(self.root)
        with mock.patch.object(boot.os, "rename", rename):
            self.assertTrue(mark.take(time.time()))
        self.assertEqual(seen, [mark.name])
        mark.release()

    def test_old_tombstones_and_half_made_marks_are_cleared(self):
        for name in ("recover.lock.dead-x", "recover.lock.new-y"):
            old = self.root / swap.UPDATE / name
            old.mkdir(parents=True)
            os.utime(old, (PAST, PAST))
        mark = boot.Mark(self.root)
        self.assertTrue(mark.take(PAST + boot.LOCK_STALE))
        mark.release()
        self.assertEqual(list((self.root / swap.UPDATE).iterdir()), [])

    def test_a_long_recovery_keeps_its_mark_fresh(self):
        self.installed()
        self.cut_off()
        lock, beats, real = self.root / boot.LOCK, [], boot._beat

        def beat(root):
            real(root)
            beats.append(lock.exists())

        def slow_undo(root):
            deadline = time.monotonic() + 5
            while len(beats) < 3 and time.monotonic() < deadline:   # the first beat, then two from the thread
                time.sleep(0.01)
        with mock.patch.object(boot, "BEAT_EVERY", 0.02), mock.patch.object(boot, "_beat", beat), \
                mock.patch.object(swap, "undo", side_effect=slow_undo):
            self.assertEqual(boot.recover_at_start(self.root), "undo")
        self.assertGreaterEqual(len(beats), 3)
        self.assertTrue(all(beats))   # each beat while the mark was held
        self.assertFalse(lock.exists())
        self.assertFalse((self.root / boot.HEARTBEAT).exists())   # released after the thread stopped

    def test_a_failure_is_logged_and_never_raised(self):
        self.installed()
        self.cut_off()
        with mock.patch.object(swap, "recover", side_effect=RuntimeError("broken")):
            self.assertEqual(boot.recover_at_start(self.root), "error")
        self.assertIn("RuntimeError: broken", (self.root / boot.LOG).read_text(encoding="utf-8"))

    def test_another_folders_journal_is_left_alone(self):
        self.installed()
        journal = self.root / swap.JOURNAL
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text(json.dumps({"root": "elsewhere", "phase": "begun", "backup": "x"}), encoding="utf-8")
        self.assertEqual(boot.recover_at_start(self.root), "none")


class Boot(Started):
    def setUp(self):
        super().setUp()
        self.calls = []

    def on(self, auto_core=True):
        self.put({"state/update-settings.json": json.dumps({"auto_core": auto_core})})

    def github(self, sha=SHA, files=None, offline=False):
        def latest(token, timeout):
            self.calls.append(("latest", timeout))
            if offline:
                raise OSError("no network")
            return sha, "the newest commit"

        def download(wanted, token, timeout):
            self.calls.append(("zipball", wanted, timeout))
            return zipball(files or self.new_files(music_dot_py="new()\n"), sha=wanted)
        return {"latest": latest, "zipball": download}

    def test_the_newest_main_is_swapped_in_before_the_worker_starts(self):
        self.installed()
        self.on()
        result = boot.boot(self.root, **self.github())
        self.assertEqual((result["result"], result["sha"]), ("swapped", SHA))
        self.assertEqual((self.root / "music.py").read_text(encoding="utf-8"), "new()\n")
        self.assertEqual((self.root / ".source-sha").read_text(encoding="utf-8"), SHA)
        self.assertEqual(self.calls[0], ("latest", boot.CHECK_TIMEOUT))
        self.assertEqual(self.calls[1], ("zipball", SHA, boot.DOWNLOAD_TIMEOUT))

    def test_another_start_waits_while_this_one_swaps(self):
        self.installed()
        self.on()
        real, seen = boot._beat, []   # swap.swap beats through _beat after each file

        def beat(root):
            real(root)
            if not seen and swap.journal(root) and swap.journal(root)["phase"] == "begun":
                for _ in range(2):   # held off by the fresh heartbeat, and then by the mark alone
                    steady = Clock(0)   # it waits out its whole budget at once, on the real wall clock
                    seen.append(boot.recover_at_start(root, sleep=steady.sleep, monotonic=steady))
                    (Path(root) / boot.HEARTBEAT).unlink(missing_ok=True)
        with mock.patch.object(boot, "_beat", side_effect=beat), mock.patch.object(boot, "BEAT_EVERY", 3600):
            self.assertEqual(boot.boot(self.root, **self.github())["result"], "swapped")
        self.assertEqual(seen, ["busy", "busy"])   # one file to write: one beat while the journal says "begun"
        self.assertEqual(swap.journal(self.root)["phase"], "done")
        self.assertFalse((self.root / boot.LOCK).exists())
        self.assertFalse((self.root / boot.HEARTBEAT).exists())
        with mock.patch.object(boot.Mark, "take", return_value=False):
            self.assertEqual(boot.boot(self.root, **self.github(sha=OTHER))["result"], "busy")

    def test_what_the_folder_holds_is_read_again_under_the_mark(self):
        self.installed()
        self.on()
        real = boot.Mark.take

        def take(mark, now):   # another start swapped the same commit in while this one downloaded
            (self.root / ".source-sha").write_text(SHA, encoding="utf-8")
            return real(mark, now)
        with mock.patch.object(boot.Mark, "take", take), mock.patch.object(swap, "swap") as swapped:
            self.assertEqual(boot.boot(self.root, **self.github())["result"], "current")
        swapped.assert_not_called()

    def test_a_stage_made_while_music_played_is_used_as_it_is(self):
        self.installed()
        self.on()
        self.staged(self.new_files(music_dot_py="staged()\n"))
        self.assertEqual(boot.boot(self.root, **self.github())["result"], "swapped")
        self.assertEqual([call[0] for call in self.calls], ["latest"])
        self.assertEqual((self.root / "music.py").read_text(encoding="utf-8"), "staged()\n")

    def test_offline_it_starts_on_what_it_has(self):
        self.installed()
        self.on()
        before = tree(self.root)
        self.assertEqual(boot.boot(self.root, **self.github(offline=True))["result"], "offline")
        self.assertEqual(tree(self.root), before)

    def test_nothing_newer(self):
        self.installed(sha=SHA)
        self.on()
        self.assertEqual(boot.boot(self.root, **self.github())["result"], "current")
        self.assertEqual([call[0] for call in self.calls], ["latest"])

    def test_the_commit_an_exe_unpacked_counts_when_no_update_wrote_one(self):
        self.installed()
        os.remove(self.root / ".source-sha")
        (self.root / ".payload-id").write_text(SHA[:12] + "-dirty-20261231", encoding="utf-8")
        self.on()
        self.assertEqual(boot.boot(self.root, **self.github())["result"], "current")

    def test_a_folder_that_names_no_commit_takes_the_newest(self):
        for name, text in ((None, None), (".source-sha", ""), (".source-sha", "a"), (".source-sha", "not a commit")):
            with self.subTest(text=text):
                self.installed()
                os.remove(self.root / ".source-sha")
                if name:
                    (self.root / name).write_text(text, encoding="utf-8")
                self.on()
                self.assertEqual(boot.boot(self.root, **self.github())["result"], "swapped")

    def test_never_over_a_writer_at_work(self):
        self.installed()
        self.on()
        before = tree(self.root)
        with mock.patch.object(boot, "recover_at_start", return_value="busy"):
            self.assertEqual(boot.boot(self.root, **self.github())["result"], "error")
        self.assertEqual(self.calls, [])
        self.assertEqual({k: v for k, v in tree(self.root).items() if not k.startswith("cache/")},
                         {k: v for k, v in before.items() if not k.startswith("cache/")})

    def test_aggressive_updates_also_swap_at_the_start(self):
        self.installed()
        self.put({"state/update-settings.json": json.dumps({"auto_core": False, "aggressive": True})})
        self.assertEqual(boot.boot(self.root, **self.github())["result"], "swapped")

    def test_a_player_with_no_saved_settings_updates_at_its_start(self):
        """#486: with no settings file the worker's start applies a waiting update: nobody has to turn it on."""
        self.installed()
        self.assertFalse((self.root / "state" / "update-settings.json").exists())
        self.assertEqual(boot.boot(self.root, **self.github())["result"], "swapped")

    def test_only_with_auto_core_on_and_never_in_a_checkout(self):
        self.installed()
        before = tree(self.root)
        self.assertTrue(boot.auto_core(self.root))   # on by default (#486): without the box updates install themselves
        self.on(False)
        self.assertEqual(boot.boot(self.root, **self.github())["result"], "off")
        self.on()
        (self.root / ".git").mkdir()
        self.assertEqual(boot.boot(self.root, **self.github())["result"], "git")
        self.assertEqual(self.calls, [])
        self.assertEqual({k: v for k, v in tree(self.root).items() if not k.startswith("state/")},
                         {k: v for k, v in before.items() if not k.startswith("state/")})

    def test_a_package_change_is_left_to_the_restart_helper(self):
        self.installed()
        self.on()
        files = dict(BASE, **{"desktop/windows/runtime-lock.json": '{"packages": []}'})
        result = boot.boot(self.root, **self.github(files=files))
        self.assertEqual(result["result"], "packages")
        self.assertIsNone(swap.journal(self.root))
        self.assertIsNotNone(stage.staged(self.root, SHA))    # ready for the helper

    def test_a_half_done_swap_is_recovered_first(self):
        self.installed()
        self.on()
        self.cut_off(sha=OTHER)
        result = boot.boot(self.root, **self.github())
        self.assertEqual(result["result"], "swapped")
        self.assertEqual(swap.journal(self.root)["sha"], SHA)

    def test_a_bad_archive_changes_nothing(self):
        self.installed()
        self.on()
        before = tree(self.root)
        github = self.github()
        github["zipball"] = lambda sha, token, timeout: b"not a zip"
        result = boot.boot(self.root, **github)
        self.assertEqual(result["result"], "error")
        self.assertEqual(tree(self.root), before)
        self.assertIn("boot failed", (self.root / boot.LOG).read_text(encoding="utf-8"))


class FirstLines(Started):
    """music.py's own first lines, run in a child Python against a copy of the folder: everything up to the first
    import of the player beyond player_paths, then a marker."""

    def child(self, command, updater=True):
        source = (ROOT / "music.py").read_text(encoding="utf-8")
        head = source[:source.index("import desktop")]
        (self.root / "music.py").write_text(head + "print('loaded', 'updater' in sys.modules)\n", encoding="utf-8")
        shutil.copy(ROOT / "player_paths.py", self.root / "player_paths.py")
        if updater:
            shutil.copytree(ROOT / "updater", self.root / "updater", ignore=shutil.ignore_patterns("__pycache__"),
                            dirs_exist_ok=True)
        return subprocess.run([sys.executable, "-B", str(self.root / "music.py"), command], cwd=self.root.parent,
                              capture_output=True, text=True, timeout=60)

    def test_a_worker_start_recovers_a_half_done_swap_before_the_player_loads(self):
        for command in ("ensure-worker", "worker"):
            with self.subTest(command=command):
                self.installed()
                self.cut_off()
                self.assertEqual(swap.journal(self.root)["phase"], "begun")
                done = self.child(command)
                self.assertEqual((done.returncode, done.stdout.strip()), (0, "loaded True"), done.stderr)
                self.assertEqual(swap.journal(self.root)["phase"], "done")
                self.assertTrue(swap.journal(self.root)["undone"])

    def test_other_commands_and_a_folder_without_a_journal_load_nothing_of_the_updater(self):
        self.installed()
        self.cut_off()
        done = self.child("whoami")
        self.assertEqual(done.stdout.strip(), "loaded False", done.stderr)
        self.assertEqual(swap.journal(self.root)["phase"], "begun")
        os.remove(self.root / swap.JOURNAL)
        done = self.child("ensure-worker")
        self.assertEqual(done.stdout.strip(), "loaded False", done.stderr)
        source = (ROOT / "music.py").read_text(encoding="utf-8")
        hook = source.index("from updater import boot")
        self.assertLess(source.index("import player_paths"), hook)
        self.assertLess(hook, source.index("import desktop"))


    def test_an_updater_that_cannot_load_never_stops_the_start(self):
        self.installed()
        self.cut_off()
        shutil.copytree(ROOT / "updater", self.root / "updater", ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "updater" / "swap.py").write_text("raise ImportError('cut off mid swap')\n", encoding="utf-8")
        done = self.child("ensure-worker", updater=False)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "loaded True"), done.stderr)
        self.assertIn("recover could not load: ImportError: cut off mid swap",
                      (self.root / boot.LOG).read_text(encoding="utf-8"))


class Timeouts(unittest.TestCase):
    def test_the_check_and_the_download_pass_their_limits_to_the_request(self):
        seen = []

        class Answer:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self.body

        def opener(request, timeout):
            seen.append(timeout)
            return Answer(json.dumps({"sha": SHA, "commit": {"message": "m"}}).encode() if "commits" in
                          request.full_url else b"zip")
        source.latest("", opener=opener, timeout=boot.CHECK_TIMEOUT)
        source.zipball(SHA, "", opener=opener, timeout=boot.DOWNLOAD_TIMEOUT)
        source.latest("", opener=opener)
        self.assertEqual(seen, [boot.CHECK_TIMEOUT, boot.DOWNLOAD_TIMEOUT, source.TIMEOUT])


class ByPath(Started):
    def test_recover_runs_by_path_and_prints_its_result(self):
        root = Path(tempfile.mkdtemp(prefix="bypath-")) / "player"
        self.addCleanup(shutil.rmtree, root.parent, ignore_errors=True)
        shutil.copytree(ROOT / "updater", root / "updater", ignore=shutil.ignore_patterns("__pycache__"))
        done = subprocess.run([sys.executable, "-B", str(root / "updater" / "boot.py"), "recover"],
                              cwd=root.parent, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, json.loads(done.stdout)), (0, {"result": "none"}), done.stderr)
        done = subprocess.run([sys.executable, "-B", str(root / "updater" / "boot.py")], capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 2)


if __name__ == "__main__":
    unittest.main()
