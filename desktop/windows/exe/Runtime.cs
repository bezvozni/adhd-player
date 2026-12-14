// The exe carries no Python (docs/adr/0005). Before the worker starts, PythonRuntime.Ensure() makes sure that
// player\runtime\python holds the Python and the packages named in desktop\windows\runtime-lock.json:
//
//   - nothing there (a first launch): the official embeddable Python is downloaded from python.org, checked against
//     the lock's SHA-256 and unpacked. Then desktop\windows\runtime_packages.py, run by that Python, downloads the
//     packages from PyPI, each checked against its SHA-256. All of it is made in player\runtime\python.partial and
//     renamed at the end, so a half-made runtime is never used and an interrupted start begins again;
//   - a Python is there (it came inside an older exe, or an update changed the lock): only runtime_packages.py
//     runs and downloads only what is missing. A player that has everything downloads nothing;
//   - the marker player\runtime\python\.runtime-lock equals the lock's SHA-256: nothing runs at all.
//
// PythonRuntime.Step says what is happening, for the window (Shell.OpenPage).
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;

namespace AdhdPlayer
{
    static class PythonRuntime
    {
        public static volatile string Step = "";      // what is happening now; "" when nothing is
        public static volatile string Failure = "";   // why the last Ensure() could not finish; "" when it did
        public static event Action Changed;
        static readonly object gate = new object();

        static string Folder { get { return Path.Combine(Program.Runtime, "python"); } }
        static string Source { get { return Path.Combine(Path.Combine(Program.Root, "desktop"), "windows"); } }
        static string LockFile { get { return Path.Combine(Source, "runtime-lock.json"); } }

        public static bool Present { get { return File.Exists(Path.Combine(Folder, "python.exe")); } }

        // True when the worker can be started. With a Python that is already there a failed package update is
        // logged and the old packages are used; the next start tries again.
        public static bool Ensure()
        {
            string chosen = Environment.GetEnvironmentVariable("MUSIC_PYTHON");
            if (!string.IsNullOrEmpty(chosen) && File.Exists(chosen)) return true;
            lock (gate)
            {
                try
                {
                    if (!File.Exists(LockFile))   // --root on a player source from before the lock existed
                    {
                        if (Present) return true;
                        throw new FileNotFoundException("no " + LockFile);
                    }
                    string marker = Path.Combine(Folder, ".runtime-lock");
                    if (Present && File.Exists(marker) && File.ReadAllText(marker).Trim() == Sha256(LockFile))
                    {
                        Failure = "";
                        return true;
                    }
                    if (Present) Packages(Folder);
                    else Install();
                    Failure = "";
                    return true;
                }
                catch (Exception ex)
                {
                    Failure = ex.Message;
                    Program.Log("runtime: " + ex);
                    return Present;
                }
                finally { Say(""); }
            }
        }

        static void Install()
        {
            var all = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(LockFile, Encoding.UTF8));
            var python = (Dictionary<string, object>)all["python"];
            string url = Convert.ToString(python["url"]), version = Convert.ToString(python["version"]);
            if (!url.StartsWith("https://www.python.org/", StringComparison.Ordinal))
                throw new InvalidDataException("Python comes only from python.org");
            string partial = Folder + ".partial";
            if (Directory.Exists(partial)) Directory.Delete(partial, true);   // what an interrupted start left
            Directory.CreateDirectory(Program.Runtime);
            string zip = Path.Combine(Program.Runtime, "python.zip.part");
            Program.Log("runtime: no Python in " + Folder + "; downloading " + url);
            Download(url, zip, Convert.ToInt64(python["size"]), "Скачиваю Python " + version + " с python.org");
            if (!string.Equals(Sha256(zip), Convert.ToString(python["sha256"]), StringComparison.OrdinalIgnoreCase))
            {
                File.Delete(zip);
                throw new InvalidDataException("the downloaded Python is not the file named in runtime-lock.json");
            }
            Say("Распаковываю Python " + version + "…");
            ZipFile.ExtractToDirectory(zip, partial);
            File.Delete(zip);
            // The embedded interpreter sees only what this file lists; ..\.. is the player folder, so `import music`
            // works from any script.
            string[] paths = Directory.GetFiles(partial, "python3*._pth");
            if (paths.Length != 1) throw new InvalidDataException("the download is not an embeddable Python");
            File.WriteAllText(paths[0], Path.GetFileNameWithoutExtension(paths[0]) + ".zip\n.\nLib\\site-packages\n..\\..\nimport site\n");
            Packages(partial);
            if (Directory.Exists(Folder))   // a runtime folder without python.exe: broken, and ours to replace
            {
                Program.Log("runtime: replacing " + Folder + " (it has no python.exe)");
                Directory.Delete(Folder, true);
            }
            for (int attempt = 0; ; attempt++)
            {
                try { Directory.Move(partial, Folder); break; }
                catch (IOException)   // an antivirus still reads the new files: wait for it
                {
                    if (attempt == 5) throw;
                    System.Threading.Thread.Sleep(1000);
                }
            }
            Program.Log("runtime: Python " + version + " and its packages are in " + Folder);
        }

