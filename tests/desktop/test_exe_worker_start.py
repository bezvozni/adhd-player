"""The exe window keeps waiting for a worker that is still starting (issue #294).

The window started the worker once and waited at most 120 s for it. Two things ended that wait with "The local player
did not start" for good, although the worker answered seconds later: a start longer than the wait, and the child
"music.py ensure-worker" leaving at once with exit code 0 because another worker (one that autostart began, or one
that answers a ping slowly) already held the worker's lock. Nothing tried again until the listener quit the exe.

The wait is in desktop/windows/exe/WorkerStart.cs, which depends on nothing else in the shell. It is compiled here with
a small harness and run on a made-up clock: with the .NET Framework csc.exe on Windows (the compiler the exe build
uses), or with Mono where that is installed. The source checks run on every OS.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.paths import ROOT

EXE = ROOT / "desktop" / "windows" / "exe"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
MCS, MONO = shutil.which("mcs"), shutil.which("mono")

# A made-up clock: only sleep moves it, nothing waits for real. Times are seconds from the start; "-" is never.
#   check.exe wait <answers from> <child exits at> <exit code> <wait>   WorkerStart.Wait, after the shell started the child
#   check.exe window <answers from> <stop at>                            WorkerStart.KeepWaiting, the window's wait after that
# Prints "log <line>" for every log line, then "ready <True|False> at <seconds> after <n> pings, longest sleep <ms>".
HARNESS = r"""
using System;
using System.Globalization;
namespace AdhdPlayer
{
    static class Harness
    {
        static double Seconds(string text)
        {
            return text == "-" ? double.MaxValue : double.Parse(text, CultureInfo.InvariantCulture);
        }

