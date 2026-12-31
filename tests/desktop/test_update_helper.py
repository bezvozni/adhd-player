"""The restart helper run for real (#362, stage 0 of the update module plan in #330): `updates.py restart <pid>` as a
separate process, against a stand-in old worker that holds cache/worker.lock, in a scratch player folder whose
music.py only notes how it was started.

The helper is the one piece that runs while no worker does: when it fails, the player stays silent until the listener
restarts it (#294). Known defects that step 4 of the plan fixes are expected failures, named after that step."""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

from tests.paths import CACHE, ROOT

FAKE_MUSIC = '''import json, os, sys, time
from pathlib import Path
here = Path(__file__).resolve().parent
(here / "started.json").write_text(json.dumps({"argv": sys.argv[1:], "at": time.time(), "cwd": os.getcwd()}))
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
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.assertEqual(proc.stdout.readline().strip(), "locked")
        return proc, notes

    def helper(self, *args):
        done = subprocess.run([sys.executable, "-X", "utf8", "-B", str(self.root / "updates.py"), "restart", *args],
                              cwd=self.root, env=self.env, capture_output=True, text=True, timeout=90)
        self.assertEqual(done.returncode, 0, done.stderr)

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

    @unittest.expectedFailure   # step 4 of #330: the helper waits for the old worker's process, not only its lock
    def test_the_new_worker_starts_only_after_the_old_process_ended(self):
        proc, notes = self.old_worker(hold=0.3, stay=2.5)
        self.helper(str(proc.pid))
        started = self.started()
        proc.wait(timeout=10)
        self.assertGreaterEqual(started["at"], json.loads(notes.read_text())["gone"])

    @unittest.expectedFailure   # step 4 of #330: the helper logs to cache/update/helper.log, never through music
    def test_the_helper_keeps_its_own_log(self):
        self.helper()
        self.started()
        self.assertTrue((self.root / "cache" / "update" / "helper.log").is_file())


if __name__ == "__main__":
    unittest.main()
