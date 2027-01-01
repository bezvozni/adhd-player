"""The skip key's straight way to the player page (issue #540): keys.py -> the exe's key window -> a web message.

The worker shares one Python interpreter with the selection and the archive's threads, so a skip that went only
through it waited 1-2.4 s on a busy afternoon (live log, 2027-01-01). keys.py now hands the skip to the exe's
message-only window first (tell_window, WM_COPYDATA), and the shell posts it to its page (KeyCommands.cs,
Shell.PostKeyCommand); the page drops the worker's copy by its press time (tests/page/test_player.cjs,
testSkipThroughTheExeWindow).

On Windows KeyCommands.cs is compiled here with the .NET Framework csc.exe and a small harness that makes the window
and prints what it hands on; keys.py's own tell_window sends to it. On Linux only the source checks run.
"""
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from desktop.windows.hotkeys import keys as K
from tests.paths import ROOT

EXE = ROOT / "desktop" / "windows" / "exe"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
PRESS_TO_WINDOW_MS = 50     # the listener's budget from a press to the page (the owner, 2027-01-01: «в ту же наносекунду»)

#   check.exe clean <json> ...            prints KeyCommands.Clean(json) for each, "null" for none
#   check.exe serve take|refuse <count>   makes the window, prints "ready", then "got <json>" for each command it is
#                                         handed, answering as told; ends after <count> commands or 20 s
HARNESS = r"""
using System;
using System.Windows.Forms;
namespace AdhdPlayer
{
    static class Program { public static void Log(string line) { Console.Error.WriteLine(line); } }
    static class Harness
    {
        [STAThread]
        static int Main(string[] args)
        {
            if (args[0] == "clean")
            {
                for (int i = 1; i < args.Length; i++) Console.WriteLine(KeyCommands.Clean(args[i]) ?? "null");
                return 0;
            }
            bool take = args[1] == "take";
            int left = int.Parse(args[2]);
            var window = new KeyCommands(delegate(string json)
            {
                Console.WriteLine("got " + json);
                Console.Out.Flush();
                if (--left == 0) Application.ExitThread();
                return take;
            });
            var timer = new Timer();
            timer.Interval = 20000;
            timer.Tick += delegate { Application.ExitThread(); };
            timer.Start();
            Console.WriteLine("ready");
            Console.Out.Flush();
            Application.Run();
            GC.KeepAlive(window);
            return 0;
        }
    }
}
"""


class Source(unittest.TestCase):
    """keys.py and the exe agree on the window, and the shell makes it and hands its commands to the page."""

    def test_keys_and_exe_name_the_same_window_tag_and_commands(self):
        source = (EXE / "KeyCommands.cs").read_text(encoding="utf-8")
        self.assertIn(f'Title = "{K.KEY_WINDOW}"', source)
        self.assertIn(f"Tag = {K.KEY_WINDOW_TAG:#x}", source)
        commands = re.search(r"Commands = \{([^}]*)\}", source).group(1)
        self.assertEqual(tuple(re.findall(r'"(\w+)"', commands)), K.THROUGH_WINDOW)
        self.assertEqual(K.THROUGH_WINDOW, ("altx", "skimstart", "skimstop", "altxundo"),
                         "only the skip key's commands (#551, #575): the volume tap is the worker's volume module's")

    def test_the_shell_makes_the_window_and_posts_to_its_page(self):
        shell = (EXE / "Shell.cs").read_text(encoding="utf-8")
        self.assertIn("new KeyCommands(PostKeyCommand)", shell)
        self.assertRegex(shell, r"core\.PostWebMessageAsJson\(json\)")
        self.assertIn('str(HERE / "KeyCommands.cs")', (EXE / "build.py").read_text(encoding="utf-8"))

    def test_tell_window_answers_false_where_there_is_no_window(self):
        if os.name == "nt":
            self.skipTest("a Windows runner may have an exe's window open")
        self.assertFalse(K.tell_window({"cmd": "altx", "at": 1}), "no Windows, no window: the worker's copy alone")