        static int Main(string[] args)
        {
            DateTime start = new DateTime(2026, 12, 30, 12, 0, 0, DateTimeKind.Utc);
            DateTime clock = start;
            double answers = Seconds(args[1]);
            int pings = 0, longest = 0;
            Func<double> elapsed = delegate { return (clock - start).TotalSeconds; };
            Func<bool> ping = delegate { pings++; return elapsed() >= answers; };
            Action<int> sleep = delegate(int ms)
            {
                if (ms <= 0) throw new ArgumentException("a sleep of " + ms + " ms would spin");
                longest = Math.Max(longest, ms);
                clock = clock.AddMilliseconds(ms);
                if (elapsed() > 24 * 3600) throw new InvalidOperationException("still waiting after a day");
            };
            bool ready;
            if (args[0] == "wait")
            {
                double exits = Seconds(args[2]);
                int code = int.Parse(args[3], CultureInfo.InvariantCulture);
                Func<int> exitCode = delegate
                {
                    if (elapsed() < exits) throw new InvalidOperationException("asked for the exit code of a child that runs");
                    return code;
                };
                ready = WorkerStart.Wait(ping, delegate { return elapsed() >= exits; }, exitCode,
                                         TimeSpan.FromSeconds(Seconds(args[4])), delegate { return clock; }, sleep,
                                         delegate(string line) { Console.WriteLine("log " + line); });
            }
            else
            {
                double stop = Seconds(args[2]);
                ready = WorkerStart.KeepWaiting(ping, delegate { return elapsed() >= stop; }, sleep);
            }
            Console.WriteLine("ready " + ready + " at " + elapsed().ToString("0.0", CultureInfo.InvariantCulture) +
                              " after " + pings + " pings, longest sleep " + longest);
            return 0;
        }
    }
}
"""


def method(text, signature):
    """The text of one method of a class, from its signature to its closing brace."""
    start = text.index(signature)
    return text[start:text.index("\n        }", start)]


class ShellSource(unittest.TestCase):
    def setUp(self):
        self.shell = (EXE / "Shell.cs").read_text(encoding="utf-8")

    def test_the_shell_leaves_the_wait_for_its_worker_to_worker_start_cs(self):
        ensure = method(self.shell, "public static bool EnsureWorker(")
        after_start = ensure[ensure.index("Process.Start(start)"):]
        self.assertIn("WorkerStart.Wait(", after_start)
        # No loop of its own that takes an exit of the child for a failure: ensure-worker exits with code 0 when
        # another worker holds the lock, and that worker answers moments later.
        self.assertNotIn("while (", after_start)
        self.assertNotIn("worker exited with code", self.shell)

    def test_with_python_the_window_keeps_waiting_instead_of_a_dead_end(self):
        page = method(self.shell, "async void OpenPage(")
        wait = page.index("WorkerStart.KeepWaiting(Program.Ping")
        guard = page.rindex("if (!ready && PythonRuntime.Present)", 0, wait)
        self.assertIn("Waiting for the player", page[guard:wait])
        self.assertLess(wait, page.index("core.Navigate(Program.PlayerUrl)"))
        # The page that says the player did not start is left only for a PC where Python could not be had.
        self.assertEqual(page.count("did not start"), 1)
        self.assertRegex(page, r'else if \(!PythonRuntime\.Present\)\s*core\.NavigateToString\(Message\("The local player did not start')

    def test_worker_start_depends_on_nothing_else_in_the_shell(self):
        source = (EXE / "WorkerStart.cs").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^using ([\w.]+);", source, re.M), ["System"])
        for other in ("Program.", "Process", "Thread.", "WebRequest", "PythonRuntime"):
            self.assertNotIn(other, source)

    def test_the_build_compiles_worker_start_cs(self):
        self.assertIn('HERE / "WorkerStart.cs"', (EXE / "build.py").read_text(encoding="utf-8"))

    def test_the_windows_build_runs_the_compiled_checks(self):
        # The Tests workflow runs on Linux without a C# compiler, where the class below is skipped.
        workflow = (ROOT / ".github" / "workflows" / "windows-exe.yml").read_text(encoding="utf-8")
        self.assertIn("python -B -m unittest tests.desktop.test_exe_worker_start", workflow)


@unittest.skipUnless(CSC.exists() or (MCS and MONO), "needs a C# compiler: csc.exe of Windows, or Mono")
class Waiting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        folder = Path(cls.tmp.name)
        harness = folder / "Harness.cs"
        harness.write_text(HARNESS, encoding="utf-8")
        cls.exe = folder / "check.exe"
        sources = [str(EXE / "WorkerStart.cs"), str(harness)]
        if CSC.exists():
            command = [str(CSC), "/nologo", "/target:exe", f"/out:{cls.exe}"] + sources
            cls.runner = []
        else:   # C# 5, as csc.exe of the .NET Framework understands it
            command = [MCS, "-nologo", "-langversion:5", "-target:exe", f"-out:{cls.exe}"] + sources
            cls.runner = [MONO]
        built = subprocess.run(command, capture_output=True, text=True)
        if built.returncode != 0:
            raise AssertionError("WorkerStart.cs does not compile:\n" + built.stdout + built.stderr)

    def run_case(self, *args):
        """(ready, seconds on the made-up clock when it returned, pings, longest sleep in ms, log lines)"""
        done = subprocess.run(self.runner + [str(self.exe), *map(str, args)], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = done.stdout.splitlines()
        result = re.fullmatch(r"ready (True|False) at ([\d.]+) after (\d+) pings, longest sleep (\d+)", lines[-1])
        self.assertIsNotNone(result, done.stdout)
        log = [line[len("log "):] for line in lines if line.startswith("log ")]
        return result.group(1) == "True", float(result.group(2)), int(result.group(3)), int(result.group(4)), log

    def test_a_child_that_finds_another_worker_is_not_a_failure(self):
        # Autostart began a worker that is still before its server; the window's child leaves at 1 s with code 0.
        ready, at, _, _, log = self.run_case("wait", 5, 1, 0, 120)
        self.assertTrue(ready, log)
        self.assertGreaterEqual(at, 5)
        self.assertLess(at, 6)
        self.assertTrue(any("another worker holds the lock" in line for line in log), log)
        self.assertFalse(any("did not answer" in line for line in log), log)

    def test_a_worker_that_starts_as_usual(self):
        ready, at, _, longest, log = self.run_case("wait", 3, "-", 0, 120)
        self.assertTrue(ready, log)
        self.assertLess(at, 4)
        self.assertLessEqual(longest, 1000)
        self.assertIn("worker ready", log)

    def test_a_worker_that_never_answers_ends_the_wait_at_its_deadline(self):
        for exits in ("-", 1):   # the child still runs, or it left with code 0 because another worker holds the lock
            with self.subTest(child_exits_at=exits):
                ready, at, _, _, log = self.run_case("wait", "-", exits, 0, 120)
                self.assertFalse(ready, log)
                self.assertGreaterEqual(at, 120)
                self.assertLess(at, 121)
                self.assertTrue(any("did not answer within 120" in line for line in log), log)

    def test_a_child_that_fails_ends_the_wait_at_once(self):
        ready, at, _, _, log = self.run_case("wait", "-", 2, 1, 120)
        self.assertFalse(ready, log)
        self.assertLess(at, 3)
        self.assertIn("worker exited with code 1", log)

    def test_the_window_keeps_waiting_long_past_the_deadline(self):
        ready, at, pings, longest, _ = self.run_case("window", 3600, "-")
        self.assertTrue(ready)
        self.assertGreaterEqual(at, 3600)
        self.assertLessEqual(at, 3602)
        self.assertLessEqual(longest, 2000, "the window opens the player at most 2 s after the worker answers")
        self.assertLess(pings, 3600 + 2, "a ping at most once a second, not a busy loop")

    def test_the_window_stops_waiting_only_when_it_is_told(self):
        ready, at, _, _, _ = self.run_case("window", "-", 10)
        self.assertFalse(ready)
        self.assertGreaterEqual(at, 10)
        self.assertLess(at, 12)


if __name__ == "__main__":
    unittest.main()
