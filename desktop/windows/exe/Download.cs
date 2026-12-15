// The file part of the exe self-update (SelfUpdate.cs): where the download is kept, whether it is exactly the release
// asset, and what is removed at start.
//
// What happened on 2026-12-14: the player was quit in the middle of a slow update download. The partial file stayed
// beside the exe under the name ADHDPlayer.new.exe, no later start removed it, and it was then put in place of
// ADHDPlayer.exe by hand: the player could not start again. The update did not install it. But it could have installed
// a short file by itself: a download can end early without an error (a connection closed cleanly in the middle of the
// body just ends the stream), and the only check was "at least 10 MB".
//
// So the download is written to a part file inside the player folder, never under an exe name and not beside the exe.
// It is compared with the size and "sha256:<hex>" digest that GitHub's releases API gives for the asset, and a file
// that fails is deleted. Leftovers are removed at start.
//
// No dependencies on the rest of the shell, so tests/desktop/test_exe_download.py compiles and runs it on its own.
// C# 5 only.
using System;
using System.IO;
using System.Security.Cryptography;
using System.Text;

namespace AdhdPlayer
{
    static class Download
    {
        // Where the download is kept until it has been checked. root is the player folder.
        public static string PartPath(string root)
        {
            return Path.Combine(Path.Combine(root, "cache"), "exe-update.part");
        }

        // Write the response body to path. Returns only when the file is exactly the asset; otherwise (a short or
        // different body, or a transfer that failed) the file is deleted and the reason is thrown.
        public static void Receive(Stream body, string path, long size, string digest)
        {
            string wrong;
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                using (var file = File.Create(path)) body.CopyTo(file);
                wrong = Mismatch(path, size, digest);
            }
            catch (Exception) { Drop(path); throw; }
            if (wrong != null) { Drop(path); throw new IOException(wrong); }
        }

        // At start: remove what an interrupted download left. home is the folder of the exe, where older versions
        // downloaded. Only for the one running instance: another one could be in the middle of its download.
        public static void Tidy(string home, string root)
        {
            Drop(Path.Combine(home, "ADHDPlayer.new.exe"));
            Drop(PartPath(root));
        }

        // A file that cannot be deleted now (another program holds it) stays for the next start.
        static void Drop(string path)
        {
            try { if (File.Exists(path)) File.Delete(path); }
            catch (Exception) { }
        }

        // Null when the file is the asset; otherwise the reason, as the update menu shows it.
        // size: the asset's size in bytes (required). digest: "sha256:<hex>", or "" when the release has none.
        public static string Mismatch(string path, long size, string digest)
        {
            if (size <= 0) return "в релизе не указан размер файла";
            long length = new FileInfo(path).Length;
            if (length != size) return "файл скачан не полностью: " + length + " из " + size + " байт";
            const string kind = "sha256:";
            if (string.IsNullOrEmpty(digest)) return null;
            if (!digest.StartsWith(kind, StringComparison.OrdinalIgnoreCase)) return "неизвестный вид контрольной суммы: " + digest;
            if (!string.Equals(Sha256(path), digest.Substring(kind.Length).Trim(), StringComparison.OrdinalIgnoreCase))
                return "контрольная сумма файла не совпала с релизом";
            return null;
        }

        public static string Sha256(string path)
        {
            using (var hash = SHA256.Create())
            using (var file = File.OpenRead(path))
            {
                var text = new StringBuilder();
                foreach (byte b in hash.ComputeHash(file)) text.Append(b.ToString("x2"));
                return text.ToString();
            }
        }
    }
}
