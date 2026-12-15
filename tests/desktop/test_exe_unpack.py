"""What a start of the exe writes into the player folder (issue #105).

A new exe used to unpack its whole payload over the folder, also when an update from main had already brought newer
player files: the listener was back on an older page and worker and had to update once more. The rule is in
desktop/windows/exe/Payload.cs, which depends on nothing else in the shell. It is compiled here with a small harness
and run on real folders: with the .NET Framework csc.exe on Windows (the compiler the exe build uses), or with Mono
where that is installed. The source checks run on every OS.
"""
import calendar
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

import updates
from tests.paths import ROOT

EXE = ROOT / "desktop" / "windows" / "exe"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
MCS, MONO = shutil.which("mcs"), shutil.which("mono")

# unpack.exe <payload.zip> <player folder> <payload id> <build time or -> [<file to hold open meanwhile>]
# prints "log <line>" for every log line and "did <what Payload.Apply returned>".
HARNESS = r"""
using System;
using System.IO;
namespace AdhdPlayer
{
    static class Harness
    {
        static int Main(string[] args)
        {
            FileStream held = args.Length > 4 ? new FileStream(args[4], FileMode.Open, FileAccess.Read, FileShare.None) : null;
            try
            {
                string did = Payload.Apply(delegate { return File.OpenRead(args[0]); }, args[1], args[2], Payload.ParseTime(args[3]),
                                           delegate(string line) { Console.WriteLine("log " + line); });
                Console.WriteLine("did " + did);
                return 0;
            }
            finally { if (held != null) held.Dispose(); }
        }
    }
}
"""

OLD, NEW = "aaaaaaaaaaaa", "bbbbbbbbbbbb"           # payload ids: 12 hex digits of the commit the exe was built from
BUILT_OLD, BUILT_NEW = "2026-12-13T09:41:53Z", "2026-12-14T15:26:55Z"
MAIN = "c" * 40                                    # a commit of main that an update brought into the folder
PYTHON = "runtime/python/python.exe"


def seconds(stamp):
    return calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))


class ShellSource(unittest.TestCase):
    def test_the_shell_leaves_the_decision_to_payload_cs(self):
        shell = (EXE / "Shell.cs").read_text(encoding="utf-8")
        unpack = shell[shell.index("static class Unpack"):shell.index("sealed class Shell")]
        self.assertIn("Payload.Apply(", unpack)
        self.assertIn('"AdhdPlayer.build-time.txt"', unpack)
        # Nothing in the shell removes the commit an update recorded; only Payload.cs may, after a full unpack.
        self.assertNotIn(".source-sha", shell)

    def test_the_build_compiles_payload_cs(self):
        self.assertIn('HERE / "Payload.cs"', (EXE / "build.py").read_text(encoding="utf-8"))

    def test_the_windows_build_runs_the_compiled_checks(self):
        # The Tests workflow runs on Linux without a C# compiler, where the class below is skipped.
        workflow = (ROOT / ".github" / "workflows" / "windows-exe.yml").read_text(encoding="utf-8")
        self.assertIn("python -B -m unittest tests.desktop.test_exe_unpack", workflow)


