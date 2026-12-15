"""The exe self-update shows how much it has downloaded and can be cancelled (issue #106).

What happened on 2026-12-14: an update of the exe downloaded slowly for minutes. The title bar said only "Обновляю exe…",
the menu had no way to stop it, and quitting the player in the middle left a partial file behind (issue #68 deals with
that file). Now the download is a read loop in Download.cs that counts the bytes: the pill reads "46 / 116 МБ", the
update menu has a cancel item, and quitting the player cancels the download too. A cancelled or stalled download
leaves no file.

Download.cs has no dependencies on the rest of the shell, so on Windows it is compiled here with the .NET Framework
csc.exe and a small harness that downloads over real HTTP from a local server: slow, or silent after 1 MiB. The source
checks (who calls what in the shell) run on every OS.
"""
import hashlib
import http.server
import os
import re
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests.paths import ROOT

EXE = ROOT / "desktop" / "windows" / "exe"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")

MiB = 1024 * 1024
BODY = bytes(range(256)) * (3 * MiB // 256)   # the stand-in for the release asset
DIGEST = "sha256:" + hashlib.sha256(BODY).hexdigest()

# Exit 0 when all went well; exit 1 with the reason when the download failed or was cancelled.
#   get.exe get <url> <root> <size> <digest> <read timeout ms> <cancel at bytes, 0 = never>
#       Download.Begin, then the body of <url> goes through Download.Receive to the part file of the player folder
#       <root>, as SelfUpdate.Apply does it. Every 20 ms it prints "progress <done> <total> <megabytes>".
#   get.exe mb <size> <bytes>
#       Download.Begin(size), then <bytes> zero bytes through Receive (the check refuses them), then the megabytes.
HARNESS = r"""
using System;
using System.IO;
using System.Net;
using System.Threading;
namespace AdhdPlayer
{
    static class Harness
    {
        static void Show()
        {
            Console.WriteLine("progress " + Download.Done + " " + Download.Total + " " + Download.Megabytes());
        }

        static int Main(string[] args)
        {
            Console.OutputEncoding = System.Text.Encoding.UTF8;
            try
            {
                if (args[0] == "mb")
                {
                    long size = long.Parse(args[1]);
                    Download.Begin(size);
                    string part = Path.Combine(Path.GetTempPath(), "mb-" + Guid.NewGuid().ToString("N") + ".part");
                    try { Download.Receive(new MemoryStream(new byte[long.Parse(args[2])]), part, size, ""); }
                    catch (IOException) { }
                    Console.WriteLine(Download.Megabytes());
                    return 0;
                }
                if (args[0] == "get")
                {
                    long size = long.Parse(args[3]);
                    long cancelAt = long.Parse(args[6]);
                    Download.Begin(size);
                    bool running = true;
                    var watcher = new Thread(delegate()
                    {
                        while (running)
                        {
                            Show();
                            if (cancelAt > 0 && Download.Done >= cancelAt) Download.Cancel();
                            Thread.Sleep(20);
                        }
                    });
                    watcher.IsBackground = true;
                    watcher.Start();
                    try
                    {
                        var request = (HttpWebRequest)WebRequest.Create(args[1]);
                        request.Timeout = 30000;
                        request.ReadWriteTimeout = int.Parse(args[5]);
                        using (var response = request.GetResponse())
                        using (var body = response.GetResponseStream())
                            Download.Receive(body, Download.PartPath(args[2]), size, args[4]);
                    }
                    finally
                    {
                        running = false;
                        watcher.Join();
                        Show();
                    }
                    return 0;
                }
                return 2;
            }
            catch (Exception ex)
            {
                Console.WriteLine("failed: " + ex.GetType().Name + ": " + ex.Message);
                return 1;
            }
        }
    }
}
"""


def code(text):
    """C# source without its // comments."""
    return "\n".join(line.split("//")[0] for line in text.splitlines())


def method(text, signature):
    """The text of one method of a class, from its signature to its closing brace."""
    start = text.index(signature)
    return text[start:text.index("\n        }", start)]


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


class Body(http.server.BaseHTTPRequestHandler):
    """/slow: the whole body in 64 KiB pieces, 25 ms apart (about 1.2 s). /silent: 1 MiB, then nothing."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        try:
            if self.path == "/slow":
                for start in range(0, len(BODY), 64 * 1024):
                    self.wfile.write(BODY[start:start + 64 * 1024])
                    self.wfile.flush()
                    time.sleep(0.025)
            elif self.path == "/silent":
                self.wfile.write(BODY[:MiB])
                self.wfile.flush()
                self.server.release.wait(60)
        except OSError:
            pass   # the client went away: a cancel or a timeout


class ShellSource(unittest.TestCase):
    def setUp(self):
        self.download = code((EXE / "Download.cs").read_text(encoding="utf-8"))
        self.update = code((EXE / "SelfUpdate.cs").read_text(encoding="utf-8"))
        self.frame = code((EXE / "Frame.cs").read_text(encoding="utf-8"))
        self.shell = code((EXE / "Shell.cs").read_text(encoding="utf-8"))

    def test_the_body_is_copied_by_a_loop_that_counts_and_can_stop(self):
        receive = method(self.download, "public static void Receive(")
        self.assertNotIn(".CopyTo(", receive)
        copy = method(self.download, "static void Copy(")
        self.assertIn("if (stop) throw new IOException(", copy)
        self.assertIn("Interlocked.Add(ref done, read);", copy)

    def test_each_update_starts_from_zero_without_an_old_cancel(self):
        apply = method(self.update, "public static bool Apply(")
        begin = apply.index("Download.Begin(assetSize);")
        self.assertLess(begin, apply.index("Request(assetUrl"))
        self.assertLess(apply.index("Busy = true;"), begin)
        self.assertIn("stop = false;", method(self.download, "public static void Begin("))

    def test_the_pill_shows_the_megabytes_while_the_exe_downloads(self):
        pill = method(self.frame, "string PillText(")
        busy = pill.index("if (SelfUpdate.Busy)")
        self.assertIn("Download.Megabytes()", pill[busy:pill.index("return", pill.index("return", busy) + 1)])
        # Repainted once a second while it runs, and the timer ends with the update.
        apply = method(self.frame, "public static void ApplyExe(")
        self.assertIn("new System.Threading.Timer(delegate { Later(Raise); }, null, 1000, 1000)", apply)
        self.assertIn("finally { ticks.Dispose(); }", apply)

    def test_the_menu_shows_the_megabytes_and_cancels(self):
        fill = method(self.frame, "public static void Fill(")
        busy = fill.index("if (SelfUpdate.Busy)")
        offer = fill.index("else if (SelfUpdate.Available)")
        self.assertLess(busy, offer)   # while it downloads, no second "Обновить exe сейчас"
        self.assertIn("Download.Megabytes()", fill[busy:offer])
        self.assertIn('items.Add("Отменить обновление exe").Click += delegate { CancelExe(); };', fill[busy:offer])
        self.assertIn("Download.Cancel();", method(self.frame, "static void CancelExe("))

    def test_a_cancelled_release_is_not_downloaded_again_by_itself(self):
        self.assertIn("cancelledTag = SelfUpdate.LatestTag;", method(self.frame, "static void CancelExe("))
        auto = method(self.frame, "static void AutoExe(")
        self.assertIn("SelfUpdate.LatestTag != cancelledTag", auto[auto.index("if (fresh"):])

    def test_quitting_cancels_the_download_and_waits_a_moment(self):
        quit = method(self.shell, "void Quit(")
        cancel = quit.index("Download.Cancel();")
        self.assertLess(quit.index("if (SelfUpdate.Busy)"), cancel)
        self.assertLess(cancel, quit.index("window.Close()"))
        wait = re.search(r"for \(int waited = 0; waited < (\d+) && SelfUpdate\.Busy; waited\+\+\) Thread\.Sleep\((\d+)\);", quit)
        self.assertIsNotNone(wait)
        self.assertLessEqual(int(wait.group(1)) * int(wait.group(2)), 5000)   # a moment, not the read timeout


@unittest.skipUnless(CSC.exists(), "needs the .NET Framework csc.exe that ships with Windows")
class DownloadProgress(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.dir = Path(cls.tmp.name)
        harness = cls.dir / "Harness.cs"
        harness.write_text(HARNESS, encoding="utf-8")
        cls.get = cls.dir / "get.exe"
        built = subprocess.run([str(CSC), "/nologo", "/target:exe", f"/out:{cls.get}", str(EXE / "Download.cs"), str(harness)],
                               capture_output=True, text=True)
        if built.returncode:
            raise AssertionError("Download.cs does not compile:\n" + built.stdout + built.stderr)
        cls.server = Server(("127.0.0.1", 0), Body)
        cls.server.release = threading.Event()
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.addClassCleanup(cls.server.release.set)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    def run_harness(self, *args, timeout=60):
        done = subprocess.run([str(self.get), *map(str, args)], capture_output=True, encoding="utf-8", timeout=timeout)
        self.assertIn(done.returncode, (0, 1), done.stdout + done.stderr)
        return done.returncode == 0, done.stdout.splitlines()

    def player(self):
        root = Path(tempfile.mkdtemp(dir=self.dir)) / "player"
        root.mkdir()
        return root

    def files(self, root):
        return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())

    def progress(self, lines):
        seen = []
        for line in lines:
            if line.startswith("progress "):
                _, done, total, megabytes = line.split(" ", 3)
                seen.append((int(done), int(total), megabytes))
        return seen

    def test_the_counted_bytes_rise_to_the_declared_size(self):
        root = self.player()
        ok, lines = self.run_harness("get", self.url + "/slow", root, len(BODY), DIGEST, 60000, 0)
        self.assertTrue(ok, lines)
        seen = self.progress(lines)
        self.assertTrue(all(total == len(BODY) for _, total, _ in seen), seen[:3])
        counts = [done for done, _, _ in seen]
        self.assertEqual(counts, sorted(counts))                          # never goes back
        self.assertGreaterEqual(len({c for c in counts if 0 < c < len(BODY)}), 5, counts)   # seen on the way
        self.assertEqual(counts[-1], len(BODY))
        self.assertEqual(seen[-1][2], "3 / 3 МБ")
        self.assertEqual(self.files(root), ["cache/exe-update.part"])
        self.assertEqual((root / "cache" / "exe-update.part").read_bytes(), BODY)

    def test_a_cancel_in_the_middle_stops_and_leaves_no_file(self):
        root = self.player()
        started = time.monotonic()
        ok, lines = self.run_harness("get", self.url + "/slow", root, len(BODY), DIGEST, 60000, MiB)
        self.assertFalse(ok)
        self.assertIn("загрузка отменена", lines[-1])
        last = self.progress(lines)[-1][0]
        self.assertGreaterEqual(last, MiB)
        self.assertLess(last, len(BODY))                                  # it stopped before the end
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(self.files(root), [])

    def test_a_server_that_goes_silent_fails_at_the_read_timeout(self):
        # SelfUpdate.Apply sets ReadWriteTimeout = 60000 (test_exe_download checks that); 2 s here keeps the test short.
        root = self.player()
        started = time.monotonic()
        ok, lines = self.run_harness("get", self.url + "/silent", root, len(BODY), DIGEST, 2000, 0, timeout=60)
        elapsed = time.monotonic() - started
        self.assertFalse(ok)
        self.assertEqual(self.progress(lines)[-1][0], MiB)
        self.assertLess(elapsed, 20)                                      # not the 300 s of the request timeout
        self.assertGreaterEqual(elapsed, 1.5)
        self.assertEqual(self.files(root), [])

    def test_the_megabytes_read_as_in_the_title_bar(self):
        self.assertEqual(self.run_harness("mb", 116 * MiB, 46 * MiB + 5)[1], ["46 / 116 МБ"])
        self.assertEqual(self.run_harness("mb", 116 * MiB - 100, 0)[1], ["0 / 116 МБ"])
        self.assertEqual(self.run_harness("mb", 0, 10)[1], [""])           # no size known: nothing to show


if __name__ == "__main__":
    unittest.main()
