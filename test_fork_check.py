"""M08: a fork can be checked before it is run or sent back as a pull request."""
import importlib.util
import os
import unittest

spec = importlib.util.spec_from_file_location("fork_check", os.path.join(os.path.dirname(__file__), "dev", "fork_check.py"))
fork_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fork_check)


class ForkCheckTests(unittest.TestCase):
    def test_private_files_are_recognised(self):
        for path in ("auth/headers.json", "cache/music.sqlite", "state/hotkeys/keys.ini", "library/a.opus",
                     "browser/firefox-profile/cookies.sqlite", ".env", ".env.local", "oauth.json", "x.db-wal.sqlite3"):
            self.assertTrue(fork_check.private(path), path)
        for path in ("player.py", "README.md", ".env.example", "dev/fork_check.py", "sources/public.py"):
            self.assertFalse(fork_check.private(path), path)

    def test_clean_fork_passes(self):
        res = fork_check.checks(["player.py", "README.md"], version=(3, 12), find=lambda m: object())
        self.assertTrue(all(ok for ok, blocking, _ in res if blocking))

    def test_leak_old_python_and_missing_packages_block(self):
        res = fork_check.checks(["player.py", "cache/music.sqlite"], version=(3, 9),
                                find=lambda m: None if m == "yt_dlp" else object())
        failed = [text for ok, blocking, text in res if not ok and blocking]
        self.assertEqual(len(failed), 3)
        self.assertIn("cache/music.sqlite", failed[2])
        self.assertIn("yt-dlp", failed[1])

    def test_this_repository_tracks_nothing_private(self):
        try:
            files = fork_check.tracked()
        except Exception:
            self.skipTest("not a git checkout")
        self.assertEqual([f for f in files if fork_check.private(f)], [])


if __name__ == "__main__":
    unittest.main()
