// First start of a standalone exe on a PC that already runs the player from a checkout (The owner 2026-12-08: "сделай
// автономный exe"). The exe takes the listener's data with it and from then on runs only its own embedded worker:
//
//   1. stop the checkout's worker and keys process (so the database is not being written while it is copied);
//   2. copy the data folders next to the exe (player\cache, state, auth, library, browser). The checkout keeps its
//      copy untouched; the analysis models (cache\huggingface) and temporary browser folders are left behind;
//   3. switch the old autostart off, reversibly: the Task Scheduler task "ADHD Player" is disabled and the Startup
//      shortcut music-keys.lnk (old AutoHotkey keys) is renamed to *.disabled; the exe's own "Start with Windows"
//      is switched on instead.
//
// C# 5 only.
using System;
using System.Diagnostics;
using System.IO;

namespace AdhdPlayer
{
    static class Migrate
    {
        static readonly string[] Folders = { "cache", "state", "auth", "library", "browser" };

        public static bool HasData(string root)
        {
            return File.Exists(Path.Combine(Path.Combine(root, "cache"), "music.sqlite"));
        }

        public static void Import(string from)
        {
            Program.Log("import: copying the listener's data from " + from + " to " + Program.Root);
            var watch = Stopwatch.StartNew();
            foreach (var folder in Folders)
            {
                string source = Path.Combine(from, folder);
                if (!Directory.Exists(source)) continue;
                int code = Run("robocopy.exe", "\"" + source + "\" \"" + Path.Combine(Program.Root, folder) +
                               "\" /E /R:1 /W:1 /NFL /NDL /NJH /NJS /NP /XD huggingface tiktok-headless-* jeff-trial rec-lab __pycache__");
                Program.Log("import: " + folder + " robocopy exit " + code);   // 0-7 = copied, 8+ = some files failed
            }
            Program.Log("import: done in " + (watch.ElapsedMilliseconds / 1000) + " s");
            OldAutostartOff();
            try { Program.Autostart = true; } catch (Exception ex) { Program.Log("import: autostart " + ex.Message); }
        }

        static void OldAutostartOff()
        {
            Program.Log("import: Task Scheduler 'ADHD Player' disable, exit " +
                        Run("schtasks.exe", "/Change /TN \"ADHD Player\" /DISABLE"));
            try
            {
                string startup = Environment.GetFolderPath(Environment.SpecialFolder.Startup);
                string link = Path.Combine(startup, "music-keys.lnk");
                if (File.Exists(link))
                {
                    string off = link + ".disabled";
                    if (File.Exists(off)) File.Delete(off);
                    File.Move(link, off);
                    Program.Log("import: " + link + " -> .disabled");
                }
            }
            catch (Exception ex) { Program.Log("import: startup shortcut " + ex.Message); }
        }

        static int Run(string file, string arguments)
        {
            try
            {
                var start = new ProcessStartInfo(file, arguments) { UseShellExecute = false, CreateNoWindow = true };
                using (var process = Process.Start(start))
                {
                    process.WaitForExit();
                    return process.ExitCode;
                }
            }
            catch (Exception ex) { Program.Log(file + " " + ex.Message); return -1; }
        }
    }
}
