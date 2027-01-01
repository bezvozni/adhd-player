"""The exe self-update installs a download only when it is exactly the release asset (issue #68).

What happened on 2026-12-14: the player was quit in the middle of a slow update download. The partial file stayed beside
the exe under the name ADHDPlayer.new.exe, no later start removed it, and it was then put in place of ADHDPlayer.exe by
hand: the player could not start again. The update did not install it. But it could have installed a short file by
itself: a download can end early without an error (a connection closed cleanly in the middle of the body just ends the
stream), and the only check was "at least 10 MB".

So the download is written to a part file inside the player folder, never under an exe name and not beside the exe; it
is compared with the size and SHA-256 that the release gives for the asset before anything is renamed; a file that
fails is deleted; leftovers are removed at start.

Download.cs has no dependencies on the rest of the shell, so on Windows it is compiled here with the .NET Framework
csc.exe (the compiler the exe build uses) plus a small harness, and run on real files. The source checks run on every OS.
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

# Exit 0 when all went well; exit 1 with the reason on a refusal. A digest of "-" stands for a release without one.
#   check.exe check <file> <size> <digest>            is the file the asset?
#   check.exe receive <body> <root> <size> <digest>   Download.Receive: the bytes of the file <body> arrive as the
#                                                     response body and go to the part file of the player folder <root>
#   check.exe lost <body> <root> <size> <digest>      the same, but the connection fails after those bytes
#   check.exe tidy <home> <root> [<home> <root> ...]  Download.Tidy for each pair
HARNESS = r"""
using System;
using System.IO;
namespace AdhdPlayer
{
    // A response body that fails after its bytes, as a reset connection or one that stalls past the read timeout does.
    class Lost : MemoryStream
    {
        public Lost(byte[] sent) : base(sent) { }
        public override int Read(byte[] buffer, int offset, int count)
        {
            int read = base.Read(buffer, offset, count);
            if (read == 0) throw new IOException("the connection was lost");
            return read;
        }
    }

    static class Harness
    {
        static string Digest(string text) { return text == "-" ? "" : text; }

        static int Main(string[] args)
        {
            Console.OutputEncoding = System.Text.Encoding.UTF8;
            try
            {
                if (args[0] == "check")
                {
                    string wrong = Download.Mismatch(args[1], long.Parse(args[2]), Digest(args[3]));
                    if (wrong == null) return 0;
                    Console.WriteLine(wrong);
                    return 1;
                }
                if (args[0] == "receive" || args[0] == "lost")
                {
                    byte[] sent = File.ReadAllBytes(args[1]);
                    using (Stream body = args[0] == "lost" ? new Lost(sent) : new MemoryStream(sent))
                        Download.Receive(body, Download.PartPath(args[2]), long.Parse(args[3]), Digest(args[4]));
                    return 0;
                }
                if (args[0] == "tidy")
                {
                    for (int i = 1; i + 1 < args.Length; i += 2) Download.Tidy(args[i], args[i + 1]);
                    return 0;
                }
                return 2;
            }
            catch (IOException ex)
            {
                Console.WriteLine(ex.Message);
                return 1;
            }
        }
    }
}
"""


def code(text):
    """C# source without its // comments: they tell what happened and name the file that the code must not create."""
    return "\n".join(line.split("//")[0] for line in text.splitlines())


def method(text, signature):
    """The text of one method of a class, from its signature to its closing brace."""
    start = text.index(signature)
    return text[start:text.index("\n        }", start)]