        // desktop\windows\runtime_packages.py brings site-packages to the lock and writes the marker. It prints
        // "step <done> <total> <percent> <name> <version>" while it works and "error <text>" when it gives up.
        static void Packages(string folder)
        {
            string site = Path.Combine(Path.Combine(folder, "Lib"), "site-packages");
            var start = new ProcessStartInfo(Path.Combine(folder, "python.exe"),
                "-X utf8 -B \"" + Path.Combine(Source, "runtime_packages.py") + "\" \"" + LockFile + "\" \"" + site +
                "\" --marker \"" + Path.Combine(folder, ".runtime-lock") + "\"");
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.RedirectStandardOutput = true;
            start.RedirectStandardError = true;
            start.StandardOutputEncoding = Encoding.UTF8;
            start.StandardErrorEncoding = Encoding.UTF8;
            string error = "", logged = "";
            using (var process = Process.Start(start))
            {
                process.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e)
                {
                    if (!string.IsNullOrEmpty(e.Data)) Program.Log("runtime packages: " + e.Data);
                };
                process.BeginErrorReadLine();
                string line;
                while ((line = process.StandardOutput.ReadLine()) != null)
                {
                    string[] part = line.Split(' ');
                    int done;
                    if (part[0] == "error") error = line.Substring(5).Trim();
                    else if (part[0] == "step" && part.Length >= 6 && int.TryParse(part[1], out done) && part[4] != "done")
                    {
                        Say("Ставлю пакеты: " + part[4] + " (" + (done + 1) + " из " + part[2] + ") · " + part[3] + " %");
                        if (logged != part[4]) Program.Log("runtime: installing " + part[4] + " " + part[5]);
                        logged = part[4];
                    }
                }
                process.WaitForExit();
                if (process.ExitCode != 0)
                    throw new InvalidOperationException(error != "" ? error : "runtime_packages.py exited with " + process.ExitCode);
            }
        }

        static void Download(string url, string dest, long size, string what)
        {
            ServicePointManager.SecurityProtocol |= (SecurityProtocolType)3072;   // TLS 1.2
            var request = (HttpWebRequest)WebRequest.Create(url);
            request.UserAgent = "adhd-player-exe";
            request.Timeout = 30000;
            request.ReadWriteTimeout = 30000;
            using (var response = request.GetResponse())
            using (Stream body = response.GetResponseStream())
            using (var file = new FileStream(dest, FileMode.Create, FileAccess.Write))
            {
                long total = size > 0 ? size : response.ContentLength, done = 0;
                var buffer = new byte[81920];
                int read, shown = -1;
                while ((read = body.Read(buffer, 0, buffer.Length)) > 0)
                {
                    file.Write(buffer, 0, read);
                    done += read;
                    int percent = total > 0 ? (int)Math.Min(100, done * 100 / total) : 0;
                    if (percent != shown) Say(what + " · " + percent + " %");
                    shown = percent;
                }
            }
        }

        static string Sha256(string path)
        {
            using (var sha = SHA256.Create())
            using (var stream = File.OpenRead(path))
                return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
        }

        static void Say(string text)
        {
            Step = text;
            var changed = Changed;
            if (changed != null) changed();
        }
    }
}
