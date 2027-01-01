"""The exe self-update shows how much it has downloaded and can be cancelled (issue #106).

What happened on 2026-12-14: an update of the exe downloaded slowly for minutes. The title bar said only "Обновляю exe…",
the menu had no way to stop it, and quitting the player in the middle left a partial file behind (issue #68 deals with
that file). Now the download is a read loop in Download.cs that counts the bytes ("46 / 116 МБ" in the tray), and
quitting the player cancels the download. A cancelled or stalled download leaves no file. Since #486 there is no pill
and no cancel item: updates install themselves.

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
#   get.exe again <url> <root> <size> <digest>
#       In one process: an update cancelled after its first 64 KiB, then a new one from <url>, as a listener who
#       cancels and then starts a new update. Prints "after cancel ..." and "new update ..." before the second.
#   get.exe endcancel <body file> <root> <size>
#       The bytes of <body file> arrive as the body, and the cancel comes in the read that finds its end: the moment
#       when only the check and the swap are left.
#   get.exe mb <size> <bytes>
#       Download.Begin(size), then <bytes> zero bytes through Receive (the check refuses them), then the megabytes.
HARNESS = r"""
using System;
using System.IO;
using System.Net;
using System.Threading;
namespace AdhdPlayer
{
    // A body that calls Download.Cancel in the read that finds its end, or after its first chunk.
    class Cancelling : MemoryStream
    {
        readonly bool atEnd;
        public Cancelling(byte[] sent, bool atEnd) : base(sent) { this.atEnd = atEnd; }
        public override int Read(byte[] buffer, int offset, int count)
        {
            int read = base.Read(buffer, offset, Math.Min(count, 65536));
            if (atEnd ? read == 0 : read > 0) Download.Cancel();
            return read;
        }
    }

    static class Harness
    {
        static string State() { return Download.Done + " " + Download.Total + " " + Download.Megabytes(); }
        static void Show() { Console.WriteLine("progress " + State()); }

