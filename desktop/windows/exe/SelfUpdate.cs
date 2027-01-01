// The exe updates itself from GitHub Releases (the shell: window, tray, frame, bundled runtimes). The player's own
// files (Python, the page) update separately from main through updates.py; this is only for the exe.
//
// CI publishes a release "exe-<commit>" with ADHDPlayer.exe whenever the shell on main differs from the newest such
// release (.github/workflows/windows-exe.yml); a release under any other name is not taken. The repository is
// private: the same read-only token as the file updates is used (github-token.txt beside the exe, or
// player\state\github-token.txt).
//
// Swapping: the new exe is downloaded into the player folder as cache\exe-update.part (never under an exe name and not
// beside the running exe: a download that was cut off must not look like the program) and checked against the release
// asset's size and SHA-256 (Download.cs; a short or different file is deleted and nothing is swapped). Then the running
// exe is renamed to ADHDPlayer.old.exe (Windows allows renaming a running exe), the checked file takes its name and
// starts with --replace, which waits for this one to exit. If the new exe does not start, the running one gets its
// name back. The worker keeps running; only the window reopens (a short pause in the music, so automatic swaps happen
// right after a track ends).
//
// Quietly (#485): without «Агрессивные обновления» a new release is only downloaded and checked while the player runs
// (Stage: Apply with no quit), and kept as cache\exe-staged.bin with a note of its tag, size, digest and publish time.
// It takes the exe's place when the listener quits (the next start is the new exe) or, if the player was not quit (a
// shutdown), at the next start before the window opens. So the music is never cut for it, and the player starts updated.
//
// C# 5 only.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace AdhdPlayer
{
    static class SelfUpdate
    {
        const string Api = "https://api.github.com/repos/bezvozni/adhd-player/releases/latest";
        public static string LatestTag = "";      // "exe-<commit>" of the newest release, "" when unknown
        static string assetUrl = "";
        static long assetSize;                    // bytes of the release asset, as the releases API reports it
        static string assetDigest = "";           // its "sha256:<hex>", "" when the release has none
        public static string Error = "";
        public static volatile bool Busy;
        static volatile HttpWebRequest pending;   // the request Apply waits on, for Cancel to abort
        public static volatile string Staged = "";  // the release downloaded, checked and waiting for a quit or a start
        static volatile bool replaced;            // this exe's file has been swapped: no second swap over it
        public static volatile bool Quiet;        // the download under way is a Stage: the window says nothing of it
        static int claim;                         // 1 while a download owns the part file (Interlocked)
        public static string Forward = "";        // this start's arguments (quoted, without --replace) for the new exe

        public static string Current { get { return "exe-" + Unpack.Id().Split('-')[0]; } }

        static DateTime latestPublished = DateTime.MinValue;

        // A different release that was published after this exe was built (an older release never counts as new).
        public static bool Available { get { return LatestTag != "" && LatestTag != Current && latestPublished > Built(); } }

        static DateTime Built()
        {
            try
            {
                using (Stream raw = System.Reflection.Assembly.GetExecutingAssembly().GetManifestResourceStream("AdhdPlayer.build-time.txt"))
                using (var reader = new StreamReader(raw))
                    return DateTime.Parse(reader.ReadToEnd().Trim(), System.Globalization.CultureInfo.InvariantCulture,
                                          System.Globalization.DateTimeStyles.AdjustToUniversal | System.Globalization.DateTimeStyles.AssumeUniversal);
            }
            catch (Exception) { return DateTime.MinValue; }
        }

        static string Token()
        {
            foreach (var file in new[] { Path.Combine(Program.Home, "github-token.txt"),
                                         Path.Combine(Path.Combine(Program.Root, "state"), "github-token.txt") })
                if (File.Exists(file))
                {
                    string token = File.ReadAllText(file).Trim().TrimStart('\uFEFF');
                    if (token != "") return token;
                }
            return null;
        }

        static HttpWebRequest Request(string url, string token, string accept)
        {
            ServicePointManager.SecurityProtocol |= (SecurityProtocolType)3072;   // TLS 1.2
            var request = (HttpWebRequest)WebRequest.Create(url);
            request.UserAgent = "adhd-player-exe";
            request.Accept = accept;
            request.Timeout = 30000;
            if (token != null) request.Headers["Authorization"] = "Bearer " + token;
            return request;
        }

        // Ask GitHub for the newest exe release. Off the UI thread.
        public static void Check()
        {
            string token = Token();
            if (token == null) { Error = "нет входа в GitHub"; return; }
            try
            {
                string text;
                using (var response = Request(Api, token, "application/vnd.github+json").GetResponse())
                using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
                    text = reader.ReadToEnd();
                var release = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(text);
                string tag = Convert.ToString(release["tag_name"]);
                string url = "", digest = "";
                long size = 0;
                foreach (var item in (System.Collections.IEnumerable)release["assets"])
                {
                    var asset = item as Dictionary<string, object>;
                    if (asset == null || Convert.ToString(asset["name"]) != "ADHDPlayer.exe") continue;
                    url = Convert.ToString(asset["url"]);
                    object value;
                    if (asset.TryGetValue("size", out value) && value != null) size = Convert.ToInt64(value);
                    if (asset.TryGetValue("digest", out value) && value != null) digest = Convert.ToString(value);
                }
                // Only a release named like Current ("exe-" and 12 hex digits of a commit) is a shell build. Any other
                // name (a tag exe-v*) never equals Current, so that release would be offered again after it was installed.
                if (!System.Text.RegularExpressions.Regex.IsMatch(tag, "^exe-[0-9a-f]{12}$")) { Error = "релиз " + tag + " не для обновления exe"; return; }
                if (url == "") { Error = "в релизе нет exe"; return; }
                LatestTag = tag;
                assetUrl = url;
                assetSize = size;
                assetDigest = digest;
                latestPublished = DateTime.Parse(Convert.ToString(release["published_at"]), System.Globalization.CultureInfo.InvariantCulture,
                                                 System.Globalization.DateTimeStyles.AdjustToUniversal | System.Globalization.DateTimeStyles.AssumeUniversal);
                Error = "";
            }
            catch (WebException ex)
            {
                var response = ex.Response as HttpWebResponse;
                Error = response != null && (int)response.StatusCode == 404 ? "релизов exe ещё нет" : "GitHub: " + ex.Message;
            }
            catch (Exception ex) { Error = ex.Message; }
        }

        // Download and keep the new exe for the next quit or start (#485), without touching the running one.
        public static bool Stage() { return Apply(null); }

        // Download, swap and restart; with no quit (Stage) only download and keep. Returns false (and sets Error) when it
        // could not; the running exe is untouched then.
        public static bool Apply(Action quit)
        {
            if (!Available || Interlocked.CompareExchange(ref claim, 1, 0) != 0) return false;   // one download at a time
            Quiet = quit == null;   // before Busy: a paint in between must not take a manual download for a quiet one
            Busy = true;
            Error = "";                  // the menu shows this download, not why the last one ended
            Download.Begin(assetSize);   // the progress the title bar shows, and no cancel left from an earlier update
            string exe = Program.Exe;
            string part = Download.PartPath(Program.Root);
            string old = Path.Combine(Program.Home, "ADHDPlayer.old.exe");
            try
            {
                string token = Token();
                // The asset URL answers with a redirect to a signed download link that must not get the token.
                var first = Request(assetUrl, token, "application/octet-stream");
                first.AllowAutoRedirect = false;
                pending = first;
                if (Download.Cancelled) throw new IOException("загрузка отменена");
                string location;
                using (var response = (HttpWebResponse)first.GetResponse())
                    location = response.Headers["Location"];
                if (string.IsNullOrEmpty(location)) throw new IOException("no download link");
                var second = Request(location, null, "application/octet-stream");
                second.Timeout = 300000;
                second.ReadWriteTimeout = 60000;   // a download that stalls fails in a minute (five by default)
                pending = second;
                if (Download.Cancelled) throw new IOException("загрузка отменена");
                // Nothing is swapped unless the file is exactly the release asset (a download can end early without an
                // error): Receive deletes anything else and throws.
                using (var response = second.GetResponse())
                using (var body = response.GetResponseStream())
                    Download.Receive(body, part, assetSize, assetDigest);
                pending = null;
                // The last moment a cancel can stop it: after this the exe is swapped and the new one starts.
                if (Download.Cancelled) throw new IOException("загрузка отменена");
                if (quit == null) return Keep(part);
                if (File.Exists(old)) File.Delete(old);
                File.Move(exe, old);
                try { File.Move(part, exe); }
                catch { File.Move(old, exe); throw; }
                Program.Log("self-update: " + Current + " -> " + LatestTag);
                // The listener may be looking at the window now: the new one opens it, whatever this start said.
                string again = Forward.Replace(" \"--background\"", "");
                try { Process.Start(new ProcessStartInfo(exe, "--replace" + again) { UseShellExecute = false, WorkingDirectory = Program.Home }); }
                catch
                {
                    // The new exe did not start: this one keeps running under its own name.
                    File.Move(exe, part);
                    File.Move(old, exe);
                    throw;
                }
                replaced = true;
                quit();
                return true;
            }
            catch (Exception ex)
            {
                Error = Download.Cancelled ? "обновление exe отменено" : "обновление exe: " + ex.Message;
                Program.Log("self-update failed: " + ex);
                try { if (File.Exists(part)) File.Delete(part); } catch (IOException) { }
                return false;
            }
            finally { pending = null; Busy = false; Interlocked.Exchange(ref claim, 0); }
        }

        // From the update menu and when the player quits: the download stops now, also while a request waits for an
        // answer or for the next bytes (abort makes it throw at once). Apply's catch deletes the part file.
        public static void Cancel()
        {
            Download.Cancel();
            var request = pending;
            if (request != null)
            {
                try { request.Abort(); }
                catch (Exception) { }
            }
        }

        static string StagedPath { get { return Path.Combine(Path.Combine(Program.Root, "cache"), "exe-staged.bin"); } }
        static string StagedNote { get { return Path.Combine(Path.Combine(Program.Root, "cache"), "exe-staged.txt"); } }

        // The checked download becomes the staged exe; its note says which release it is and how to check it again.
        static bool Keep(string part)
        {
            string staged = StagedPath;
            if (File.Exists(StagedNote)) File.Delete(StagedNote);
            if (File.Exists(staged)) File.Delete(staged);
            File.Move(part, staged);
            File.WriteAllText(StagedNote, LatestTag + "\n" + assetSize + "\n" + assetDigest + "\n" +
                              latestPublished.ToString("o", System.Globalization.CultureInfo.InvariantCulture));
            Staged = LatestTag;
            Program.Log("self-update: " + LatestTag + " staged for the next quit or start");
            return true;
        }

        // When the listener quits (restart false: the next start is the new exe) and at start before the window opens
        // (restart true: the new exe starts and this one exits). Only a staged file that is still exactly its release,
        // published after this exe was built, takes the exe's place; any other is deleted. Never throws.
        public static bool SwapStaged(bool restart)
        {
            if (Busy || replaced) return false;
            string staged = StagedPath, note = StagedNote;
            string exe = Program.Exe, old = Path.Combine(Program.Home, "ADHDPlayer.old.exe");
            try
            {
                if (!File.Exists(staged) || !File.Exists(note)) { Forget(); return false; }
                string[] lines = File.ReadAllLines(note);
                string tag = lines.Length > 0 ? lines[0].Trim() : "";
                long size;
                DateTime published;
                if (lines.Length < 4 || tag == Current || !System.Text.RegularExpressions.Regex.IsMatch(tag, "^exe-[0-9a-f]{12}$") ||
                    !long.TryParse(lines[1].Trim(), out size) ||
                    !DateTime.TryParse(lines[3].Trim(), System.Globalization.CultureInfo.InvariantCulture,
                                       System.Globalization.DateTimeStyles.RoundtripKind, out published) ||
                    published.ToUniversalTime() <= Built() || Download.Mismatch(staged, size, lines[2].Trim()) != null)
                { Forget(); return false; }
                if (File.Exists(old)) File.Delete(old);   // a file still held (an exe that just exited) waits for the next try
                File.Move(exe, old);
                try { File.Move(staged, exe); }
                catch { File.Move(old, exe); throw; }
                if (restart)
                {
                    // With this start's arguments: the autostart's --background keeps the window closed, --root its folder.
                    try { Process.Start(new ProcessStartInfo(exe, "--replace" + Forward) { UseShellExecute = false, WorkingDirectory = Program.Home }); }
                    catch
                    {
                        File.Move(exe, staged);   // the new exe did not start: this one keeps its name, the staged one waits
                        File.Move(old, exe);
                        throw;
                    }
                }
                replaced = true;   // from here the swap has happened, whatever the note's removal does
                Staged = "";
                Program.Log("self-update at " + (restart ? "start" : "quit") + ": " + Current + " -> " + tag);
                try { File.Delete(note); }
                catch (Exception) { }   // a note left behind names the running exe's release: the next start forgets it
                return true;
            }
            catch (Exception ex)
            {
                Program.Log("self-update of the staged exe failed: " + ex);
                return false;
            }
        }

        // At start of the window: a release staged in an earlier run (its swap failed, say) is not downloaded again.
        public static void ReadStaged()
        {
            try
            {
                if (File.Exists(StagedPath) && File.Exists(StagedNote))
                {
                    string[] lines = File.ReadAllLines(StagedNote);
                    if (lines.Length > 0) Staged = lines[0].Trim();
                }
            }
            catch (Exception) { }
        }

        // The arguments a new exe started by a swap gets (after --replace): each one quoted, --replace itself left out.
        public static string Quoted(string[] args)
        {
            var text = new StringBuilder();
            foreach (string arg in args)
            {
                if (arg == "--replace") continue;
                string one = arg.Replace("\"", "\\\"");
                if (one.EndsWith("\\")) one += "\\";   // a closing quote after a backslash would be taken as text
                text.Append(" \"").Append(one).Append("\"");
            }
            return text.ToString();
        }

        static void Forget()
        {
            foreach (string file in new[] { StagedNote, StagedPath })
            {
                try { if (File.Exists(file)) File.Delete(file); }
                catch (Exception) { }
            }
            Staged = "";
        }

        // At start, in the instance that owns the shell's mutex. An interrupted download leaves a partial file: remove it
        // (first, long before this instance can start a download of its own). A previous swap leaves the old exe behind;
        // it is free to delete once that process has exited.
        public static void CleanUp()
        {
            Download.Tidy(Program.Home, Program.Root);
            string old = Path.Combine(Program.Home, "ADHDPlayer.old.exe");
            for (int i = 0; i < 20 && File.Exists(old); i++)
            {
                try { File.Delete(old); }
                catch (Exception) { Thread.Sleep(500); }
            }
        }
    }
}
