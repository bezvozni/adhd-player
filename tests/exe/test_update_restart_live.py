"""A worker restart after an update, for real (#406, step 9 of the update module plan in #330): the unpacked exe's
worker, the bundled Python and its pythonw.exe, the real cache/worker.lock and the real `music.py ensure-worker`.

The restart helper (`updates.py restart <pid>`) runs while no worker does, so when it fails the player stays silent
until the listener starts it again (#294). tests/desktop/test_update_helper.py runs it on any system against a
stand-in music.py; this file runs it where it matters, on Windows, in the exe's folder. The worker's own
updates.restart_worker() starts the helper (its real command line and detached start); the test then ends the old
worker as that function's os._exit would, and waits for a new worker from the same folder. The update history
(cache/update/history.jsonl, #401) must say so.
"""
import json
import os
import subprocess
import time
import unittest
from pathlib import Path

from tests.exe import live

COMES_BACK_S = 300   # the helper's wait for the old worker (updates.HELPER_WAIT 180 s) is not needed here; the new
                     # worker's database preparation is, as for the exe's first start (--wait 150)


def history():
    try:
        text = (live.PLAYER / "cache" / "update" / "history.jsonl").read_text(encoding="utf-8")
    except OSError:
        return []
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def helper_log():
    try:
        return (live.PLAYER / "cache" / "update" / "helper.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def same_folder(a, b):
    return os.path.normcase(os.path.realpath(str(a))) == os.path.normcase(os.path.realpath(str(b)))


@live.ONLY_ON_CI
class WorkerRestart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        live.stop_player()
        with live.no_install():                          # the worker installs no ffmpeg under the later tests
            started = subprocess.run([str(live.EXE), "--no-window", "--wait", "150"], cwd=str(live.EXE_DIR),
                                     timeout=200)
        if started.returncode != 0:
            raise AssertionError("ADHDPlayer.exe --no-window: the worker did not answer (exit %d)" % started.returncode)

    @classmethod
    def tearDownClass(cls):
        live.stop_player()

    def test_the_worker_comes_back_after_an_update_restart(self):
        status, old = live.api("/api/ping")
        self.assertEqual(status, 200, "the exe's worker does not answer")
        self.assertTrue(same_folder(old["root"], live.PLAYER), old)
        lines_before, log_before = len(history()), len(helper_log())

        # The worker's own code starts the helper for this worker, as an update's restart does: its pid on the command
        # line, pythonw.exe beside python.exe, a detached process. Its exit is left out (the old worker is ended below,
        # as os._exit would end it), and so is the hand-over of the volume owner: none runs in this process, so
        # _retire_volume_owner() does nothing here (tests/volume/test_owner.py covers it). MUSIC_NO_INSTALL reaches
        # the helper and through it the new worker, which then installs no ffmpeg under the later tests either.
        with live.no_install():
            live.bundled(
                "from pathlib import Path\n"
                "import updates\n"
                "updates.os.getpid = lambda: %d\n"
                "updates.os._exit = lambda code: None\n"
                "updates.time.sleep = lambda seconds: None\n"
                "updates.restart_worker(Path(%r))\n"
                "print(json.dumps(True))\n" % (old["pid"], str(live.PLAYER)))
        began = time.monotonic()
        killed = subprocess.run(["taskkill", "/F", "/PID", str(old["pid"])], capture_output=True, text=True, timeout=30)
        self.assertEqual(killed.returncode, 0, "the old worker could not be ended: %s%s" % (killed.stdout, killed.stderr))

        answers = {}

        def new_worker():
            status, body = live.api("/api/ping", timeout=2)
            if status == 200 and body.get("pid") != old["pid"]:
                answers["ping"] = body
                return True
            return False
        came_back = live.wait_until(new_worker, COMES_BACK_S, every=1)
        took = time.monotonic() - began
        self.assertTrue(came_back, "no new worker answered within %d s after the restart. The helper's log:\n%s"
                        % (COMES_BACK_S, helper_log()[log_before:]))
        self.assertTrue(same_folder(answers["ping"]["root"], live.PLAYER), answers["ping"])
        new_pid = answers["ping"]["pid"]
        print("worker restart: a new worker answered %.1f s after the old one ended" % took)

        # The helper asks /api/ping on its own schedule, so its line can come a little after the test's own answer
        # (#419): wait for it, as for the history below, before reading the log.
        answered = live.wait_until(lambda: "restart: the new worker answers" in helper_log()[log_before:], 30,
                                   every=0.5)
        log = helper_log()[log_before:]
        self.assertTrue(answered, "the helper never saw the new worker answer. Its log:\n%s" % log)
        self.assertNotIn("packages not updated", log)

        # The history (#401): the old worker's exit, the helper's result and the new worker serving, in this run. Each
        # line is picked by its pid: the old worker writes its own serving line only once updates.serving() runs, which
        # can come after the test's first ping answered, so that line may follow the count taken before the restart
        # (#419).
        lines = []

        def find(event, **fields):
            return next((line for line in lines if line["event"] == event
                         and all(line.get(key) == value for key, value in fields.items())), None)

        def recorded():
            lines[:] = history()[lines_before:]
            return bool(find("exit", pid=old["pid"]) and find("helper", old_pid=str(old["pid"]))
                        and find("serving", pid=new_pid))
        self.assertTrue(live.wait_until(recorded, 30, every=0.5),
                        "the history lacks the old worker's exit, the helper's line or the new worker's serving: %s"
                        % lines)
        self.assertEqual(find("helper", old_pid=str(old["pid"]))["ok"], True, lines)
        serving = find("serving", pid=new_pid)

        status, update = live.api("/api/update")
        self.assertEqual(status, 200)
        self.assertEqual(update["loaded_sha"], serving["sha"])
        self.assertIn(serving, update["history"])


if __name__ == "__main__":
    unittest.main()
