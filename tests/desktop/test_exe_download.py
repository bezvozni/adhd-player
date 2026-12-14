"""The exe self-update installs a download only when it is exactly the release asset (issue #68).

On 2026-12-14 a download that stopped at 46 of 116 MB was put in place of the running exe, and the player could not
start again. Download.cs has no dependencies on the rest of the shell, so on Windows it is compiled here with the .NET
Framework csc.exe (the compiler the exe build uses) plus a small harness, and run on real files. The source checks run
on every OS.
"""
import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.paths import ROOT

EXE = ROOT / "desktop" / "windows" / "exe"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")

# check.exe <file> <size> <digest or ->: exit 0 when the file is the asset, else prints the reason and exits 1.
HARNESS = r"""
using System;
namespace AdhdPlayer
{
    static class Harness
    {
        static int Main(string[] args)
        {
            Console.OutputEncoding = System.Text.Encoding.UTF8;
            string wrong = Download.Mismatch(args[0], long.Parse(args[1]), args[2] == "-" ? "" : args[2]);
            if (wrong == null) return 0;
            Console.WriteLine(wrong);
            return 1;
        }
    }
}
"""


class SelfUpdateSource(unittest.TestCase):
    def setUp(self):
        self.source = (EXE / "SelfUpdate.cs").read_text(encoding="utf-8")
        self.apply = self.source[self.source.index("public static bool Apply("):self.source.index("public static void CleanUp(")]

    def test_the_download_is_checked_before_anything_is_swapped(self):
        check = self.apply.index("Download.Mismatch(fresh, assetSize, assetDigest)")
        refuse = self.apply.index("if (wrong != null) throw", check)
        swap = self.apply.index("File.Move(exe, old)")
        self.assertLess(check, refuse)
        self.assertLess(refuse, swap)
        # The only way into the swap is past the check: nothing renames the running exe before it.
        self.assertNotIn("File.Move(", self.apply[:check])

    def test_the_release_answer_gives_the_size_and_the_digest(self):
        check = self.source[self.source.index("public static void Check("):self.source.index("public static bool Apply(")]
        for wanted in ('asset.TryGetValue("size"', 'asset.TryGetValue("digest"', "assetSize = size;", "assetDigest = digest;"):
            self.assertIn(wanted, check)

    def test_an_exe_that_does_not_start_gives_the_name_back(self):
        start = self.apply.index('Process.Start(new ProcessStartInfo(exe, "--replace")')
        back = self.apply.index("File.Move(old, exe);", start)
        self.assertLess(back, self.apply.index("quit();", start))

    def test_the_build_compiles_every_source_file_of_the_shell(self):
        build = (EXE / "build.py").read_text(encoding="utf-8")
        for source in sorted(EXE.glob("*.cs")):
            self.assertIn(f'HERE / "{source.name}"', build, source.name)


@unittest.skipUnless(CSC.exists(), "needs the .NET Framework csc.exe that ships with Windows")
class DownloadCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.dir = Path(cls.tmp.name)
        harness = cls.dir / "Harness.cs"
        harness.write_text(HARNESS, encoding="utf-8")
        cls.check = cls.dir / "check.exe"
        built = subprocess.run([str(CSC), "/nologo", "/target:exe", f"/out:{cls.check}", str(EXE / "Download.cs"), str(harness)],
                               capture_output=True, text=True)
        if built.returncode:
            raise AssertionError("Download.cs does not compile:\n" + built.stdout + built.stderr)
        # A stand-in for the release asset, big enough that the old rule ("more than 10 MB") accepts 2/5 of it.
        cls.asset = bytes(range(256)) * (32 * 1024 * 1024 // 256)
        cls.size = len(cls.asset)
        cls.digest = "sha256:" + hashlib.sha256(cls.asset).hexdigest()

    def verdict(self, data, size, digest):
        path = self.dir / "ADHDPlayer.new.exe"
        path.write_bytes(data)
        done = subprocess.run([str(self.check), str(path), str(size), digest or "-"], capture_output=True, encoding="utf-8")
        self.assertIn(done.returncode, (0, 1), done.stdout + done.stderr)
        return done.returncode == 0, done.stdout.strip()

    def test_the_complete_file_is_accepted(self):
        self.assertEqual(self.verdict(self.asset, self.size, self.digest), (True, ""))
        self.assertEqual(self.verdict(self.asset, self.size, self.digest.upper().replace("SHA256:", "sha256:")), (True, ""))

    def test_a_download_that_stopped_early_is_refused(self):
        cut = self.asset[:self.size * 2 // 5]            # 46 of 116 MB on the day
        self.assertGreater(len(cut), 10 * 1024 * 1024)   # the only check there was before would have passed it
        ok, why = self.verdict(cut, self.size, self.digest)
        self.assertFalse(ok)
        self.assertIn(str(len(cut)), why)
        self.assertIn(str(self.size), why)

    def test_a_file_of_the_right_size_with_other_content_is_refused(self):
        changed = bytearray(self.asset)
        changed[self.size // 2] ^= 1
        ok, why = self.verdict(bytes(changed), self.size, self.digest)
        self.assertFalse(ok)
        self.assertTrue(why)

    def test_a_release_without_a_digest_is_checked_by_size(self):
        self.assertEqual(self.verdict(self.asset, self.size, ""), (True, ""))
        self.assertFalse(self.verdict(self.asset[:-1], self.size, "")[0])

    def test_an_unknown_size_or_digest_kind_is_refused(self):
        self.assertFalse(self.verdict(self.asset, 0, self.digest)[0])
        self.assertFalse(self.verdict(self.asset, self.size, "md5:" + hashlib.md5(self.asset).hexdigest())[0])


if __name__ == "__main__":
    unittest.main()