class SelfUpdateSource(unittest.TestCase):
    def setUp(self):
        self.source = (EXE / "SelfUpdate.cs").read_text(encoding="utf-8")
        self.download = (EXE / "Download.cs").read_text(encoding="utf-8")
        self.apply = self.source[self.source.index("public static bool Apply("):self.source.index("public static void CleanUp(")]

    def test_the_download_is_checked_before_anything_is_swapped(self):
        receive = self.apply.index("Download.Receive(body, part, assetSize, assetDigest);")
        swap = self.apply.index("File.Move(exe, old)")
        self.assertLess(receive, swap)
        # The only way into the swap is past the check: nothing renames the running exe before it.
        self.assertNotIn("File.Move(", self.apply[:receive])
        # Receive returns only when the file is the asset: anything else is deleted and the reason is thrown.
        body = method(self.download, "public static void Receive(")
        check = body.index("wrong = Mismatch(path, size, digest);")
        self.assertIn("if (wrong != null) { Drop(path); throw new IOException(wrong); }", body[check:])

    def test_before_the_check_the_download_exists_only_as_the_part_file(self):
        self.assertIn("string part = Download.PartPath(Program.Root);", self.apply)
        before = code(self.apply[:self.apply.index("File.Move(exe, old)")])
        self.assertIn("Download.Receive(body, part, assetSize, assetDigest);", before)
        for writing in ("File.Create", "File.Open", "File.Write", "File.Copy", "File.Move", "FileStream", ".CopyTo("):
            self.assertNotIn(writing, before, writing)

    def test_no_file_is_created_under_another_exe_name(self):
        # ADHDPlayer.new.exe is named in the code once: as a leftover of older versions, to delete at start.
        self.assertFalse(".new.exe" in code(self.source), "SelfUpdate.cs names ADHDPlayer.new.exe")
        download = code(self.download)
        self.assertEqual(download.count(".new.exe"), 1)
        self.assertIn('Drop(Path.Combine(home, "ADHDPlayer.new.exe"));', method(download, "public static void Tidy("))
        self.assertNotIn(".exe", method(download, "public static string PartPath("))

    def test_leftovers_are_removed_at_start_by_the_one_running_instance(self):
        self.assertIn("Download.Tidy(Program.Home, Program.Root);", method(self.source, "public static void CleanUp("))
        # Deleting is safe only while no other instance can be downloading. CleanUp is called in one place, and a
        # launch that does not own the mutex has returned before it gets there.
        shell = (EXE / "Shell.cs").read_text(encoding="utf-8")
        self.assertEqual(shell.count("SelfUpdate.CleanUp()"), 1)
        self.assertIn("SelfUpdate.CleanUp()", method(shell, "static int RunWindow("))
        self.assertEqual(shell.count("RunWindow("), 2)   # the method and its one call
        main = method(shell, "static int Main(")
        second_launch = main.index('if (!owner && !Has(args, "--extract-only"))')
        leaves = main.index("return 0;", second_launch)
        unpack_only = main.index('if (Has(args, "--extract-only")) return 0;', leaves)
        self.assertLess(unpack_only, main.index("return RunWindow(args, showSignal);"))

    def test_a_stalled_download_fails_in_a_minute(self):
        timeout = self.apply.index("second.ReadWriteTimeout = 60000;")
        self.assertLess(timeout, self.apply.index("second.GetResponse()"))

    def test_the_release_answer_gives_the_size_and_the_digest(self):
        check = self.source[self.source.index("public static void Check("):self.source.index("public static bool Apply(")]
        for wanted in ('asset.TryGetValue("size"', 'asset.TryGetValue("digest"', "assetSize = size;", "assetDigest = digest;"):
            self.assertIn(wanted, check)

    def test_an_exe_that_does_not_start_gives_the_name_back(self):
        start = self.apply.index('Process.Start(new ProcessStartInfo(exe, "--replace" + again)')
        away = self.apply.index("File.Move(exe, part);", start)
        back = self.apply.index("File.Move(old, exe);", away)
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
        # A small one for the cases where the size does not matter.
        cls.small = cls.asset[:1000003]
        cls.small_digest = "sha256:" + hashlib.sha256(cls.small).hexdigest()

    def harness(self, *args):
        done = subprocess.run([str(self.check), *map(str, args)], capture_output=True, encoding="utf-8")
        self.assertIn(done.returncode, (0, 1), done.stdout + done.stderr)
        return done.returncode == 0, done.stdout.strip()

    def verdict(self, data, size, digest):
        path = self.dir / "exe-update.part"
        path.write_bytes(data)
        return self.harness("check", path, size, digest or "-")

    def install(self):
        """The exe with its player folder beside it, as after the first launch; the folder has no cache yet."""
        home = Path(tempfile.mkdtemp(dir=self.dir))
        (home / "ADHDPlayer.exe").write_bytes(b"a stand-in for the exe that is running")
        (home / "player").mkdir()
        return home, home / "player"

    def files(self, home):
        return sorted(path.relative_to(home).as_posix() for path in home.rglob("*") if path.is_file())

    def receive(self, how, sent, root):
        body = self.dir / "body.bin"
        body.write_bytes(sent)
        return self.harness(how, body, root, len(self.small), self.small_digest)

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

    def test_a_complete_download_waits_in_the_player_folder_under_a_name_that_is_not_an_exe(self):
        home, root = self.install()
        self.assertEqual(self.receive("receive", self.small, root), (True, ""))
        self.assertEqual(self.files(home), ["ADHDPlayer.exe", "player/cache/exe-update.part"])
        self.assertEqual((root / "cache" / "exe-update.part").read_bytes(), self.small)

    def test_a_body_that_ends_early_leaves_no_file(self):
        # A connection closed cleanly in the middle of the body only ends the stream: the copy returns without an error.
        home, root = self.install()
        cut = self.small[:len(self.small) * 2 // 5]
        ok, why = self.receive("receive", cut, root)
        self.assertFalse(ok)
        self.assertIn(str(len(cut)), why)
        self.assertIn(str(len(self.small)), why)
        self.assertEqual(self.files(home), ["ADHDPlayer.exe"])

    def test_a_body_with_other_content_leaves_no_file(self):
        home, root = self.install()
        changed = bytearray(self.small)
        changed[len(changed) // 2] ^= 1
        ok, why = self.receive("receive", bytes(changed), root)
        self.assertFalse(ok)
        self.assertTrue(why)
        self.assertEqual(self.files(home), ["ADHDPlayer.exe"])

    def test_a_connection_lost_in_the_middle_leaves_no_file(self):
        home, root = self.install()
        ok, why = self.receive("lost", self.small[:len(self.small) // 2], root)
        self.assertFalse(ok)
        self.assertIn("the connection was lost", why)
        self.assertEqual(self.files(home), ["ADHDPlayer.exe"])

    def test_leftovers_of_an_interrupted_update_are_removed_at_start(self):
        home, root = self.install()
        running = (home / "ADHDPlayer.exe").read_bytes()
        (home / "ADHDPlayer.new.exe").write_bytes(self.small[:4000])      # where older versions downloaded
        (root / "cache").mkdir()
        (root / "cache" / "exe-update.part").write_bytes(self.small[:4000])
        (root / "cache" / "audio.webm.part").write_bytes(b"another download, not ours")
        # Nothing to remove (not even a player folder), and a leftover that another program holds open: no error.
        fresh, _ = self.install()
        busy, busy_root = self.install()
        held = busy / "ADHDPlayer.new.exe"
        held.write_bytes(b"held")
        with open(held, "rb"):
            self.assertEqual(self.harness("tidy", home, root, fresh, fresh / "nowhere", busy, busy_root), (True, ""))
        self.assertEqual(self.files(home), ["ADHDPlayer.exe", "player/cache/audio.webm.part"])
        self.assertEqual((home / "ADHDPlayer.exe").read_bytes(), running)
        self.assertEqual(self.files(fresh), ["ADHDPlayer.exe"])
        self.assertEqual(self.files(busy), ["ADHDPlayer.exe", "ADHDPlayer.new.exe"])


if __name__ == "__main__":
    unittest.main()