@unittest.skipUnless(CSC.exists(), "needs csc.exe of the .NET Framework (Windows)")
class Compiled(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        folder = Path(cls.tmp.name)
        harness = folder / "Harness.cs"
        harness.write_text(HARNESS, encoding="utf-8")
        cls.exe = folder / "check.exe"
        command = [str(CSC), "/nologo", "/langversion:5", "/target:exe", f"/out:{cls.exe}",
                   "/reference:System.Windows.Forms.dll", "/reference:System.Web.Extensions.dll",
                   str(EXE / "KeyCommands.cs"), str(harness)]
        built = subprocess.run(command, capture_output=True, text=True)
        if built.returncode != 0:
            raise AssertionError("KeyCommands.cs does not compile:\n" + built.stdout + built.stderr)

    def serve(self, answer, count):
        process = subprocess.Popen([str(self.exe), "serve", answer, str(count)], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        self.assertEqual(process.stdout.readline().strip(), "ready")
        return process

    def test_clean_keeps_the_skip_and_its_press_time_only(self):
        done = subprocess.run([str(self.exe), "clean", '{"cmd":"altx","at":1800000000000.4,"x":"<script>"}',
                               '{"cmd":"altx"}', '{"cmd":"altx","at":"soon"}', '{"cmd":"volup","at":1}',
                               '{"cmd":["altx"]}', "[1]", "not json"], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = done.stdout.splitlines()
        self.assertEqual(json.loads(lines[0]), {"cmd": "altx", "at": 1800000000000, "via": "window"})
        self.assertEqual(json.loads(lines[1]), {"cmd": "altx", "via": "window"})
        self.assertEqual(json.loads(lines[2]), {"cmd": "altx", "via": "window"}, "no press time unless a number")
        self.assertEqual(lines[3:], ["null"] * 4)

    def test_clean_keeps_the_held_skip_keys_commands(self):
        """#551: the held skip key's skimstart and skimstop reach the page through the window like a tap."""
        done = subprocess.run([str(self.exe), "clean", '{"cmd":"skimstart","at":1800000000000}',
                               '{"cmd":"skimstop","at":1800000000900,"x":1}', '{"cmd":"pausetoggle","at":1}',
                               '{"cmd":"altxundo","at":1800000000000}'],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = done.stdout.splitlines()
        self.assertEqual(json.loads(lines[0]), {"cmd": "skimstart", "at": 1800000000000, "via": "window"})
        self.assertEqual(json.loads(lines[1]), {"cmd": "skimstop", "at": 1800000000900, "via": "window"})
        self.assertEqual(lines[2], "null", "a pause is the worker's to map, not the window's")
        self.assertEqual(json.loads(lines[3]), {"cmd": "altxundo", "at": 1800000000000, "via": "window"}, "#575")

    def test_a_skip_from_keys_py_reaches_the_window_within_the_budget(self):
        process = self.serve("take", 2)
        self.assertFalse(K.tell_window({"cmd": "volup"}),
                         "a command the window is not for is refused, and the worker's copy alone goes out")
        # The first skip through a fresh window is timed too: the window loads its JSON reader as it starts (#573).
        began = time.perf_counter()
        self.assertTrue(K.tell_window({"cmd": "altx", "at": 1_800_000_000_000}),
                        "the window took the skip and handed it to the page")
        first = (time.perf_counter() - began) * 1000
        began = time.perf_counter()
        told = K.tell_window({"cmd": "altx", "at": 1_800_000_000_500})
        took = (time.perf_counter() - began) * 1000
        self.assertTrue(told)
        out, err = process.communicate(timeout=30)
        self.assertEqual([json.loads(line[4:]) for line in out.splitlines() if line.startswith("got ")],
                         [{"cmd": "altx", "at": 1_800_000_000_000, "via": "window"},
                          {"cmd": "altx", "at": 1_800_000_000_500, "via": "window"}], err)
        print(f"key window: first skip {first:.1f} ms, the next {took:.1f} ms")   # for the job log
        self.assertLess(first, PRESS_TO_WINDOW_MS, f"the first skip took {first:.1f} ms to reach the window")
        self.assertLess(took, PRESS_TO_WINDOW_MS, f"a press took {took:.1f} ms to reach the window")
        self.assertTrue(K._key_window, "set up once and kept")

    def test_a_window_without_a_page_says_so(self):
        process = self.serve("refuse", 1)
        self.assertFalse(K.tell_window({"cmd": "altx", "at": 7}), "no page to hand it to: the worker's copy must do")
        process.communicate(timeout=30)


if __name__ == "__main__":
    unittest.main()
