// What a start of the exe writes into the player folder (issue #105).
//
// The folder has two writers. The exe brings player\runtime and, in its payload, the player's own files (the page,
// the worker) as they were at the commit it was built from. The updates from main (updates.py) bring newer player
// files, record their commit in .source-sha and never write runtime\. Before this rule a new exe unpacked everything
// over the folder, so after almost every exe update the listener was back on an older page and worker and had to
// update once more, with one more worker restart.
//
//   runtime\           always the exe's: a different exe writes its own.
//   the player's files the newer writer keeps them:
//     no .source-sha                      they came from an exe, so a different exe unpacks its own over them;
//     .source-sha written after this exe  main was ahead of this exe when the folder was updated: they are kept and
//       was built, or naming its commit   .source-sha stays (the exe's own files would be older or the same);
//     .source-sha written before that     this exe is newer: everything is unpacked and .source-sha goes.
//   an exe built before the one that last unpacked here writes nothing: an old copy started by mistake must not put
//   the folder back.
//   a file that a running worker holds open is kept, listed in .payload-retry and written at a later start.
//
// To make an exe unpack everything (a test build beside an updated folder): delete player\.source-sha.
//
// No dependency on the rest of the shell: tests/desktop/test_exe_unpack.py compiles this file with a small harness.
// C# 5 only.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;

namespace AdhdPlayer
{
    static class Payload
    {
        const string TimeFormat = "yyyy-MM-ddTHH:mm:ssZ";

        // id: "<commit>" or "<commit>-dirty-<time>" (build.py). built: when the exe was built, UTC; MinValue = unknown.
        // Returns what it did: "same", "retry", "older", "runtime" or "all".
        public static string Apply(Func<Stream> open, string player, string id, DateTime built, Action<string> log)
        {
            string marker = Path.Combine(player, ".payload-id");
            string builtFile = Path.Combine(player, ".payload-built");
            string retryFile = Path.Combine(player, ".payload-retry");
            string source = Path.Combine(player, ".source-sha");

            if (File.Exists(marker) && File.ReadAllText(marker).Trim() == id)
            {
                if (!File.Exists(retryFile)) return "same";
                var waiting = new List<string>();
                foreach (string line in File.ReadAllLines(retryFile))
                    if (line.Trim() != "") waiting.Add(line.Trim());
                List<string> still = Extract(open, player, delegate(string name) { return waiting.Contains(name); }, log);
                Remember(retryFile, still);
                log("wrote " + (waiting.Count - still.Count) + " of " + waiting.Count + " payload files that were in use");
                return "retry";
            }

            DateTime last = ParseTime(File.Exists(builtFile) ? File.ReadAllText(builtFile) : "");
            if (built != DateTime.MinValue && last > built)
            {
                log("payload " + id + " not unpacked: a newer exe (built " + last.ToString(TimeFormat, CultureInfo.InvariantCulture)
                    + ") already unpacked into " + player);
                return "older";
            }

            string why;
            bool keep = SourceIsNewer(source, id, built, out why);
            log("unpacking payload " + id + " into " + player
                + (keep ? " (runtime only: the player files there are from a newer update)" : "") + "; " + why);
            DateTime started = DateTime.UtcNow;
            List<string> kept = Extract(open, player, delegate(string name) { return !keep || IsRuntime(name); }, log);
            // The marker is written last: a start that was cut short unpacks again.
            Remember(retryFile, kept);
            // The files are now this build's: a commit recorded by an earlier update from main no longer applies.
            if (!keep && File.Exists(source)) File.Delete(source);
            if (built != DateTime.MinValue) File.WriteAllText(builtFile, built.ToString(TimeFormat, CultureInfo.InvariantCulture));
            else if (File.Exists(builtFile)) File.Delete(builtFile);
            File.WriteAllText(marker, id);
            log("unpacked in " + (long)(DateTime.UtcNow - started).TotalMilliseconds + " ms");
            return keep ? "runtime" : "all";
        }

        public static bool IsRuntime(string entry)
        {
            return entry.StartsWith("runtime/", StringComparison.OrdinalIgnoreCase);
        }

        // True when the player files in the folder are the same as the payload's or newer.
        // why: one line for the log, so that a wrong decision can be traced on the listener's PC.
        static bool SourceIsNewer(string source, string id, DateTime built, out string why)
        {
            why = "no .source-sha";
            if (!File.Exists(source)) return false;
            string sha = File.ReadAllText(source).Trim();
            why = "empty .source-sha";
            if (sha == "") return false;
            string commit = id.Split('-')[0];
            // The same commit, and the build had no local edits on top of it.
            why = ".source-sha " + (sha.Length > 12 ? sha.Substring(0, 12) : sha) + " is this exe's commit";
            if (id == commit && commit.Length >= 7 && sha.StartsWith(commit, StringComparison.OrdinalIgnoreCase)) return true;
            // An update takes the head of main. One applied after this exe was built took this exe's commit or a later one.
            DateTime written = File.GetLastWriteTimeUtc(source);
            why = ".source-sha " + (sha.Length > 12 ? sha.Substring(0, 12) : sha) + " written " + Stamp(written)
                  + ", exe built " + (built == DateTime.MinValue ? "at an unknown time" : Stamp(built));
            return built != DateTime.MinValue && written >= built;
        }

        static string Stamp(DateTime time)
        {
            return time.ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture) + " UTC";
        }

        // Writes the wanted entries; returns the names of those it could not write because the file is in use.
        static List<string> Extract(Func<Stream> open, string player, Func<string, bool> wanted, Action<string> log)
        {
            var kept = new List<string>();
            string full = Path.GetFullPath(player) + Path.DirectorySeparatorChar;
            using (Stream raw = open())
            using (var zip = new ZipArchive(raw, ZipArchiveMode.Read))
            {
                foreach (ZipArchiveEntry entry in zip.Entries)
                {
                    if (!wanted(entry.FullName)) continue;
                    string dest = Path.GetFullPath(Path.Combine(player, entry.FullName.Replace('/', Path.DirectorySeparatorChar)));
                    if (!dest.StartsWith(full, StringComparison.OrdinalIgnoreCase)) continue;   // no escaping the folder
                    if (entry.FullName.EndsWith("/", StringComparison.Ordinal)) { Directory.CreateDirectory(dest); continue; }
                    Directory.CreateDirectory(Path.GetDirectoryName(dest));
                    try { entry.ExtractToFile(dest, true); }
                    catch (IOException ex)
                    {
                        log("kept " + dest + " (in use: " + ex.Message + ")");
                        kept.Add(entry.FullName);
                    }
                }
            }
            return kept;
        }

        static void Remember(string retryFile, List<string> kept)
        {
            if (kept.Count > 0) File.WriteAllLines(retryFile, kept.ToArray());
            else if (File.Exists(retryFile)) File.Delete(retryFile);
        }

        // "2026-12-14T15:26:55Z" as UTC; MinValue when it is not a time.
        public static DateTime ParseTime(string text)
        {
            DateTime time;
            return DateTime.TryParse((text ?? "").Trim(), CultureInfo.InvariantCulture,
                                     DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal, out time) ? time : DateTime.MinValue;
        }
    }
}