        static void Get(string url, string root, long size, string digest, int timeout, long cancelAt)
        {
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
                var request = (HttpWebRequest)WebRequest.Create(url);
                request.Timeout = 30000;
                request.ReadWriteTimeout = timeout;
                using (var response = request.GetResponse())
                using (var body = response.GetResponseStream())
                    Download.Receive(body, Download.PartPath(root), size, digest);
            }
            finally
            {
                running = false;
                watcher.Join();
                Show();
            }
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
                    Get(args[1], args[2], long.Parse(args[3]), args[4], int.Parse(args[5]), long.Parse(args[6]));
                    return 0;
                }
                if (args[0] == "again")
                {
                    long size = long.Parse(args[3]);
                    Download.Begin(size);
                    try
                    {
                        Download.Receive(new Cancelling(new byte[size], false), Download.PartPath(args[2]), size, "");
                        Console.WriteLine("the first update was not cancelled");
                        return 1;
                    }
                    catch (IOException) { }
                    Console.WriteLine("after cancel " + State() + " " + Download.Cancelled);
                    Download.Begin(size);
                    Console.WriteLine("new update " + State() + " " + Download.Cancelled);
                    Get(args[1], args[2], size, args[4], 60000, 0);
                    return 0;
                }
                if (args[0] == "endcancel")
                {
                    long size = long.Parse(args[3]);
                    Download.Begin(size);
                    Download.Receive(new Cancelling(File.ReadAllBytes(args[1]), true), Download.PartPath(args[2]), size, "");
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
                self.server.sent = 0
                for start in range(0, len(BODY), 64 * 1024):
                    self.wfile.write(BODY[start:start + 64 * 1024])
                    self.wfile.flush()
                    self.server.sent = start + 64 * 1024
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

    def test_each_update_starts_from_zero_without_an_old_cancel_or_error(self):
        apply = method(self.update, "public static bool Apply(")
        begin = apply.index("Download.Begin(assetSize);")
        self.assertLess(begin, apply.index("Request(assetUrl"))
        self.assertLess(apply.index("Busy = true;"), begin)
        self.assertIn('Error = "";', apply[apply.index("Busy = true;"):begin])   # not "отменено" from the last one
        # DownloadProgress.test_a_new_update_after_a_cancel_starts_from_zero runs Begin itself.

    def test_a_cancel_stops_the_swap_and_aborts_the_waiting_request(self):
        apply = method(self.update, "public static bool Apply(")
        swap = apply.index("File.Move(exe, old)")
        last = apply.rindex("if (Download.Cancelled) throw new IOException(", 0, swap)
        self.assertLess(apply.index("Download.Receive(body, part, assetSize, assetDigest);"), last)
        self.assertNotIn("Download.", apply[last:swap].split("\n", 1)[1])   # nothing between the last check and the swap
        for request in ("first", "second"):
            set_at = apply.index(f"pending = {request};")
            self.assertLess(set_at, apply.index(f"{request}.GetResponse()"))
            self.assertIn("if (Download.Cancelled) throw", apply[set_at:apply.index(f"{request}.GetResponse()")])
        cancel = method(self.update, "public static void Cancel(")
        self.assertLess(cancel.index("Download.Cancel();"), cancel.index("request.Abort();"))
        self.assertIn("finally { pending = null; Busy = false; Interlocked.Exchange(ref claim, 0); }", apply)
        # One download at a time, also when the menu's button and a quiet download start together (#485): they share
        # the part file.
        self.assertIn("if (!Available || Interlocked.CompareExchange(ref claim, 1, 0) != 0) return false;", apply)
        self.assertIn('Download.Cancelled ? "обновление exe отменено"', apply)

    def test_the_title_bar_has_no_update_pill(self):
        """#486: updates install themselves and live only in the tray, so the window's title bar draws no update pill and
        opens no update menu."""
        bar = self.frame[self.frame.index("class TitleBar"):]
        for gone in ("Pill", "ShowUpdateMenu", "Updates.", "SelfUpdate."):
            self.assertNotIn(gone, bar)
        # With «Агрессивные обновления» a swap downloads while it plays: the tray's tooltip shows the megabytes, refreshed
        # once a second while it runs, and the timer ends with the update. A quiet download shows nothing.
        apply = method(self.frame, "static void ApplyExe(")
        self.assertIn("new System.Threading.Timer(delegate { Later(Raise); }, null, 1000, 1000)", apply)
        self.assertIn("finally { ticks.Dispose(); }", apply)
        tip = method(self.shell, "void UpdateTrayText(")
        shown = tip.index("if (SelfUpdate.Busy && !SelfUpdate.Quiet)")
        self.assertIn("Download.Megabytes()", tip[shown:shown + 200])

    def test_the_menu_holds_only_the_versions_and_the_aggressive_box(self):
        """#486: nothing in the tray's «Обновления» is a button: no check, update, exe update or cancel, and of the
        settings only «Агрессивные обновления». What runs and what is under way stays, as lines that do nothing."""
        fill = method(self.frame, "public static void Fill(")
        self.assertNotIn(".Click", fill)
        self.assertEqual(fill.count("AddSetting("), 1)
        for gone in ("Обновить", "Отменить", "Проверить", "CheckNow", "ApplyExe", "SignIn", '"auto_web");', '"auto_core");', "auto_exe"):
            self.assertNotIn(gone, fill)
        self.assertIn("items.Add(text).Enabled = false;", fill)
        self.assertIn('info("exe: " + SelfUpdate.Current);', fill)
        busy = fill.index("if (SelfUpdate.Busy && !Download.Cancelled)")
        self.assertIn("Download.Megabytes()", fill[busy:busy + 200])
        # The tray's entry carries no news of an update, and its GitHub sign-in is the only one.
        self.assertIn('new ToolStripMenuItem("Обновления");', self.shell)
        self.assertIn("Updates.Fill(updates.DropDownItems);", self.shell)
        self.assertNotIn("GitHub", fill)
        self.assertNotIn("CancelExe", self.frame)
        self.assertNotIn("ExeNews", self.frame + self.shell)
        # A settings file from before #486 can hold auto_web or auto_core off, which nothing in the menu turns on: the
        # pending update then says it waits for the box instead of promising to install itself.
        pending = fill[fill.index('else if (Feed.Number("behind") > 0)'):]
        pending = pending[:pending.index("}")]
        self.assertIn('(Feed.Text("restart") == "True" ? Feed.Text("waiting") == "True" || Feed.Setting("auto_core") '
                      ': Feed.Setting("auto_web"))', " ".join(pending.split()))
        self.assertIn('Feed.Setting("aggressive") ||', pending)
        self.assertIn("«Агрессивными обновлениями»", pending)
        # With no worker the box is shown but cannot be clicked.
        self.assertIn("if (Feed.State == null) items[items.Count - 1].Enabled = false;", fill[fill.index("AddSetting("):])

    def test_no_update_button_anywhere_in_the_exe(self):
        """#486: nothing the listener clicks starts, checks or cancels an update: not in the tray, not in the window.
        Only the automatic path swaps the exe, and a check follows a GitHub sign-in or sign-out."""
        sources = {p.name: code(p.read_text(encoding="utf-8")) for p in EXE.glob("*.cs")}
        callers = [name for name, text in sources.items() if "ApplyExe(" in text]
        self.assertEqual(callers, ["Frame.cs"])
        self.assertEqual(sources["Frame.cs"].count("ApplyExe("), 2)   # its definition and AutoExe
        self.assertIn("static void ApplyExe(", sources["Frame.cs"])
        self.assertNotIn("public static void ApplyExe(", sources["Frame.cs"])
        # The calls a button would make, each only where the automatic path or the sign-in makes it.
        every = "".join(sources.values())
        for call, where in (("SelfUpdate.Apply(", "static void ApplyExe("), ("SelfUpdate.Stage(", "static void StageExe("),
                            ('\\"action\\":\\"check\\"', "public static void CheckNow(")):
            self.assertEqual(every.count(call), 1, call)
            self.assertIn(call, method(self.frame, where))
        self.assertIn("if (now) ApplyExe();", method(self.frame, "static void AutoExe("))
        for name, text in sources.items():
            self.assertNotIn('\\"action\\":\\"apply\\"', text, name)
            if name != "Shell.cs":
                self.assertNotIn("SelfUpdate.Cancel();", text, name)
        # Cancel only when the player quits.
        self.assertEqual(sources["Shell.cs"].count("SelfUpdate.Cancel();"), 1)
        self.assertIn("SelfUpdate.Cancel();", method(self.shell, "void Quit("))
        for text in (sources["Frame.cs"], sources["Shell.cs"]):
            for m in re.finditer(r"CheckNow\(\)", text):
                around = text[max(0, m.start() - 120):m.end()]
                self.assertTrue("GitHubLogin.SignOut();" in around or "new GitHubLoginForm(" in around
                                or "public static void CheckNow(" in around, around)

    def test_only_the_aggressive_box_decides_when_the_exe_swaps(self):
        """#486: the old auto_exe switch (a swap at a track change, which reopened the window) and a cancelled release
        no longer hold an exe back: without the box it downloads quietly for the next quit or start (#485)."""
        auto = method(self.frame, "static void AutoExe(")
        condition = code(auto[auto.index("bool now ="):auto.index("ApplyExe();", auto.index("bool now ="))])
        self.assertEqual(" ".join(condition.split()),
                         'bool now = Feed.Setting("aggressive"); '
                         "bool failedLately = SelfUpdate.LatestTag == failedTag && DateTime.UtcNow - failedAt < FailedWait; "
                         "if (failedLately || !SelfUpdate.Available || SelfUpdate.Busy) return; if (now)")
        self.assertNotIn("auto_exe", code(self.frame))
        self.assertNotIn("cancelledTag", self.frame)
        # An older exe's cancel file would mean nothing now: Start removes it.
        self.assertIn("if (File.Exists(CancelledFile)) File.Delete(CancelledFile);", method(self.frame, "public static void Start("))
        self.assertIn('"exe-cancelled.txt"', self.frame)

    def test_without_aggressive_updates_the_exe_is_downloaded_quietly_and_swapped_at_quit_or_start(self):
        """#485: with the box off the listener never thinks about the exe: a new release is downloaded and checked while
        the player runs, and takes the exe's place when the listener quits or, after a shutdown, at the next start
        before anything opens. The music is never cut for it."""
        auto = method(self.frame, "static void AutoExe(")
        self.assertIn("if (now) ApplyExe();", auto)
        self.assertIn("else if (SelfUpdate.Staged != SelfUpdate.LatestTag) StageExe();", auto)   # once per release
        stage = method(self.frame, "static void StageExe(")
        self.assertIn("SelfUpdate.Stage();", stage)
        self.assertNotIn("Apply(", stage)
        self.assertLess(stage.index("Later(delegate"), stage.index("failedTag = tag;"))   # a failure waits too
        # Stage is Apply without a quit: the same checked download, kept instead of swapped, with nothing in between.
        self.assertIn("public static bool Stage() { return Apply(null); }", self.update)
        apply = method(self.update, "public static bool Apply(")
        keep = apply.index("if (quit == null) return Keep(part);")
        self.assertLess(apply.rindex("if (Download.Cancelled) throw", 0, keep), keep)
        self.assertLess(keep, apply.index("File.Move(exe, old)"))
        self.assertLess(apply.index("replaced = true;"), apply.index("quit();"))
        kept = method(self.update, "static bool Keep(")
        self.assertLess(kept.index("File.Move(part, staged);"), kept.index("File.WriteAllText(StagedNote"))
        self.assertIn("Staged = LatestTag;", kept)
        self.assertNotIn(".exe", method(self.update, "static string StagedPath"))   # not under an exe name
        # The swap checks the file again against its note and takes only a newer release.
        swap = method(self.update, "public static bool SwapStaged(")
        self.assertIn("if (Busy || replaced) return false;", swap)
        check = swap.index("Download.Mismatch(staged, size, lines[2].Trim()) != null")
        self.assertIn("tag == Current", swap[:check])
        self.assertIn("published.ToUniversalTime() <= Built()", swap[:check])
        self.assertLess(check, swap.index("File.Move(exe, old);"))
        self.assertNotIn("File.Move(", swap[:check])
        self.assertLess(swap.index("catch { File.Move(old, exe); throw; }"), swap.index("if (restart)"))
        self.assertIn("File.Move(exe, staged);", swap[swap.index("if (restart)"):])   # a new exe that does not start
        self.assertLess(swap.index("replaced = true;"), swap.index("File.Delete(note);"))
        # When the listener quits: after a download in progress was stopped, before the window and tray go.
        quit = method(self.shell, "void Quit(")
        self.assertLess(quit.index("SelfUpdate.Cancel();"), quit.index("SelfUpdate.SwapStaged(false);"))
        self.assertLess(quit.index("SelfUpdate.SwapStaged(false);"), quit.index("Context.ExitThread();"))
        # At start, in the instance that owns the mutex, before anything is unpacked or opened; not for CI's runs.
        main = method(self.shell, "static int Main(")
        start = main.index("SelfUpdate.SwapStaged(true)")
        self.assertLess(main.index('if (!owner && !Has(args, "--extract-only"))'), start)
        self.assertLess(start, main.index('Unpack.IfNeeded(Path.Combine(Home, "player"));'))
        for ci in ("--extract-only", "--prepare", "--no-window"):
            self.assertIn(f'!Has(args, "{ci}")', main[main.rindex("if (", 0, start):start])
        self.assertIn("return 0;", main[start:start + 60])
        fill = method(self.frame, "public static void Fill(")
        staged = fill.index("SelfUpdate.Staged == SelfUpdate.LatestTag")
        self.assertIn('info("Новый exe скачан: встанет при выходе или при следующем запуске");', fill[staged:])
        self.assertIn("SelfUpdate.ReadStaged();", method(self.frame, "public static void Start("))   # not downloaded twice

    def test_a_quiet_exe_update_keeps_the_tray_quiet(self):
        """#485, #486: a quiet download and a staged release are not news: the tray's tooltip says nothing of them."""
        apply = method(self.update, "public static bool Apply(")
        self.assertLess(apply.index("Quiet = quit == null;"), apply.index("Busy = true;"))
        tip = method(self.shell, "void UpdateTrayText(")
        self.assertNotIn("Есть обновление", tip)
        self.assertNotIn("behind", tip)
        self.assertNotIn("SelfUpdate.Available", self.shell)
        self.assertEqual(tip.count("SelfUpdate.Busy"), 1)
        self.assertIn("SelfUpdate.Busy && !SelfUpdate.Quiet", tip)

    def test_the_new_exe_gets_this_start_s_arguments(self):
        """#485: after a swap at start the autostart's --background keeps the window closed and --root its folder; after
        a swap from the running window the new one opens it."""
        main = method(self.shell, "static int Main(")
        self.assertLess(main.index("SelfUpdate.Forward = SelfUpdate.Quoted(args);"), main.index("SelfUpdate.SwapStaged(true)"))
        swap = method(self.update, "public static bool SwapStaged(")
        self.assertIn('new ProcessStartInfo(exe, "--replace" + Forward)', swap)
        apply = method(self.update, "public static bool Apply(")
        self.assertIn('string again = Forward.Replace(" \\"--background\\"", "");', apply)
        self.assertIn('new ProcessStartInfo(exe, "--replace" + again)', apply)
        quoted = method(self.update, "public static string Quoted(")
        self.assertIn('if (arg == "--replace") continue;', quoted)

    def test_aggressive_updates_ask_releases_every_minute_and_show_in_the_menu(self):
        """#444: the tray checkbox, the versions above the settings, and Releases asked once a minute while it is on."""
        fill = method(self.frame, "public static void Fill(")
        self.assertIn('AddSetting(items, "Агрессивные обновления (сразу, даже посреди трека)", "aggressive");', fill)
        self.assertLess(fill.index('info("Интерфейс: " + VersionText(versions, "page"));'),
                        fill.index('info("Воркер: " + VersionText(versions, "worker"));'))
        self.assertLess(fill.index("VersionText(versions"), fill.index("AddSetting("))
        often = method(self.frame, "static void CheckExeOften(")
        self.assertIn('Feed.Setting("aggressive")', often)
        self.assertIn("TimeSpan.FromSeconds(60)", often)
        self.assertIn("CheckExeOften();", method(self.frame, "public static void Start("))
        check = method(self.frame, "static void CheckExe(")
        self.assertLess(check.index("SelfUpdate.Check();"), check.index("AutoExe();"))   # a release found swaps at once
        # One ask at a time, and none while a download runs (it is checked against the answer's size and digest).
        self.assertIn("if (SelfUpdate.Busy || Interlocked.CompareExchange(ref exeChecking, 1, 0) != 0) return;", check)
        self.assertIn("Interlocked.Exchange(ref exeChecking, 0);", check)

    def test_a_failed_automatic_swap_waits_before_it_is_tried_again(self):
        """#444: with aggressive updates a failed swap (a download that does not match, a locked old exe) is not
        downloaded again every 10 s, and a cancel (quitting mid-download) is no failure."""
        self.assertIn("static readonly TimeSpan FailedWait = TimeSpan.FromMinutes(10);", self.frame)
        apply = method(self.frame, "static void ApplyExe(")
        self.assertIn("string tag = SelfUpdate.LatestTag;", apply)
        self.assertIn('bool failed = !ok && !Download.Cancelled && SelfUpdate.Error != "";', apply)
        self.assertIn("if (failed) { failedTag = tag; failedAt = DateTime.UtcNow; }", apply)
        self.assertLess(apply.index("Later(delegate"), apply.index("failedTag = tag;"))   # written on the UI thread
        self.assertNotIn("failedLately", apply)
        self.assertNotIn("failedLately", method(self.frame, "public static void Fill("))
        self.assertIn("!SelfUpdate.Busy", method(self.frame, "static void CheckExeOften("))
        self.assertIn("if (SelfUpdate.Busy) { Raise(); return; }", method(self.frame, "public static void CheckNow("))
        self.assertIn("at < 253402300799", method(self.frame, "static string VersionText("))
        self.assertIn('State.TryGetValue("versions", out v)', method(self.frame, "public Dictionary<string, object> Versions("))

    def test_quitting_cancels_the_download_and_waits_a_moment(self):
        quit = method(self.shell, "void Quit(")
        cancel = quit.index("SelfUpdate.Cancel();")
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
        time.sleep(0.3)
        self.assertLess(self.server.sent, 2 * MiB, 'the transfer itself stopped, the rest was not read and dropped')

    def test_a_cancel_when_the_body_has_all_arrived_leaves_no_file(self):
        # The moment before the check and the swap: the cancel must still win (a listener who quit then would
        # otherwise see the new exe open its window).
        root = self.player()
        body = self.dir / "body.bin"
        body.write_bytes(BODY[:MiB])
        ok, lines = self.run_harness("endcancel", body, root, MiB)
        self.assertFalse(ok)
        self.assertIn("загрузка отменена", lines[-1])
        self.assertEqual(self.files(root), [])

    def test_a_new_update_after_a_cancel_starts_from_zero(self):
        root = self.player()
        ok, lines = self.run_harness("again", self.url + "/slow", root, len(BODY), DIGEST)
        self.assertTrue(ok, lines)
        after = next(line for line in lines if line.startswith("after cancel "))
        done, total = map(int, after.split()[2:4])
        self.assertGreater(done, 0)
        self.assertTrue(after.endswith(" True"), after)
        self.assertEqual(lines[lines.index(after) + 1], f"new update 0 {len(BODY)} 0 / 3 МБ False")
        self.assertEqual(self.progress(lines)[-1][0], len(BODY))
        self.assertEqual((root / "cache" / "exe-update.part").read_bytes(), BODY)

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
        self.assertEqual(self.run_harness("mb", 116 * MiB, int(46.9 * MiB))[1], ["46 / 116 МБ"])   # down, not to 47
        self.assertEqual(self.run_harness("mb", int(115.1 * MiB), 0)[1], ["0 / 116 МБ"])          # the size up
        self.assertEqual(self.run_harness("mb", 116 * MiB, 116 * MiB - 1)[1], ["115 / 116 МБ"])   # not "done" early
        self.assertEqual(self.run_harness("mb", 0, 10)[1], [""])           # no size known: nothing to show


if __name__ == "__main__":
    unittest.main()
