"""cache/worker.log moves to worker.log.1 past its cap, and a refused move never stops the log (issue #252).

Synthetic logs in a scratch folder under cache/; the live player's log is never touched."""
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import worklog
from tests.paths import CACHE

CAP = 1000   # bytes: a small cap, so a few lines pass it


class WorkerLogRotationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="worklog-", dir=CACHE)
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / "cache").mkdir()
        self.log = Path(tmp.name) / "cache" / "worker.log"
        self.older = self.log.with_name("worker.log.1")
        for patcher in (patch.object(worklog, "HERE", tmp.name), patch.object(worklog, "MAX_BYTES", CAP),
                        patch.object(worklog.sys, "stderr", io.StringIO())):   # hidden: no console, the file
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def text(path):
        """A log file's text; '' when it is not there (just after a move, until the next line)."""
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def write(self, count, start=0):
        for i in range(start, start + count):
            worklog.log(f"upkeep: проход {i:03d}", "x" * 60)

    def test_the_log_moves_to_worker_log_1_past_its_cap(self):
        self.write(45)   # a line is 106 bytes: the move comes at every tenth line, and line 45 is in the new log
        self.assertTrue(self.older.exists(), "Past the cap the log moves to worker.log.1")
        self.assertLessEqual(self.log.stat().st_size, CAP, "The log starts again small")
        self.assertLessEqual(self.older.stat().st_size, CAP + 200, "worker.log.1 holds one cap's worth, not the rest")
        lines = (self.text(self.older) + self.text(self.log)).splitlines()
        self.assertTrue(lines[-1].endswith(f"проход 044 {'x' * 60}"), "The newest line is at the end of worker.log")
        numbers = [int(line.split("проход ")[1][:3]) for line in lines]
        self.assertEqual(numbers, list(range(30, 45)), "The two files hold the newest lines, in order")

    def test_only_one_older_file_is_kept(self):
        self.write(205)
        self.assertEqual(sorted(p.name for p in self.log.parent.iterdir()), ["worker.log", "worker.log.1"])
        self.assertLessEqual(self.older.stat().st_size, CAP + 200, "An older worker.log.1 is replaced, not grown")

    def test_a_refused_move_keeps_logging(self):
        """Windows refuses the move while another process holds the file: the line is written, the next one retries."""
        with patch.object(worklog.os, "replace", side_effect=PermissionError(32, "in use")) as replace:
            self.write(18)
        self.assertGreater(replace.call_count, 1, "Each line past the cap tries the move again")
        self.assertFalse(self.older.exists())
        self.assertEqual(len(self.text(self.log).splitlines()), 18, "Every line is in the log")
        self.write(2, start=18)
        self.assertEqual(len(self.text(self.older).splitlines()), 19, "Once the file is free, the next line moves it")
        self.assertTrue(self.text(self.log).rstrip().endswith(f"проход 019 {'x' * 60}"), "and the log goes on")

    def test_a_move_that_keeps_failing_starts_the_log_over_past_twice_the_cap(self):
        with patch.object(worklog.os, "replace", side_effect=PermissionError(32, "in use")):
            self.write(100)
        self.assertLessEqual(self.log.stat().st_size, 2 * CAP + 200, "The disk stays bounded")
        self.assertTrue(self.text(self.log).rstrip().endswith(f"проход 099 {'x' * 60}"), "and the log goes on")

    def test_the_line_that_starts_the_log_over_is_kept(self):
        """The line that takes a stuck log past twice the cap is the first line of the log that starts over."""
        with patch.object(worklog.os, "replace", side_effect=PermissionError(32, "in use")):
            for i in range(100):
                worklog.log(f"upkeep: проход {i:03d}", "x" * 60)
                lines = self.text(self.log).splitlines()
                self.assertTrue(lines and lines[-1].endswith(f"проход {i:03d} {'x' * 60}"),
                                f"Line {i:03d} is in the log right after it is written")

    def test_a_line_under_the_cap_costs_no_extra_look_at_the_disk(self):
        with patch.object(worklog.os.path, "getsize", wraps=os.path.getsize) as getsize, \
                patch.object(worklog.os, "replace", wraps=os.replace) as replace:
            self.write(5)
        self.assertEqual((getsize.call_count, replace.call_count), (0, 0))
        self.assertFalse(self.older.exists())


if __name__ == "__main__":
    unittest.main()