@unittest.skipUnless(CSC.exists() or (MCS and MONO), "needs a C# compiler: csc.exe of Windows, or Mono")
class Unpacking(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.dir = Path(cls.tmp.name)
        harness = cls.dir / "Harness.cs"
        harness.write_text(HARNESS, encoding="utf-8")
        cls.exe = cls.dir / "unpack.exe"
        sources = [str(EXE / "Payload.cs"), str(harness)]
        if CSC.exists():
            command = [str(CSC), "/nologo", "/target:exe", f"/out:{cls.exe}", "/reference:System.IO.Compression.dll",
                       "/reference:System.IO.Compression.FileSystem.dll"] + sources
            cls.runner = []
        else:   # C# 5, as csc.exe of the .NET Framework understands it
            command = [MCS, "-nologo", "-langversion:5", "-target:exe", f"-out:{cls.exe}", "-r:System.IO.Compression.dll",
                       "-r:System.IO.Compression.FileSystem.dll"] + sources
            cls.runner = [MONO]
        built = subprocess.run(command, capture_output=True, text=True)
        if built.returncode != 0:
            raise AssertionError("Payload.cs does not compile:\n" + built.stdout + built.stderr)
        cls.cases = 0

    def setUp(self):
        type(self).cases += 1
        # Two folders deep, so that a "../" entry that got through would still land inside the test's own folder.
        self.case = self.dir / f"case{self.cases}"
        self.player = self.case / "beside-the-exe" / "player"
        self.player.mkdir(parents=True)

    def payload(self, name, page="page of " + NEW, python="python of " + NEW, extra=None):
        files = {"player.html": page, "server.py": "worker", PYTHON: python, "runtime/webview2/WebView2Loader.dll": "loader"}
        files.update(extra or {})
        path = self.case / name
        with zipfile.ZipFile(path, "w") as archive:
            for entry, text in files.items():
                archive.writestr(entry, text)
        return path

    def start(self, payload, ident, built, hold=None):
        """One start of an exe that carries this payload: what it did, and its log lines."""
        command = self.runner + [str(self.exe), str(payload), str(self.player), ident, built] + ([str(hold)] if hold else [])
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = done.stdout.splitlines()
        return lines[-1][len("did "):], [line[len("log "):] for line in lines if line.startswith("log ")]

    def read(self, name):
        return (self.player / name).read_text(encoding="utf-8")

    def first_exe(self):
        """The folder as the older exe left it."""
        did, _ = self.start(self.payload("old.zip", page="page of " + OLD, python="python of " + OLD), OLD, BUILT_OLD)
        self.assertEqual(did, "all")

    def update_from_main(self, when):
        """What updates.py does to the folder: newer player files and the commit they are from."""
        (self.player / "player.html").write_text("page of main", encoding="utf-8")
        source = self.player / ".source-sha"
        source.write_text(MAIN, encoding="utf-8")
        os.utime(source, (seconds(when), seconds(when)))

    def held_file_is_intact(self):
        # Windows refuses to open a file that is in use, so it stays whole. Mono on Linux empties it before it notices.
        if not self.runner:
            self.assertEqual(self.read(PYTHON), "python of " + OLD)

    def test_a_first_start_unpacks_everything(self):
        did, log = self.start(self.payload("new.zip"), NEW, BUILT_NEW)
        self.assertEqual(did, "all")
        self.assertEqual(self.read("player.html"), "page of " + NEW)
        self.assertEqual(self.read(PYTHON), "python of " + NEW)
        self.assertEqual(self.read(".payload-id"), NEW)
        self.assertEqual(self.read(".payload-built"), BUILT_NEW)
        self.assertIn("unpacking payload " + NEW, log[0])

    def test_the_same_exe_never_unpacks_again(self):
        self.first_exe()
        (self.player / "player.html").write_text("edited", encoding="utf-8")
        (self.player / PYTHON).write_text("edited", encoding="utf-8")
        did, log = self.start(self.payload("old.zip", page="page of " + OLD), OLD, BUILT_OLD)
        self.assertEqual((did, log), ("same", []))
        self.assertEqual(self.read("player.html"), "edited")
        self.assertEqual(self.read(PYTHON), "edited")

    def test_a_newer_exe_unpacks_over_what_an_exe_unpacked(self):
        self.first_exe()
        did, _ = self.start(self.payload("new.zip"), NEW, BUILT_NEW)
        self.assertEqual(did, "all")
        self.assertEqual(self.read("player.html"), "page of " + NEW)
        self.assertEqual(self.read(PYTHON), "python of " + NEW)
        self.assertEqual(self.read(".payload-id"), NEW)

    def test_a_folder_updated_from_main_after_the_exe_was_built_keeps_its_files(self):
        # Issue #105: the exe release is from an older commit than the folder already holds.
        self.first_exe()
        self.update_from_main("2026-12-14T16:00:00Z")
        did, log = self.start(self.payload("new.zip"), NEW, BUILT_NEW)
        self.assertEqual(did, "runtime")
        self.assertEqual(self.read("player.html"), "page of main")
        self.assertEqual(self.read("server.py"), "worker")              # the older exe's: also not touched
        self.assertEqual(self.read(PYTHON), "python of " + NEW)         # the runtimes are always the exe's
        self.assertEqual(self.read(".payload-id"), NEW)
        self.assertIn("runtime only", log[0])
        # The update check still knows which commit the folder holds: no second update, no second restart.
        self.assertEqual(updates.source_sha(self.player), MAIN)
        # And the new exe does not look at the folder again.
        self.assertEqual(self.start(self.payload("new.zip"), NEW, BUILT_NEW), ("same", []))

    def test_an_exe_built_after_the_last_update_unpacks_everything(self):
        self.first_exe()
        self.update_from_main("2026-12-14T12:17:00Z")
        did, _ = self.start(self.payload("new.zip"), NEW, BUILT_NEW)
        self.assertEqual(did, "all")
        self.assertEqual(self.read("player.html"), "page of " + NEW)
        self.assertFalse((self.player / ".source-sha").exists())
        self.assertEqual(updates.source_sha(self.player), NEW)

    def test_an_exe_of_the_commit_the_folder_holds_keeps_the_files(self):
        self.first_exe()
        self.update_from_main("2026-12-14T15:25:00Z")   # main was at this commit a minute before its exe was built
        (self.player / ".source-sha").write_text(NEW + "0" * 28, encoding="utf-8")
        os.utime(self.player / ".source-sha", (seconds("2026-12-14T15:25:00Z"),) * 2)
        did, _ = self.start(self.payload("new.zip"), NEW, BUILT_NEW)
        self.assertEqual(did, "runtime")
        self.assertEqual(self.read("player.html"), "page of main")
        self.assertTrue((self.player / ".source-sha").exists())

    def test_a_build_with_local_edits_unpacks_over_its_own_commit(self):
        self.first_exe()
        self.update_from_main("2026-12-14T15:25:00Z")
        (self.player / ".source-sha").write_text(NEW + "0" * 28, encoding="utf-8")
        os.utime(self.player / ".source-sha", (seconds("2026-12-14T15:25:00Z"),) * 2)
        did, _ = self.start(self.payload("new.zip"), NEW + "-dirty-20261214152655", BUILT_NEW)
        self.assertEqual(did, "all")
        self.assertEqual(self.read("player.html"), "page of " + NEW)

    def test_an_exe_that_does_not_know_when_it_was_built_unpacks_everything(self):
        self.first_exe()
        self.update_from_main("2026-12-14T16:00:00Z")
        did, _ = self.start(self.payload("new.zip"), NEW, "-")
        self.assertEqual(did, "all")
        self.assertEqual(self.read("player.html"), "page of " + NEW)
        self.assertFalse((self.player / ".payload-built").exists())

    def test_an_older_exe_started_by_mistake_writes_nothing(self):
        did, _ = self.start(self.payload("new.zip"), NEW, BUILT_NEW)
        self.assertEqual(did, "all")
        before = {path.relative_to(self.player).as_posix(): path.read_bytes() for path in self.player.rglob("*") if path.is_file()}
        did, log = self.start(self.payload("old.zip", page="page of " + OLD, python="python of " + OLD), OLD, BUILT_OLD)
        self.assertEqual(did, "older")
        self.assertIn("not unpacked", log[0])
        after = {path.relative_to(self.player).as_posix(): path.read_bytes() for path in self.player.rglob("*") if path.is_file()}
        self.assertEqual(after, before)

    def test_a_file_in_use_is_written_at_a_later_start(self):
        self.first_exe()
        new = self.payload("new.zip")
        did, log = self.start(new, NEW, BUILT_NEW, hold=self.player / PYTHON)   # the old worker still runs on it
        self.assertEqual(did, "all")
        self.assertNotEqual(self.read(PYTHON), "python of " + NEW)
        self.held_file_is_intact()
        self.assertTrue(any(line.startswith("kept ") for line in log), log)
        self.assertEqual(self.read(".payload-retry").split(), [PYTHON])
        self.assertEqual(self.read("player.html"), "page of " + NEW)
        # Still running at the next start: asked again, nothing else is touched.
        (self.player / "player.html").write_text("edited", encoding="utf-8")
        did, _ = self.start(new, NEW, BUILT_NEW, hold=self.player / PYTHON)
        self.assertEqual(did, "retry")
        self.assertNotEqual(self.read(PYTHON), "python of " + NEW)
        self.held_file_is_intact()
        self.assertEqual(self.read(".payload-retry").split(), [PYTHON])
        # The worker is gone: the file arrives and the list ends.
        did, log = self.start(new, NEW, BUILT_NEW)
        self.assertEqual(did, "retry")
        self.assertEqual(self.read(PYTHON), "python of " + NEW)
        self.assertEqual(self.read("player.html"), "edited")
        self.assertFalse((self.player / ".payload-retry").exists())
        self.assertIn("wrote 1 of 1", log[-1])
        self.assertEqual(self.start(new, NEW, BUILT_NEW), ("same", []))

    def test_an_entry_cannot_leave_the_player_folder(self):
        did, _ = self.start(self.payload("new.zip", extra={"../outside.txt": "escaped", "desktop/keys.py": "keys"}), NEW, BUILT_NEW)
        self.assertEqual(did, "all")
        self.assertEqual(self.read("desktop/keys.py"), "keys")
        self.assertEqual([path.name for path in self.case.rglob("outside.txt")], [])


if __name__ == "__main__":
    unittest.main()
