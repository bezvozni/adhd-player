// Is a downloaded file exactly the release asset? Used by the exe self-update (SelfUpdate.cs) before it puts the file in
// place of the running exe. On 2026-12-14 a download stopped at 46 of 116 MB without an error and was installed:
// the player could not start again. GitHub's releases API gives each asset's size and "sha256:<hex>" digest.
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
