"""What installed exes, old workers and the restart helper rely on in updates.py (#362, stage 0 of the update module
plan in #330). They run updates.py by path, and an installed exe keeps its copy of the shell until it updates itself,
so these parts change only together with every caller, never in a refactor.

The routes and answers the exe reads from /api/update are pinned by tests/repo/test_worker_contracts.py (#334); the
release tag rules by tests/desktop/test_windows_exe.py; the restart helper run for real by test_update_helper.py."""
import hashlib, io, re, tempfile, unittest, zipfile
from pathlib import Path
from unittest import mock

import updates
from tests.paths import ROOT

# The listener's data and the exe's own runtime. A token update writes the whole zipball over the player folder, so a
# folder missing here would be overwritten or, once updates delete files, removed.
DATA_FOLDERS = {"cache/", "auth/", "state/", "library/", "browser/", "runtime/", "webview/", "models/", ".git/"}

# sha256 of the text inside <script id="live-host"> in player.html. Every open page compares that text after an
# in-place swap and reloads when it differs, which interrupts the music (AGENTS.md section 7). The one planned change
# is #102, written only while the listener has paused. Change this value only in that PR, with the owner's yes.
LIVE_HOST_SHA256 = "eb74c6549c2e3234470bd4ffb4d262cc2b4ceef3932f4c6dfd123537bf3fd0c7"


def live_host_text():
    html = (ROOT / "player.html").read_text(encoding="utf-8")
    found = re.search(r'<script id="live-host">(.*?)</script>', html, re.S)
    if not found:
        raise AssertionError('player.html has no <script id="live-host">')
    return found.group(1)


def zipball(files, top="bezvozni-adhd-player-0123456"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(f"{top}/{name}", text)
    return zipfile.ZipFile(io.BytesIO(buf.getvalue()))


class DataFolders(unittest.TestCase):
    def test_every_data_folder_is_kept(self):
        self.assertTrue(DATA_FOLDERS <= set(updates.KEEP),
                        f"updates.KEEP lost {sorted(DATA_FOLDERS - set(updates.KEEP))}: an update would write there")

    def test_no_file_under_a_data_folder_is_written(self):
        files = {folder + "x/listener.txt": "update" for folder in DATA_FOLDERS}
        files["player.html"] = "new page"
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for folder in DATA_FOLDERS:
                (root / folder / "x").mkdir(parents=True)
                (root / folder / "x" / "listener.txt").write_text("mine", encoding="utf-8")
            self.assertEqual(updates.write_tree(zipball(files), root), 1)
            for folder in DATA_FOLDERS:
                self.assertEqual((root / folder / "x" / "listener.txt").read_text(encoding="utf-8"), "mine", folder)
            self.assertEqual((root / "player.html").read_text(encoding="utf-8"), "new page")


class WhereThingsAre(unittest.TestCase):
    """Paths the exe and the listener's folder already use. The exe writes the token beside itself (GitHubLogin.cs)."""

    def test_the_token_beside_the_player_folder_comes_first(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "player"
            (root / "state").mkdir(parents=True)
            self.assertIsNone(updates.token_file(root))
            (root / "state" / "github-token.txt").write_text("inside\n", encoding="utf-8")
            self.assertEqual(updates.token_file(root), root / "state" / "github-token.txt")
            (Path(d) / "github-token.txt").write_text("\ufeffbeside\n", encoding="utf-8")
            self.assertEqual(updates.token_file(root), Path(d) / "github-token.txt")

    def test_an_empty_token_file_does_not_count(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "player"
            root.mkdir()
            (Path(d) / "github-token.txt").write_text(" \n", encoding="utf-8")
            self.assertIsNone(updates.token_file(root))
            (Path(d) / "github-token.txt").write_text("\ufeff\n", encoding="utf-8")   # Notepad's byte order mark only
            self.assertIsNone(updates.token_file(root))
            self.assertEqual(updates.mode(root), "none")

    def test_the_folders_commit_is_read_from_source_sha_then_payload_id(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertEqual(updates.source_sha(root), "")
            (root / ".payload-id").write_text("eb9c15643a24-dirty-2026", encoding="utf-8")
            self.assertEqual(updates.source_sha(root), "eb9c15643a24")
            (root / ".source-sha").write_text("0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8")
            self.assertEqual(updates.source_sha(root), "0123456789abcdef0123456789abcdef01234567")


class SourceShaLast(unittest.TestCase):
    """.source-sha names the commit the folder holds. The exe compares its time with its own build time to decide
    whether to unpack (Payload.cs), and the next check diffs from it: it may name the new commit only once every file
    of that commit is in place."""

    SHA = "0123456789abcdef0123456789abcdef01234567"

    def run_apply(self, write_tree):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name) / "player"
        (root / "state").mkdir(parents=True)
        (root / "state" / "github-token.txt").write_text("t", encoding="utf-8")
        (root / ".source-sha").write_text("old", encoding="utf-8")
        with mock.patch.object(updates, "api", return_value=zipball({"player.html": "x"}).fp.getvalue()), \
                mock.patch.object(updates, "write_tree", side_effect=write_tree):
            try:
                updates.apply_token(root, self.SHA)
            except RuntimeError:
                pass
        return root

    def test_it_is_written_after_every_file(self):
        seen = []
        root = self.run_apply(lambda archive, r: seen.append((r / ".source-sha").read_text(encoding="utf-8")))
        self.assertEqual(seen, ["old"], "write_tree ran once, while .source-sha still named the old commit")
        self.assertEqual((root / ".source-sha").read_text(encoding="utf-8"), self.SHA)

    def test_a_failed_write_keeps_the_old_one(self):
        def fail(archive, r):
            raise RuntimeError("disk full")
        root = self.run_apply(fail)
        self.assertEqual((root / ".source-sha").read_text(encoding="utf-8"), "old")


class TheRestartCommand(unittest.TestCase):
    """Installed exes and every worker since #108 start the helper as `updates.py restart <pid>` (restart_worker). That the
    command line takes it, with or without the pid, test_update_helper.py checks by running it."""

    def test_the_worker_starts_the_helper_by_path_with_its_pid(self):
        started = []
        with mock.patch.object(updates.subprocess, "Popen", side_effect=lambda cmd, **k: started.append(cmd)), \
                mock.patch.object(updates.os, "_exit", side_effect=SystemExit), \
                mock.patch.object(updates.time, "sleep"), \
                mock.patch.object(updates, "_retire_volume_owner"), \
                mock.patch.object(updates, "record") as record:   # not into this checkout's cache/update/history.jsonl
            with self.assertRaises(SystemExit):
                updates.restart_worker(ROOT)
        self.assertEqual(len(started), 1)
        record.assert_called_once_with("exit", ROOT, pid=updates.os.getpid())   # the history's exit_at (#401)
        self.assertEqual(started[0][-3:], [str(ROOT / "updates.py"), "restart", str(updates.os.getpid())])


class LiveHost(unittest.TestCase):
    def test_the_live_host_script_is_unchanged(self):
        digest = hashlib.sha256(live_host_text().encode("utf-8")).hexdigest()
        self.assertEqual(digest, LIVE_HOST_SHA256,
                         'the <script id="live-host"> in player.html changed: every open page reloads on that update and '
                         "the music stops. Only the planned change (#102) may do it, with the owner's yes.")


if __name__ == "__main__":
    unittest.main()
