"""The restart helper run for real (#362, stage 0 of the update module plan in #330): `updates.py restart <pid>` as a
separate process, against a stand-in old worker that holds cache/worker.lock, in a scratch player folder whose
music.py only notes how it was started.

The helper is the one piece that runs while no worker does: when it fails, the player stays silent until the listener
restarts it (#294). Step 4 of the plan (#374) made it wait for the old process, keep its own log, never import music,
and try a failed start once more (unit cases of the start itself: test_updates.py::WorkerStart)."""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

from tests.paths import CACHE, ROOT

# A stand-in music.py: notes each start in started.json (the last) and starts.json (all), and exits with the next code
# of exit-codes.json (0 when there is none left).
FAKE_MUSIC = '''import json, os, sys, time
from pathlib import Path
here = Path(__file__).resolve().parent
note = {"argv": sys.argv[1:], "at": time.time(), "cwd": os.getcwd(), "pid": os.getpid()}
starts = here / "starts.json"
starts.write_text(json.dumps((json.loads(starts.read_text()) if starts.exists() else []) + [note]))
(here / "started.json").write_text(json.dumps(note))
codes = here / "exit-codes.json"
left = json.loads(codes.read_text()) if codes.exists() else []
code = left.pop(0) if left else 0
codes.write_text(json.dumps(left))
sys.exit(code)
'''

# The helper with shorter waits, imported from the scratch folder as the real one runs: says what it returned and
# whether music was ever imported.
SHORT_HELPER = '''import json, sys
sys.path.insert(0, sys.argv[1])
import updates
updates.HELPER_WAIT, updates.START_WAIT = float(sys.argv[2]), float(sys.argv[3])
done = updates._restart_main(sys.argv[4] if len(sys.argv) > 4 else "")
print(json.dumps({"returned": done, "music": "music" in sys.modules}))
'''

# The stand-in old worker: takes the worker lock as the real one does (desktop.single_instance), says so, holds it
# for HOLD seconds, lets it go, stays alive STAY seconds more, and notes when it let go and when it ended.
OLD_WORKER = '''import json, sys, time
from pathlib import Path
import desktop
lock, hold, stay, notes = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), Path(sys.argv[4])
handle = desktop.single_instance(lock)
assert handle is not None, "the worker lock was already taken"
print("locked", flush=True)
time.sleep(hold)
released = time.time()
handle.close()
time.sleep(stay)
notes.write_text(json.dumps({"released": released, "gone": time.time()}))
'''


class RestartHelper(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=CACHE)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "player"
        (self.root / "cache").mkdir(parents=True)
        (self.root / "updates.py").write_bytes((ROOT / "updates.py").read_bytes())
        (self.root / "music.py").write_text(FAKE_MUSIC, encoding="utf-8")
        # The scratch folder holds only these two files; page_bus and desktop come from the checkout.
        self.env = dict(os.environ, PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
        self.lock = self.root / "cache" / "worker.lock"

    def old_worker(self, hold, stay):
        notes = self.root / "old-worker.json"
        proc = subprocess.Popen([sys.executable, "-B", "-c", OLD_WORKER, str(self.lock), str(hold), str(stay), str(notes)],
                                cwd=self.root, env=self.env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
        self.assertEqual(proc.stdout.readline().strip(), "locked")
        return proc, notes

    def helper(self, *args):
        done = subprocess.run([sys.executable, "-X", "utf8", "-B", str(self.root / "updates.py"), "restart", *args],
                              cwd=self.root, env=self.env, capture_output=True, text=True, timeout=90)
        self.assertEqual(done.returncode, 0, done.stderr)

    def short_helper(self, *args, wait=2, start=5):
        done = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", SHORT_HELPER, str(self.root), str(wait),
                               str(start), *args], cwd=self.root, env=self.env, capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def starts(self):
        marker = self.root / "starts.json"
        return json.loads(marker.read_text()) if marker.exists() else []

    def log(self):
        return (self.root / "cache" / "update" / "helper.log").read_text(encoding="utf-8")

    def started(self, within=15):
        marker = self.root / "started.json"
        end = time.time() + within
        while time.time() < end:
            if marker.exists():
                try:
                    return json.loads(marker.read_text())
                except ValueError:
                    pass   # being written
            time.sleep(0.1)
        self.fail("the helper never started music.py")

    def test_the_new_worker_starts_once_the_old_one_frees_the_lock(self):
        proc, notes = self.old_worker(hold=1.5, stay=0)
        self.helper(str(proc.pid))
        started = self.started()
        proc.wait(timeout=10)
        old = json.loads(notes.read_text())
        self.assertEqual(started["argv"], ["ensure-worker"])
        self.assertEqual(Path(started["cwd"]).resolve(), self.root.resolve())
        self.assertGreaterEqual(started["at"], old["released"], "music.py started while the old worker held the lock")

    def test_with_no_old_worker_it_starts_at_once(self):
        # Also the older command line without a pid: an exe or worker from before #108 may still call it so.
        began = time.time()
        self.helper()
        self.assertLess(self.started()["at"] - began, 15)

    def test_the_new_worker_starts_only_after_the_old_process_ended(self):
        proc, notes = self.old_worker(hold=0.3, stay=2.5)
        self.helper(str(proc.pid))
        started = self.started()
        proc.wait(timeout=10)
        self.assertGreaterEqual(started["at"], json.loads(notes.read_text())["gone"])

    def history(self):
        path = self.root / "cache" / "update" / "history.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def test_the_helper_keeps_its_own_log(self):
        self.helper()
        self.started()
        self.assertIn("restart: started the worker (try 1)", self.log())

    def test_the_helper_records_its_result_in_the_history(self):
        # #401: the update's history says whether the helper brought a worker back. The stand-in music.py exits
        # cleanly with no worker lock held, so this helper reports that it started none.
        self.assertEqual(self.short_helper("4242")["returned"], False)
        line = self.history()[-1]
        self.assertEqual((line["event"], line["ok"], line["old_pid"]), ("helper", False, "4242"))
        self.assertGreaterEqual(line["took"], 0)

    def test_the_helper_never_imports_music(self):
        # Loading the player in the helper could fail on the very update it applies, and leave no worker.
        self.assertEqual(self.short_helper(), {"returned": False, "music": False})
        self.assertEqual(len(self.starts()), 1)

    def test_a_start_that_fails_is_tried_once_more(self):
        (self.root / "exit-codes.json").write_text("[1]")
        self.short_helper()
        self.assertEqual(len(self.starts()), 2)
        self.assertIn("the worker exited with 1", self.log())

    def test_it_stops_after_the_second_failed_start(self):
        (self.root / "exit-codes.json").write_text("[1, 1, 1]")
        self.assertFalse(self.short_helper()["returned"])
        self.assertEqual(len(self.starts()), 2)

    def test_a_lock_still_held_after_the_wait_starts_nothing(self):
        proc, _ = self.old_worker(hold=20, stay=0)
        self.assertEqual(self.short_helper(str(proc.pid), wait=1)["returned"], False)
        self.assertEqual(self.starts(), [], "a second worker would fight the first for the port and the volume")
        self.assertIn("the worker lock is still held", self.log())


if __name__ == "__main__":
    unittest.main()
