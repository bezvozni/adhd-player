"""Updates from main (the exe's tray menu shows them): git checkout mode, token mode, settings, auto-apply rules, the
button while music plays, zipball writing."""
import io, json, os, shutil, subprocess, tempfile, threading, time, unittest, zipfile
from pathlib import Path
from unittest import mock

import page_bus
import updates


def sh(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class GitUpdates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.origin, self.dev, self.root = base / "origin.git", base / "dev", base / "player"
        sh(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        sh(base, "clone", "-q", str(self.origin), str(self.dev))
        for repo in (self.dev,):
            sh(repo, "config", "user.email", "t@t"); sh(repo, "config", "user.name", "t")
        (self.dev / "player.html").write_text("v1")
        (self.dev / "music.py").write_text("v1")
        sh(self.dev, "add", "."); sh(self.dev, "commit", "-q", "-m", "first"); sh(self.dev, "push", "-q", "origin", "main")
        sh(base, "clone", "-q", str(self.origin), str(self.root))
        patches = [mock.patch.object(updates, "SETTINGS", base / "settings.json"),
                   mock.patch.object(updates, "restart_worker", lambda *a, **k: None),
                   mock.patch.dict(page_bus._heard, {}, clear=True),   # no page plays: the button applies at once
                   mock.patch.dict(updates._page, held=False, snap=None, since=0.0)]
        for p in patches:
            p.start(); self.addCleanup(p.stop)
        updates._state.update(behind=0, subjects=[], files=[], error="", busy="", waiting=False, restart=False,
                              queued=False, restart_due=False, restart_error="", restart_at=0.0, restart_tries=0)

    def tearDown(self):
        self.tmp.cleanup()

    def push(self, name, text, message):
        (self.dev / name).write_text(text)
        sh(self.dev, "commit", "-q", "-am", message); sh(self.dev, "push", "-q", "origin", "main")

    def test_page_only_change_applies_by_itself(self):
        self.push("player.html", "v2", "new look")
        s = updates.check(self.root)
        self.assertEqual(s["mode"], "git")
        self.assertEqual((self.root / "player.html").read_text(), "v2")   # auto_web is on by default
        self.assertEqual(s["behind"], 0)
        self.assertFalse(updates.page_held())   # the open page swaps to it at once

    def test_a_worker_update_holds_the_page_from_before_its_first_write(self):
        self.push("music.py", "v2", "faster start")
        self.push("player.html", "v2", "a page that needs it")
        updates.check(self.root)
        self.assertFalse(updates.page_held())
        held_at_write = []
        real = updates.apply_git

        def apply_git(root):
            held_at_write.append(updates.page_held())
            return real(root)
        with mock.patch.object(updates, "apply_git", apply_git):
            updates.apply_now(self.root, still=lambda: False)   # music started: nothing written, nothing held
            self.assertFalse(updates.page_held())
            updates.apply_now(self.root)
        self.assertEqual(held_at_write, [True])
        self.assertTrue(updates.page_held())   # until the new worker answers
        self.assertEqual((self.root / "player.html").read_text(), "v2")
        self.assertEqual(updates.page_snapshot()["page"][1], b"v1")   # the page the old worker keeps serving

    def test_a_worker_update_that_writes_nothing_holds_nothing(self):
        self.push("music.py", "v2", "faster start")
        updates.check(self.root)
        sh(self.root, "checkout", "-q", "-b", "elsewhere")   # the fast-forward refuses: nothing is written
        updates.apply_now(self.root)
        self.assertIn("not main", updates.status()["error"])
        self.assertFalse(updates.page_held())

    def test_a_held_page_keeps_its_first_snapshot_through_a_second_worker_update(self):
        self.push("music.py", "v2", "faster start")
        self.push("player.html", "v2", "a page that needs it")
        updates.check(self.root)
        updates.apply_now(self.root)
        updates._restart_failed(OSError("the helper did not start"), self.root)   # the old worker keeps running
        self.push("music.py", "v3", "faster still")
        self.push("player.html", "v3", "a page that needs that")
        updates.check(self.root)
        updates.apply_now(self.root)
        self.assertEqual((self.root / "player.html").read_text(), "v3")
        self.assertEqual(updates.page_snapshot()["page"][1], b"v1", "v2 does not fit the old worker either")

    def test_a_refused_fast_forward_keeps_an_earlier_hold(self):
        self.push("music.py", "v2", "faster start")
        self.push("player.html", "v2", "a page that needs it")
        updates.check(self.root)
        updates.apply_now(self.root)
        updates._restart_failed(OSError("the helper did not start"), self.root)
        self.push("music.py", "v3", "faster still")
        updates.check(self.root)
        sh(self.root, "checkout", "-q", "-b", "elsewhere")   # this fast-forward refuses, the first one's files stay
        updates.apply_now(self.root)
        self.assertIn("not main", updates.status()["error"])
        self.assertTrue(updates.page_held())
        self.assertEqual(updates.page_snapshot()["page"][1], b"v1")

    def test_a_failed_apply_keeps_the_hold_an_earlier_worker_only_update_took(self):
        self.push("music.py", "v2", "faster start")   # the page files stay as they are
        updates.check(self.root)
        updates.apply_now(self.root)
        updates._restart_failed(OSError("the helper did not start"), self.root)
        self.push("music.py", "v3", "faster still")
        updates.check(self.root)
        sh(self.root, "checkout", "-q", "-b", "elsewhere")
        updates.apply_now(self.root)
        self.assertIn("not main", updates.status()["error"])
        self.assertTrue(updates.page_held(), "only the restart ends a hold an earlier apply took")

    def test_aggressive_updates_apply_a_page_with_auto_web_off(self):
        updates.save_settings({"auto_web": False, "aggressive": True})
        self.push("player.html", "v2", "new look")
        updates.check(self.root)
        self.assertEqual((self.root / "player.html").read_text(), "v2")

    def test_the_versions_say_what_the_page_and_the_worker_run(self):
        updates._loaded.update(sha="aaaaaaa", at=100.0)
        self.addCleanup(updates._loaded.update, sha="", at=0.0)
        self.push("player.html", "v2", "new look")
        updates.check(self.root)
        page = updates.status()["versions"]["page"]
        new = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=self.root, capture_output=True, text=True,
                             check=True).stdout.strip()
        self.assertEqual(page["sha"], new)
        self.assertGreater(page["at"], 100.0, "the page changed after the worker started")
        self.assertEqual(updates.status()["versions"]["worker"], {"sha": "aaaaaaa", "at": 100.0})
        self.push("music.py", "v2", "faster start")
        updates.check(self.root)
        updates.apply_now(self.root)
        self.assertEqual(updates.status()["versions"]["page"], page, "held: the page still runs the files it had")

    def test_a_settings_file_that_is_no_object_reads_as_the_defaults(self):
        updates.SETTINGS.write_text("[]", encoding="utf-8")
        self.assertEqual(updates.settings(), updates.DEFAULTS)
        self.assertTrue(updates.save_settings({"aggressive": True})["aggressive"])
        self.assertTrue(updates.settings()["aggressive"])

    def test_two_saves_at_once_keep_both_changes(self):
        keys = ["auto_core", "auto_exe", "aggressive"]
        threads = [threading.Thread(target=updates.save_settings, args=({key: True},)) for key in keys]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertTrue(all(updates.settings()[key] for key in keys))
        self.assertEqual([p.name for p in updates.SETTINGS.parent.glob("*.part")], [])

    def test_a_move_refused_for_a_moment_is_tried_again(self):
        real, refused = os.replace, []

        def replace(src, dst):
            if not refused:
                refused.append(dst)
                raise PermissionError("in use")   # a reader on Windows holds the file open
            return real(src, dst)
        with mock.patch.object(updates.os, "replace", replace):
            updates.save_settings({"aggressive": True})
        self.assertEqual(len(refused), 1)
        self.assertTrue(updates.settings()["aggressive"])

    def test_a_save_that_cannot_move_its_file_leaves_none_behind(self):
        def replace(src, dst):
            raise PermissionError("in use")
        with mock.patch.object(updates.os, "replace", replace), self.assertRaises(PermissionError):
            updates.save_settings({"aggressive": True})
        self.assertEqual([p.name for p in updates.SETTINGS.parent.glob("*.part")], [])

    def test_a_docs_only_update_moves_the_page_version_and_its_time(self):
        updates._loaded.update(sha="aaaaaaa", at=100.0)
        self.addCleanup(updates._loaded.update, sha="", at=0.0)
        (self.dev / "README.md").write_text("v1")
        sh(self.dev, "add", "README.md")
        self.push("README.md", "v2", "docs")   # nothing the page or the worker loads
        updates.check(self.root)
        updates.apply_now(self.root)
        page = updates.status()["versions"]["page"]
        new = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=self.root, capture_output=True, text=True,
                             check=True).stdout.strip()
        self.assertEqual(page["sha"], new)
        self.assertGreater(page["at"], 100.0)

    def test_an_unknown_commit_is_not_shown_as_the_page_version(self):
        updates._loaded.update(sha="aaaaaaa", at=100.0)
        self.addCleanup(updates._loaded.update, sha="", at=0.0)
        updates._state["current"] = "?"   # a token folder without .source-sha
        self.addCleanup(updates._state.update, current="")
        self.assertEqual(updates.status()["versions"]["page"]["sha"], "aaaaaaa")

    def test_worker_change_waits_for_the_button_by_default(self):
        self.push("music.py", "v2", "faster start")
        s = updates.check(self.root)
        self.assertEqual((s["behind"], s["subjects"], s["restart"]), (1, ["faster start"], True))
        self.assertEqual((self.root / "music.py").read_text(), "v1")
        updates.track_boundary(self.root)   # auto_core is off: a track end changes nothing
        self.assertEqual((self.root / "music.py").read_text(), "v1")
        updates.apply(self.root)            # the button of exes before #486
        self.assertEqual((self.root / "music.py").read_text(), "v2")

    def test_auto_core_waits_past_a_track_boundary_and_applies_at_the_start(self):
        # #368: a skipped track may still sound at its boundary (#318), so an automatic worker update never applies
        # there; at the player's start, before any page has sounded, it applies at once.
        updates.save_settings({"auto_core": True})
        self.push("music.py", "v2", "faster start")
        updates.check(self.root)
        self.assertTrue(updates.status()["waiting"])
        real_thread = updates.threading.Thread

        def run_apply_inline(*args, **kwargs):
            # Only the update thread runs inline. Every other thread stays real: on Windows,
            # subprocess.run reads git's output with threads of its own.
            if kwargs.get("target") is updates.apply_now:
                return mock.Mock(start=lambda: updates.apply_now(*kwargs.get("args", ())))
            return real_thread(*args, **kwargs)
        with mock.patch.object(updates.threading, "Thread", side_effect=run_apply_inline):
            updates.track_boundary(self.root)
        self.assertEqual((self.root / "music.py").read_text(), "v1")
        self.assertTrue(updates.status()["waiting"], "the boundary does not drop the automatic update either")
        with mock.patch.dict(updates._clock, started=time.time() - updates.BOOT_GRACE), \
             mock.patch.object(page_bus, "_sounded", [False]):
            updates.after_silence(self.root)
        self.assertEqual((self.root / "music.py").read_text(), "v2")

    def test_an_exe_only_commit_does_not_hold_a_page_change_back(self):
        # #393: the exe's own sources are no worker code; a new exe comes as a release of its own.
        (self.dev / "desktop/windows/exe").mkdir(parents=True)
        (self.dev / "desktop/windows/exe/Frame.cs").write_text("v2")
        sh(self.dev, "add", "."); sh(self.dev, "commit", "-q", "-m", "exe menu"); sh(self.dev, "push", "-q", "origin", "main")
        self.push("player.html", "v2", "new look")
        updates.save_settings({"auto_core": False})   # the page applies although no worker update may
        s = updates.check(self.root)
        self.assertEqual((s["behind"], s["restart"], s["busy"]), (0, False, ""))
        self.assertEqual((self.root / "player.html").read_text(), "v2")

    def test_worker_code_moved_into_tests_still_needs_a_restart(self):
        # The diff lists both paths of a move, so the old worker path still counts (#393).
        (self.dev / "helper_mod.py").write_text("x = 1\n" * 20)
        sh(self.dev, "add", "."); sh(self.dev, "commit", "-q", "-m", "add"); sh(self.dev, "push", "-q", "origin", "main")
        sh(self.root, "pull", "-q", "--ff-only")
        (self.dev / "tests").mkdir()
        sh(self.dev, "mv", "helper_mod.py", "tests/helper_mod.py")
        sh(self.dev, "commit", "-q", "-m", "move"); sh(self.dev, "push", "-q", "origin", "main")
        s = updates.check(self.root)
        self.assertEqual((s["behind"], s["restart"]), (1, True))

    def test_a_moment_that_passed_merges_nothing(self):
        # In a checkout the moment is looked at once more right before the merge, as before a token folder's write.
        self.push("music.py", "v2", "faster start")
        updates.check(self.root)
        s = updates.apply_now(self.root, still=lambda: False)
        self.assertEqual((self.root / "music.py").read_text(), "v1")
        self.assertEqual((s["waiting"], s["busy"], s["behind"]), (True, "", 1))

    def test_a_track_boundary_is_no_longer_stamped_for_the_exe_swap(self):
        # The exe swapped itself at each new boundary_at; a boundary is not a safe moment any more (#368), so the
        # automatic exe swap waits for reported pauses (stage 4 of #330).
        updates._state["boundary_at"] = 0.0
        updates.track_boundary(self.root)
        self.assertEqual(updates.status()["boundary_at"], 0.0)

    def test_auto_web_off_leaves_the_page_alone(self):
        updates.save_settings({"auto_web": False})
        self.push("player.html", "v2", "new look")
        self.assertEqual(updates.check(self.root)["behind"], 1)
        self.assertEqual((self.root / "player.html").read_text(), "v1")
        self.assertEqual(updates.status()["settings"], {"auto_web": False, "auto_core": True, "auto_exe": False, "aggressive": False})

    def test_a_busy_update_still_answers_with_the_settings(self):
        # The exe keeps the POST reply as its update state: without "settings" its menu shows every box unchecked.
        updates.save_settings({"auto_core": True})
        updates._state["busy"] = "check"
        self.addCleanup(updates._state.update, busy="", queued=False)
        for action, reply in (("check", updates.check(self.root)), ("apply", updates.apply(self.root))):
            with self.subTest(action):
                self.assertEqual(reply["busy"], "check")
                self.assertEqual(reply["settings"], {"auto_web": True, "auto_core": True, "auto_exe": False, "aggressive": False})
                self.assertNotIn("files", reply)


A, B, C = "a" * 40, "b" * 40, "c" * 40   # commits of main, oldest first


class TokenUpdates(unittest.TestCase):
    """The folder the exe unpacked, updated through the GitHub API (issue #147). api() stands in for GitHub: no network."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "player"
        self.root.mkdir()
        (base / "github-token.txt").write_text("github_pat_test", encoding="utf-8")
        self.commits = []       # (sha, subject, {file: text it writes})
        self.after_read = []    # main moves on right after GitHub answered commits/main
        self.offline = False
        self.push(A, "first", {"player.html": "A", "music.py": "A"})
        for name, text in self.commits[0][2].items():
            (self.root / name).write_text(text, encoding="utf-8")
        (self.root / ".source-sha").write_text(A, encoding="utf-8")
        self.restarted = threading.Event()
        patches = [mock.patch.object(updates, "SETTINGS", base / "settings.json"),
                   mock.patch.object(updates, "restart_worker", self.restarted.set),
                   mock.patch.object(updates, "_log"),
                   mock.patch.object(updates, "api", side_effect=self.github),
                   mock.patch.dict(page_bus._heard, {}, clear=True),   # no page plays: the button applies at once
                   mock.patch.dict(updates._page, held=False, snap=None, since=0.0)]
        for p in patches:
            p.start(); self.addCleanup(p.stop)
        fresh = dict(latest="", latest_sha="", behind=0, subjects=[], files=[], error="", busy="", waiting=False, restart=False,
                     queued=False, restart_due=False, restart_error="", restart_at=0.0, restart_tries=0)
        updates._state.update(fresh)
        self.addCleanup(updates._state.update, fresh)

    def push(self, sha, subject, changed):
        self.commits.append((sha, subject, changed))
        self.main = sha

    def github(self, path, token, raw=False):
        if self.offline:
            raise OSError("offline")
        self.assertEqual(token, "github_pat_test")
        shas = [sha for sha, _, _ in self.commits]
        if path == "commits/main":
            head = self.main
            while self.after_read:
                self.after_read.pop(0)()
            return {"sha": head, "commit": {"message": self.commits[shas.index(head)][1]}}
        if path.startswith("compare/"):
            old, new = path[len("compare/"):].split("...")
            ahead = self.commits[shas.index(old) + 1:shas.index(new) + 1]
            return {"ahead_by": len(ahead), "commits": [{"commit": {"message": subject}} for _, subject, _ in ahead],
                    "files": [{"filename": name} for name in sorted({name for _, _, changed in ahead for name in changed})]}
        if path.startswith("zipball/") and raw:
            sha = path[len("zipball/"):]
            tree = {}
            for _, _, changed in self.commits[:shas.index(sha) + 1]:
                tree.update(changed)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                for name, text in tree.items():
                    z.writestr(f"bezvozni-adhd-player-{sha[:7]}/{name}", text)
            return buf.getvalue()
        raise AssertionError("unexpected GitHub request " + path)

    def read(self, name):
        return (self.root / name).read_text(encoding="utf-8")

    def test_a_moved_worker_file_still_needs_a_restart(self):
        # GitHub's compare gives a moved file's old path as previous_filename; it counts as well (#393).
        updates.save_settings({"auto_web": False})
        self.push(B, "move a helper into tests", {"tests/helper_mod.py": "x"})
        real = self.github

        def github(path, token, raw=False):
            out = real(path, token, raw)
            if path.startswith("compare/"):
                out["files"] = [{"filename": "tests/helper_mod.py", "previous_filename": "helper_mod.py",
                                 "status": "renamed"}]
            return out
        updates.api.side_effect = github
        s = updates.check(self.root)
        self.assertEqual((s["behind"], s["restart"]), (1, True))

    def test_a_compare_cut_at_its_limit_needs_a_restart(self):
        # GitHub's compare lists at most 300 files; a worker file may be among those it left out (#393).
        updates.save_settings({"auto_web": False})
        self.push(B, "many docs", {"docs/a.md": "x"})
        real = self.github

        def github(path, token, raw=False):
            out = real(path, token, raw)
            if path.startswith("compare/"):
                out["files"] = [{"filename": f"docs/n{i}.md"} for i in range(updates.COMPARE_MAX)]
            return out
        updates.api.side_effect = github
        self.assertEqual(updates.check(self.root)["restart"], True)
        updates._state.update(behind=0, files=[])
        out_files = [{"filename": f"docs/n{i}.md"} for i in range(updates.COMPARE_MAX - 1)]
        updates.api.side_effect = lambda path, token, raw=False: (dict(real(path, token, raw), files=out_files)
                                                                 if path.startswith("compare/") else real(path, token, raw))
        self.assertEqual(updates.check(self.root)["restart"], False)

    def test_the_button_writes_the_commit_the_check_saw(self):
        updates.save_settings({"auto_web": False})
        self.push(B, "new look", {"player.html": "B"})
        s = updates.check(self.root)
        self.assertEqual((s["mode"], s["behind"], s["latest"], s["restart"]), ("token", 1, B[:7], False))
        self.push(C, "faster start", {"music.py": "C"})   # main moves on before the listener clicks the button
        s = updates.apply(self.root)
        self.assertEqual((self.read("player.html"), self.read("music.py"), self.read(".source-sha")), ("B", "A", B))
        self.assertEqual((s["behind"], s["busy"]), (0, ""))   # the page-only commit the check saw: no restart
        s = updates.check(self.root)   # the worker commit gets a check of its own, and with it a restart
        self.assertEqual((s["behind"], s["subjects"], s["restart"]), (1, ["faster start"], True))
        s = updates.apply(self.root)
        self.assertEqual((self.read("music.py"), self.read(".source-sha"), s["busy"]), ("C", C, "restart"))
        self.assertTrue(self.restarted.wait(5))

    def test_a_worker_update_holds_the_page_as_it_was_right_before_the_first_write(self):
        updates.save_settings({"auto_web": False})
        (self.root / "ui").mkdir()
        (self.root / "ui" / "one.js").write_text("A", encoding="utf-8")
        self.push(B, "faster start", {"music.py": "B", "player.html": "B", "ui/one.js": "B"})
        updates.check(self.root)
        self.offline = True                   # the download fails: nothing written, nothing held
        updates.apply(self.root)
        self.assertFalse(updates.page_held())
        self.offline = False
        updates.apply_now(self.root, still=lambda: False)   # music started after the download: nothing held
        self.assertFalse(updates.page_held())
        updates.apply(self.root)
        self.assertEqual(self.read("player.html"), "B")
        self.assertTrue(updates.page_held())
        held = updates.page_snapshot()
        self.assertEqual((held["page"][1], held["blocks"]["one"][1]), (b"A", b"A"))
        self.assertNotEqual(held["page"][0], updates.file_version(self.root / "player.html"))   # the new file moved on

    def test_a_failed_write_releases_the_hold_only_while_the_page_files_are_untouched(self):
        updates.save_settings({"auto_web": False})
        self.push(B, "faster start", {"music.py": "B", "player.html": "B"})
        updates.check(self.root)

        def fails_first(archive, root):
            raise PermissionError("music.py is locked")
        with mock.patch.object(updates, "write_tree", fails_first):
            updates.apply(self.root)
        self.assertIn("locked", updates.status()["error"])
        self.assertFalse(updates.page_held(), "nothing the page loads was written")

        (self.root / "app").mkdir()
        (self.root / "app" / "video.html").write_text("A", encoding="utf-8")

        def fails_after_the_frame(archive, root):   # the same length, other bytes
            (Path(root) / "app" / "video.html").write_text("B", encoding="utf-8")
            raise PermissionError("music.py is locked")
        with mock.patch.object(updates, "write_tree", fails_after_the_frame):
            updates.apply(self.root)
        self.assertTrue(updates.page_held(), "the new video frame is on disk")
        self.assertEqual(updates.page_snapshot()["app"]["video.html"], b"A")
        updates._page.update(held=False, snap=None)
        (self.root / "app" / "video.html").write_text("A", encoding="utf-8")

        def fails_after_the_page(archive, root):
            (Path(root) / "player.html").write_text("B", encoding="utf-8")
            raise PermissionError("music.py is locked")
        with mock.patch.object(updates, "write_tree", fails_after_the_page):
            updates.apply(self.root)
        self.assertTrue(updates.page_held(), "the new page is on disk, the old worker still runs")
        self.assertEqual(updates.page_snapshot()["page"][1], b"A")

    def test_a_page_that_cannot_be_read_is_not_held(self):
        (self.root / "player.html").unlink()
        updates.hold_page(self.root)
        self.assertFalse(updates.page_held(), "with no old page to serve, the page behaves as before")

    def test_a_page_only_update_holds_nothing(self):
        self.push(B, "new look", {"player.html": "B"})
        updates.check(self.root)
        self.assertEqual(self.read("player.html"), "B")
        self.assertIsNone(updates.page_snapshot())

    def test_auto_web_writes_the_commit_the_check_saw(self):
        self.push(B, "new look", {"player.html": "B"})
        self.after_read.append(lambda: self.push(C, "faster start", {"music.py": "C"}))   # lands seconds after the check
        s = updates.check(self.root)   # auto_web is on by default: the page-only commit applies at once
        self.assertEqual((self.read("player.html"), self.read("music.py"), self.read(".source-sha")), ("B", "A", B))
        self.assertEqual((s["behind"], s["busy"]), (0, ""))
        s = updates.check(self.root)
        self.assertEqual((s["behind"], s["restart"]), (1, True))
        self.assertEqual(self.read("music.py"), "A")   # auto_core is off: the worker commit waits for the button

    def test_an_apply_before_the_first_check_checks_first(self):
        # After a worker restart an exe before #486 still shows the old worker's "Обновить сейчас" for a few seconds.
        self.push(B, "faster start", {"music.py": "B"})
        self.offline = True
        s = updates.apply(self.root)
        self.assertEqual((s["error"], s["busy"]), ("OSError: offline", ""))
        self.assertEqual((self.read("music.py"), self.read(".source-sha")), ("A", A))
        self.offline = False
        s = updates.apply(self.root)
        self.assertEqual((self.read("music.py"), self.read(".source-sha"), s["busy"]), ("B", B, "restart"))
        self.assertTrue(self.restarted.wait(5))


class TokenHarness(unittest.TestCase):
    """A token folder one worker commit behind. api() stands in for GitHub and write_tree() for the disk; page_bus
    and the update loop run on a clock of their own (self.now)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "player"
        self.root.mkdir()
        (base / "github-token.txt").write_text("github_pat_test", encoding="utf-8")
        self.done = []          # what the update did, in order
        self.now = 1000.0       # page_bus's clock
        self.offline = False
        real_thread = threading.Thread

        def inline(*args, **kwargs):
            # The update's own threads run inline; every other thread stays real.
            if kwargs.get("target") in (updates.apply_now, updates._restart) or kwargs.get("name") == "updates":
                return mock.Mock(start=lambda: kwargs["target"](*kwargs.get("args", ()), **kwargs.get("kwargs", {})))
            return real_thread(*args, **kwargs)
        patches = [mock.patch.object(updates, "SETTINGS", base / "settings.json"),
                   mock.patch.object(updates, "_log"),
                   mock.patch.object(updates, "api", side_effect=self.github),
                   mock.patch.object(updates, "write_tree", side_effect=lambda archive, root: self.done.append("write")),
                   mock.patch.object(updates, "restart_worker", side_effect=lambda *a: self.done.append("restart")),
                   mock.patch.object(updates.threading, "Thread", side_effect=inline),
                   mock.patch.object(page_bus, "time", mock.Mock(time=lambda: self.now)),
                   mock.patch.object(updates, "time", mock.Mock(time=lambda: self.now, sleep=time.sleep)),
                   mock.patch.dict(page_bus._heard, {}, clear=True),
                   mock.patch.dict(page_bus._seen, {}, clear=True),
                   mock.patch.object(page_bus, "_sounded", [False]),
                   mock.patch.object(page_bus, "_key", [0.0]),
                   mock.patch.dict(updates._clock, started=None, awake=None, looked=None),
                   mock.patch.dict(updates._page, held=False, snap=None, since=0.0)]
        for p in patches:
            p.start(); self.addCleanup(p.stop)
        # The last check found a commit that changes the worker's Python: the button restarts the worker.
        self.fresh = dict(mode="token", current=A[:7], latest=B[:7], latest_sha=B, behind=1, subjects=["faster start"],
                          files=["music.py"], restart=True, error="", busy="", waiting=False, pressed=False,
                          queued=False, restart_due=False, restart_error="", restart_at=0.0, restart_tries=0)
        updates._state.update(self.fresh)
        self.addCleanup(updates._state.update, dict(self.fresh, latest="", latest_sha="", behind=0, subjects=[],
                                                    files=[], restart=False))

    def github(self, path, token, raw=False):
        if self.offline:
            raise OSError("offline")
        if path == "commits/main":
            return {"sha": B, "commit": {"message": "faster start"}}
        if path == f"compare/{A[:7]}...{B}":
            return {"ahead_by": 1, "commits": [{"commit": {"message": "faster start"}}],
                    "files": [{"filename": "music.py"}]}
        if path == f"zipball/{B}" and raw:
            self.done.append("download")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr(f"bezvozni-adhd-player-{B[:7]}/music.py", "B")
            return buf.getvalue()
        raise AssertionError("unexpected GitHub request " + path)

    def playing(self, seconds_ago=0):
        """The page's poll for keys says its music sounds (GET /api/cmd?pid=page&playing=1)."""
        self.now -= seconds_ago
        page_bus.sounding("page")
        self.now += seconds_ago

    def written(self):
        return (self.root / ".source-sha").is_file()


class PressWhileMusicPlays(TokenHarness):
    """Issue #108: "Обновить сейчас" for an update that restarts the worker never cuts a track short (dev/SPEC.md H9).
    While a page plays, nothing is downloaded, written or restarted until the track ends, and then all of it: writing
    first would serve the new page from the old worker for the rest of the track (#109)."""

    def test_a_press_while_a_page_plays_waits_for_the_end_of_the_track(self):
        updates.save_settings({"auto_core": False})   # set off in the settings file: the press is the only way in
        self.playing()
        s = updates.apply(self.root)            # "Обновить сейчас" in the menu of exes before #486
        self.assertEqual(self.done, [], "nothing is downloaded, written or restarted in the middle of a track")
        self.assertFalse(self.written())
        # The menu of exes before #486 reads "применится после текущего трека" while waiting is true.
        self.assertEqual((s["waiting"], s["behind"], s["busy"]), (True, 1, ""))
        self.now += 50
        self.playing()                          # the track goes on
        updates.after_silence(self.root)        # the update loop's look: the music still sounds
        self.assertEqual(self.done, [])
        updates.track_boundary(self.root)       # the track ends or is skipped
        self.assertEqual(self.done, ["download", "write", "restart"])
        self.assertEqual((self.root / ".source-sha").read_text(encoding="utf-8"), B)
        s = updates.status()
        self.assertEqual((s["waiting"], s["behind"], s["busy"]), (False, 0, "restart"))

    def test_a_press_with_no_music_applies_at_once(self):
        for case in ("no page", "paused over a minute ago", "window closed"):
            with self.subTest(case):
                self.done.clear()
                page_bus._heard.clear()
                updates._state.update(self.fresh)
                if case == "paused over a minute ago":
                    self.playing(seconds_ago=page_bus.PLAYED_FOR + 1)
                elif case == "window closed":
                    self.playing()
                    page_bus.forget("page")
                s = updates.apply(self.root)
                self.assertEqual(self.done, ["download", "write", "restart"])
                self.assertEqual((s["waiting"], s["behind"], s["busy"]), (False, 0, "restart"))

    def test_a_page_only_update_applies_at_once_while_music_plays(self):
        updates._state.update(files=["player.html"], restart=False)   # the open page swaps itself: nothing stops
        self.playing()
        s = updates.apply(self.root)
        self.assertEqual(self.done, ["download", "write"])
        self.assertEqual((s["waiting"], s["busy"]), (False, ""))

    def test_a_waiting_press_applies_once_the_music_has_stopped_for_a_minute(self):
        self.playing()
        updates.apply(self.root)
        self.now += page_bus.PLAYED_FOR - 1     # the listener paused: no poll says the music sounds any more
        updates.after_silence(self.root)
        self.assertEqual(self.done, [])
        self.now += 2
        updates.after_silence(self.root)
        self.assertEqual(self.done, ["download", "write", "restart"])
        updates.track_boundary(self.root)       # a later track end finds nothing left to do
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_a_failed_check_does_not_drop_a_press(self):
        self.playing()
        updates.apply(self.root)
        self.offline = True
        s = updates.check(self.root)            # the update loop's check while the press waits
        self.assertEqual((s["error"], s["waiting"]), ("OSError: offline", True))
        self.offline = False
        updates.track_boundary(self.root)
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_the_update_loop_looks_for_silence_between_checks(self):
        sleeps, calls = [], []

        class Stop(Exception):
            pass

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) > updates.EVERY // updates.LOOK + 2:
                raise Stop
        with mock.patch.object(updates, "time", mock.Mock(sleep=sleep, time=time.time)), \
             mock.patch.object(updates, "check", side_effect=lambda root: calls.append("check")), \
             mock.patch.object(updates, "after_silence", side_effect=lambda root: calls.append("look")):
            with self.assertRaises(Stop):
                updates.watch(self.root)
        looks = updates.EVERY // updates.LOOK
        # The first check runs at once, and its update may apply at once (the player's start, #368).
        self.assertEqual(calls, ["check", "look"] + ["look"] * looks + ["check", "look"] + ["look"] * 2)
        self.assertEqual(sleeps, [updates.LOOK] * (looks + 3))
        self.assertLessEqual(updates.LOOK, 15, "a stopped player gets its pressed update within about a minute")

    def test_with_aggressive_updates_the_loop_checks_every_minute(self):
        updates.save_settings({"aggressive": True})
        calls, sleeps = [], []

        class Stop(Exception):
            pass

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) > 2 * (updates.AGGRESSIVE_EVERY // updates.LOOK):
                raise Stop
        with mock.patch.object(updates, "time", mock.Mock(sleep=sleep, time=time.time)), \
             mock.patch.object(updates, "check", side_effect=lambda root: calls.append("check")), \
             mock.patch.object(updates, "after_silence", side_effect=lambda root: calls.append("look")):
            with self.assertRaises(Stop):
                updates.watch(self.root)
        looks = updates.AGGRESSIVE_EVERY // updates.LOOK
        self.assertEqual(calls, (["check", "look"] + ["look"] * looks) * 2 + ["check", "look"])

    def test_switching_aggressive_updates_on_checks_at_the_next_look(self):
        calls, sleeps = [], []

        class Stop(Exception):
            pass

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 3:
                updates.save_settings({"aggressive": True})   # the listener ticks the box in the tray
            if len(sleeps) > 8:
                raise Stop
        with mock.patch.object(updates, "time", mock.Mock(sleep=sleep, time=time.time)), \
             mock.patch.object(updates, "check", side_effect=lambda root: calls.append("check")), \
             mock.patch.object(updates, "after_silence", side_effect=lambda root: calls.append("look")):
            with self.assertRaises(Stop):
                updates.watch(self.root)
        self.assertEqual(calls[:4], ["check", "look", "look", "look"])
        self.assertEqual(calls[4:12], ["look"] * 4 + ["check", "look", "look", "look"],
                         "a round of 10 minutes ends once a minute of looks has passed")

    def test_a_failed_first_check_runs_again_while_the_player_starts(self):
        # No network yet at the start: the check runs again at each look during BOOT_WINDOW, not EVERY seconds later.
        calls = []

        class Stop(Exception):
            pass

        def sleep(seconds):
            self.now += seconds
            if self.now - self.start > updates.BOOT_WINDOW + 2 * updates.LOOK:
                raise Stop

        def check(root):
            calls.append(round(self.now - self.start))
            updates._state["error"] = "OSError: offline" if self.now - self.start < 30 else ""
        self.start = self.now
        updates._clock["started"] = None         # the database is still being prepared: the window has not begun
        with mock.patch.object(updates.time, "sleep", side_effect=sleep), \
             mock.patch.object(updates, "check", side_effect=check), \
             mock.patch.object(updates, "after_silence"):
            with self.assertRaises(Stop):
                updates.watch(self.root)
        self.assertEqual(calls, [0, 10, 20, 30], "it stops retrying once a check went through")
        updates._state["error"] = "OSError: offline"
        calls.clear()
        self.now = self.start = 5000.0
        updates._clock["started"] = self.start   # the window counts from the server's start
        with mock.patch.object(updates.time, "sleep", side_effect=sleep), \
             mock.patch.object(updates, "check", side_effect=lambda root: calls.append(round(self.now - self.start))), \
             mock.patch.object(updates, "after_silence"):
            with self.assertRaises(Stop):
                updates.watch(self.root)
        self.assertEqual(calls, list(range(0, updates.BOOT_WINDOW, updates.LOOK)), "and after BOOT_WINDOW it waits")


class AutoCoreMoments(TokenHarness):
    """#368: an automatic worker update (auto_core) applies at the player's start, before any page has reported sound,
    or at a quiet moment; never at a track change. The update loop's start is self.start."""

    def setUp(self):
        super().setUp()
        updates.save_settings({"auto_core": True})
        updates._state.update(waiting=True)   # what auto() leaves after a check found this worker commit
        self.start = self.now
        updates._clock.update(started=self.start, awake=self.start, looked=self.start)   # as watch() leaves it

    def look(self, after=updates.LOOK):
        """The update loop's look, `after` seconds after the last one."""
        self.now += after
        updates.after_silence(self.root)

    def poll(self, pid="page", playing=True):
        """GET /api/cmd?pid=..&playing=1: the page polls for keys and says whether its music sounds."""
        if playing:
            page_bus.sounding(pid)
        with page_bus._lock:
            page_bus._seen[pid] = self.now

    def test_a_track_end_never_applies_it(self):
        self.poll()
        for _ in range(3):                 # an end, a skip, a skip and undo
            updates.track_boundary(self.root)
        self.assertEqual(self.done, [])
        self.assertTrue(updates.status()["waiting"])

    def test_at_the_start_it_applies_once_the_worker_has_been_up_a_few_seconds(self):
        self.now += updates.BOOT_GRACE - 1
        updates.after_silence(self.root)   # right after the first check: a page playing on may not have polled yet
        self.assertEqual(self.done, [])
        self.now += 1
        updates.after_silence(self.root)
        self.assertEqual(self.done, ["download", "write", "restart"])
        self.assertEqual(updates.status()["waiting"], False)

    def test_at_the_start_an_open_silent_page_does_not_stop_it(self):
        self.poll(playing=False)           # the window is open and its first track has not started yet
        self.look()
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_a_page_that_sounded_ends_the_start(self):
        self.poll()                        # the page kept playing across a worker restart, or started its track
        self.look()
        self.assertEqual(self.done, [])
        page_bus.forget("page")            # even once that page is gone, the start is over
        self.look()
        self.assertEqual(self.done, [])
        self.assertTrue(updates.status()["waiting"])

    def test_a_page_that_starts_to_sound_during_the_download_stops_the_write(self):
        real = self.github

        def github(path, token, raw=False):
            out = real(path, token, raw)
            if raw:
                self.poll()                # the first track starts while the zip downloads
            return out
        updates.api.side_effect = github
        self.look()
        self.assertEqual(self.done, ["download"], "nothing is written or restarted")
        self.assertFalse(self.written())
        s = updates.status()
        self.assertEqual((s["waiting"], s["busy"], s["behind"]), (True, "", 1))

    def test_the_start_ends_after_its_window(self):
        self.now += updates.BOOT_WINDOW
        self.poll(playing=False)
        self.look(0)
        self.assertEqual(self.done, [], "later only a quiet moment applies it, and the page has never said it is silent")

    def quiet_minute(self):
        """The page played, then the listener paused: it keeps polling without playing=1."""
        self.poll()
        self.look()                        # the start is over: the page sounded
        self.assertEqual(self.done, [])
        for _ in range(updates.QUIET_FOR // updates.LOOK + 1):
            self.poll(playing=False)
            self.look()

    def test_a_quiet_minute_applies_it(self):
        self.quiet_minute()
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_music_that_goes_on_never_applies_it(self):
        self.poll()
        for _ in range(3 * updates.QUIET_FOR // updates.LOOK):
            self.poll()
            self.look()
        self.assertEqual(self.done, [])

    def test_a_key_command_postpones_the_quiet_moment(self):
        self.poll()
        self.look()
        for _ in range(updates.QUIET_FOR // updates.LOOK - 2):
            self.poll(playing=False)
            self.look()
        self.now += 5
        page_bus.key_command()             # e.g. a tap on the volume key right before the moment
        self.poll(playing=False)
        self.look(5)                       # a minute after the last sound: quiet but for the key
        self.assertEqual(self.done, [])
        self.poll(playing=False)
        self.look(updates.KEY_QUIET)
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_a_page_that_never_said_it_sounds_blocks_the_quiet_moment(self):
        self.poll()
        self.look()
        for _ in range(2 * updates.QUIET_FOR // updates.LOOK):
            self.poll(playing=False)
            self.poll("older page", playing=False)   # an older page, or one that cannot say: it may be playing
            self.look()
        self.assertEqual(self.done, [])
        page_bus.forget("older page")
        self.look()
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_a_page_whose_last_poll_is_old_blocks_the_quiet_moment(self):
        self.poll()
        while self.now < self.start + updates.QUIET_FOR:
            if self.now == self.start + updates.QUIET_FOR - updates.POLL_FRESH:
                self.poll(playing=False)   # its last poll for a while: a hung poll, or a page about to close
            self.look()
        # A minute after the last sound its last poll is POLL_FRESH old, and it is not yet closed.
        self.assertLess(updates.POLL_FRESH, page_bus.SEEN_FOR)
        self.assertEqual(self.done, [])
        self.now += 5
        self.poll(playing=False)
        self.look(5)
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_no_page_open_is_quiet_once_the_worker_has_watched_a_minute(self):
        self.poll()
        page_bus.forget("page")            # the window closed
        self.look()
        self.assertEqual(self.done, [])
        for _ in range(updates.QUIET_FOR // updates.LOOK - 1):
            self.look()
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_a_sleep_starts_the_quiet_clock_again(self):
        self.poll()
        self.look()
        for _ in range(3):
            self.poll(playing=False)
            self.look()
        self.look(3600)                    # the computer slept: the page's report is old, not a pause
        self.poll(playing=False)
        self.assertEqual(self.done, [])
        for _ in range(updates.QUIET_FOR // updates.LOOK - 1):
            self.poll(playing=False)
            self.look()
        self.assertEqual(self.done, [], "a minute of awake time has not passed yet")
        self.poll(playing=False)
        self.look()
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_nothing_applies_before_the_server_listens(self):
        # The database preparation runs before the server opens (#89): a page that keeps playing across a worker
        # restart gets no answer yet, so it cannot say that it plays.
        updates._clock.update(started=None, awake=None, looked=None)
        for _ in range(2 * updates.QUIET_FOR // updates.LOOK):
            self.look()
        self.assertEqual(self.done, [])
        updates.serving(self.root)
        self.look()
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_a_page_that_starts_to_sound_during_a_quiet_download_stops_the_write(self):
        real = self.github

        def github(path, token, raw=False):
            out = real(path, token, raw)
            if raw:
                self.poll()                # the listener resumes while the zip downloads
            return out
        updates.api.side_effect = github
        self.quiet_minute()
        self.assertEqual(self.done, ["download"], "nothing is written or restarted")
        self.assertEqual((updates.status()["waiting"], updates.status()["busy"]), (True, ""))

    def test_a_press_that_arrives_while_the_moment_is_decided_is_not_taken_over(self):
        # The listener presses the button while the update loop decides a quiet moment: the press keeps its own rule
        # (the next boundary while music plays), so the automatic path leaves it alone.
        self.poll()
        self.look()
        real_quiet = updates.quiet

        decided = []

        def quiet(now=None):
            out = real_quiet(now)
            if out:
                updates._state.update(pressed=True)
                decided.append(now)
            return out
        with mock.patch.object(updates, "quiet", side_effect=quiet):
            while not decided:
                self.poll(playing=False)
                self.look()
        self.assertEqual(self.done, [])
        self.assertEqual((updates.status()["waiting"], updates.status()["pressed"]), (True, True))
        self.look()                        # the press's own rule: no music for a minute, so it applies now
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_every_key_command_is_noted_volume_commands_too(self):
        import server
        handler = mock.Mock()
        for owner, cmd in ((None, "skip"), (mock.Mock(command=lambda parsed: (200, {"ok": True})), "volup")):
            with self.subTest(cmd), mock.patch.object(server.volume_owner, "running", return_value=owner), \
                 mock.patch.object(page_bus, "send", return_value=True):
                page_bus._key[0] = 0.0
                self.now += 1
                server.post_cmd(handler, {"cmd": cmd})
                self.assertEqual(page_bus.last_key(), self.now)

    def test_auto_core_off_waits_for_the_button(self):
        updates.save_settings({"auto_core": False})
        self.look()
        self.quiet_minute()
        self.assertEqual(self.done, [])


class AggressiveUpdates(TokenHarness):
    """#444: with the tray's «Агрессивные обновления» on, every update applies as soon as it is seen, mid-track too."""

    def setUp(self):
        super().setUp()
        updates.save_settings({"auto_core": False, "aggressive": True})
        updates._state.update(waiting=True)   # what auto() leaves after a check found this worker commit
        self.start = self.now
        updates._clock.update(started=self.start, awake=self.start, looked=self.start)   # as watch() leaves it
        (self.root / "player.html").write_text("A", encoding="utf-8")   # the page the old worker fits

    look = AutoCoreMoments.look
    poll = AutoCoreMoments.poll

    def test_a_worker_update_applies_at_once_while_music_plays(self):
        updates._state.update(self.fresh)
        self.poll()
        updates.check(self.root)
        self.assertEqual(self.done, ["download", "write", "restart"])
        self.assertTrue(updates.page_held(), "the open page keeps the old worker's page until the new worker (#455)")
        self.assertEqual(updates.page_snapshot()["page"][1], b"A")

    def test_nothing_applies_before_the_server_listens(self):
        updates._clock.update(started=None, awake=None, looked=None)   # the database is still being prepared
        updates._state.update(self.fresh)
        updates.check(self.root)
        updates._state["restart_due"] = True
        for _ in range(3):
            self.look()
        self.assertEqual(self.done, [])
        self.assertTrue(updates.status()["waiting"])
        updates.serving(self.root)
        updates._state["restart_due"] = False
        self.poll()
        self.look()
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_a_waiting_worker_update_applies_at_the_next_look_once_switched_on(self):
        updates.save_settings({"aggressive": False})
        self.poll()
        self.look()
        self.assertEqual(self.done, [], "off: it waits for the start or a quiet minute")
        updates.save_settings({"aggressive": True})
        self.poll()
        self.look()
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_a_press_while_music_plays_applies_at_once(self):
        updates._state.update(self.fresh)
        self.poll()
        updates.apply(self.root)
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_a_restart_that_failed_is_retried_mid_track_after_its_back_off(self):
        starts = []

        def restart_worker(*a):
            starts.append(self.now)
            if len(starts) == 1:
                raise OSError("no python")
        updates.restart_worker.side_effect = restart_worker
        self.poll()
        self.look()
        self.assertEqual(len(starts), 1)
        self.assertTrue(updates.status()["restart_due"])
        self.poll()
        self.look(updates.RETRY_FIRST - updates.LOOK - 1)
        self.assertEqual(len(starts), 1, "the back-off still holds")
        self.poll()
        self.look(updates.LOOK + 1)
        self.assertEqual(len(starts), 2, "no need to wait for silence")

    def test_a_newer_worker_update_waits_for_a_failed_restart_s_back_off(self):
        starts = []

        def restart_worker(*a):
            starts.append(self.now)
            raise OSError("no python")
        updates.restart_worker.side_effect = restart_worker
        self.poll()
        self.look()                                   # written, and the helper fails: back-off RETRY_FIRST
        self.assertEqual(len(starts), 1)
        updates._state.update(behind=1, latest_sha=B, restart=True, waiting=False)   # a check found a newer one
        updates.auto(self.root)
        self.poll()
        self.look()
        self.assertEqual(len(starts), 1, "no restart before the back-off ends, newer commit or not")
        self.poll()
        self.look(updates.RETRY_FIRST)
        self.assertEqual(len(starts), 2)

    def test_off_nothing_applies_mid_track(self):
        updates.save_settings({"aggressive": False})
        updates._state.update(self.fresh)
        self.poll()
        updates.check(self.root)
        updates.apply(self.root)
        for _ in range(20):
            self.poll()
            self.look()
        self.assertEqual(self.done, [])


class NeverStops(TokenHarness):
    """#386: one error never stops the updater for good. A round that raises is logged and the loop goes on; an
    unreadable token clears busy; a helper that does not start clears busy and is tried again at the next quiet
    moment; a failed check keeps an automatic update waiting; a press during a check is served when the check ends."""

    def setUp(self):   # as AutoCoreMoments: auto_core on, a worker commit waiting, the update loop started at self.now
        super().setUp()
        updates.save_settings({"auto_core": True})
        updates._state.update(waiting=True)
        updates._clock.update(started=self.now, awake=self.now, looked=self.now)

    look, poll = AutoCoreMoments.look, AutoCoreMoments.poll

    def test_a_round_that_raises_keeps_the_loop_going(self):
        rounds = []

        def check(root):
            rounds.append("check")
            raise RuntimeError("boom")

        def after_silence(root):
            rounds.append("after")
            if rounds.count("after") >= 3:
                raise SystemExit   # ends the loop's thread, which runs inline here
            raise ValueError("bang")
        with mock.patch.object(updates, "check", check), \
             mock.patch.object(updates, "after_silence", after_silence), \
             mock.patch.object(updates, "EVERY", updates.LOOK * 2), \
             mock.patch.object(updates.time, "sleep", lambda s: None):
            with self.assertRaises(SystemExit):
                updates.watch(self.root)
        self.assertEqual(rounds, ["check", "after", "after", "after"])
        logged = " ".join(str(c.args[0]) for c in updates._log.call_args_list)
        self.assertIn("check: RuntimeError: boom", logged)
        self.assertIn("after_silence: ValueError: bang", logged)

    def test_an_unreadable_token_clears_busy(self):
        with mock.patch.object(updates, "mode", side_effect=PermissionError("in use")):
            s = updates.check(self.root)
        self.assertEqual(s["busy"], "")
        self.assertIn("PermissionError", s["error"])
        self.assertEqual(updates.check(self.root)["busy"], "", "the next round checks again")

    def test_a_helper_that_does_not_start_is_tried_again_at_a_quiet_moment(self):
        starts = []

        def restart_worker(*a):
            starts.append(self.now)
            if len(starts) == 1:
                raise OSError("no python")
            self.done.append("restart")
        updates.restart_worker.side_effect = restart_worker
        self.look()                        # the player's start applies it, and the helper fails
        self.assertEqual(self.done, ["download", "write"])
        s = updates.status()
        self.assertEqual((s["busy"], s["restart_due"], s["behind"]), ("", True, 0))
        self.assertIn("restart: OSError: no python", s["error"])
        updates.check(self.root)           # the next check finds nothing newer, and still shows the restart to retry
        self.assertIn("restart: OSError: no python", updates.status()["error"])
        self.poll()                        # music starts: no restart in the middle of it, past its first wait too
        for _ in range(updates.RETRY_FIRST // updates.LOOK + 2):
            self.poll()
            self.look()
        self.assertEqual(len(starts), 1)
        for _ in range(updates.QUIET_FOR // updates.LOOK + 1):
            self.poll(playing=False)
            self.look()
        self.assertEqual(self.done, ["download", "write", "restart"], "nothing is downloaded or written again")
        s = updates.status()
        self.assertEqual((s["busy"], s["restart_due"], s["error"]), ("restart", False, ""))

    def test_a_helper_that_fails_at_the_start_is_tried_again_while_the_start_lasts(self):
        starts = []

        def restart_worker(*a):
            starts.append(self.now)
            if len(starts) == 1:
                raise OSError("no python")
            self.done.append("restart")
        updates.restart_worker.side_effect = restart_worker
        self.look()
        self.poll(playing=False)           # the window is open and its first track has not started yet
        self.look()
        self.assertEqual(len(starts), 1, "not tried again at once")
        self.poll(playing=False)
        self.look(updates.RETRY_FIRST)
        self.assertEqual(self.done, ["download", "write", "restart"])

    def fail_restarts(self):
        starts = []

        def restart_worker(*a):
            starts.append(self.now)
            raise OSError("no python")
        updates.restart_worker.side_effect = restart_worker
        return starts

    def test_a_helper_that_keeps_failing_is_tried_ever_less_often(self):
        starts = self.fail_restarts()
        self.look()                        # the start: written, and the helper fails
        for _ in range(4000 // updates.LOOK):   # no page open: quiet all the time
            self.look()
        waits = [b - a for a, b in zip(starts, starts[1:])]
        first = updates.RETRY_FIRST
        self.assertEqual([round(w / updates.LOOK) * updates.LOOK for w in waits[:5]],
                         [first, 2 * first, 4 * first, 8 * first, updates.EVERY])
        self.assertTrue(all(w <= updates.EVERY + updates.LOOK for w in waits))
        self.assertTrue(updates.status()["restart_due"])
        self.assertIn("restart: OSError", updates.status()["error"])

    def test_a_new_restart_that_fails_waits_the_first_wait_again(self):
        starts = self.fail_restarts()
        self.look()
        for _ in range(2000 // updates.LOOK):
            self.look()                    # several failed retries: the wait grew to EVERY
        self.assertGreater(updates._state["restart_tries"], 3)
        updates._state.update({k: v for k, v in self.fresh.items() if not k.startswith("restart_")})   # a newer worker commit
        before = len(starts)
        updates.apply(self.root)           # the button, with no music: it applies, and its restart fails again
        self.assertEqual(len(starts), before + 1)
        for _ in range(updates.RETRY_FIRST // updates.LOOK):
            self.look()
        self.assertEqual(len(starts), before + 2, "tried again after RETRY_FIRST, not after EVERY")

    def test_a_restart_due_does_not_hold_page_writes_back(self):
        (self.root / "player.html").write_text("A", encoding="utf-8")   # the page the old worker fits
        self.fail_restarts()
        self.look()
        self.assertTrue(updates.status()["restart_due"])
        self.done.clear()
        C = "c" * 40
        real = self.github

        def github(path, token, raw=False):   # main moved on with a page-only commit
            if path == "commits/main":
                return {"sha": C, "commit": {"message": "new look"}}
            if path == f"compare/{B}...{C}":
                return {"ahead_by": 1, "commits": [{"commit": {"message": "new look"}}],
                        "files": [{"filename": "player.html"}]}
            if path == f"zipball/{C}" and raw:
                self.done.append("download")
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as z:
                    z.writestr(f"bezvozni-adhd-player-{C[:7]}/player.html", "C")
                return buf.getvalue()
            return real(path, token, raw)
        updates.api.side_effect = github
        (self.root / ".source-sha").write_text(B, encoding="utf-8")   # what the failed restart's update wrote
        s = updates.check(self.root)
        self.assertEqual(self.done, ["download", "write"], "auto_web applies it, and nothing restarts mid-way")
        self.assertEqual((s["behind"], s["restart_due"]), (0, True))
        self.assertIn("restart: OSError", s["error"], "the restart still to retry stays shown")
        self.assertTrue(updates.page_held(), "the page keeps the old worker's files until the restart (#455)")

    def test_no_thread_for_the_helper_does_not_leave_it_busy(self):
        real = updates.threading.Thread.side_effect

        def thread(*args, **kwargs):
            if kwargs.get("target") is updates._restart:
                raise RuntimeError("can't start new thread")
            return real(*args, **kwargs)
        updates.threading.Thread.side_effect = thread
        self.look()
        s = updates.status()
        self.assertEqual((s["busy"], s["restart_due"]), ("", True))
        self.assertIn("RuntimeError", s["error"])

    def test_a_failed_check_keeps_an_automatic_update_waiting(self):
        self.poll()
        self.look()                        # the start is over; the update waits for a quiet moment
        self.offline = True
        s = updates.check(self.root)
        self.assertTrue(s["error"])
        self.assertTrue(s["waiting"], "the commit the last check saw is still known")
        self.offline = False
        for _ in range(updates.QUIET_FOR // updates.LOOK + 1):
            self.poll(playing=False)
            self.look()
        self.assertEqual(self.done, ["download", "write", "restart"])

    def test_a_press_during_a_check_is_served_when_it_ends(self):
        updates.save_settings({"auto_core": False})
        updates._state.update(waiting=False, behind=0, latest_sha="", restart=False, files=[])
        replies = []
        real = self.github

        def github(path, token, raw=False):
            if path == "commits/main" and not replies:
                replies.append(updates.apply(self.root))   # "Обновить сейчас" while the check runs
            return real(path, token, raw)
        updates.api.side_effect = github
        updates.check(self.root)
        self.assertEqual(replies[0]["busy"], "check", "the press is answered at once")
        self.assertEqual(self.done, ["download", "write", "restart"], "and served on what the check found")
        self.assertEqual(updates.status()["busy"], "restart")

    def test_a_press_during_a_check_that_finds_nothing_does_nothing(self):
        updates.save_settings({"auto_core": False})
        updates._state.update(waiting=False, current=B[:7], latest=B[:7], behind=0, restart=False, files=[])
        (self.root / ".source-sha").write_text(B, encoding="utf-8")   # the folder already holds main
        real = self.github

        def github(path, token, raw=False):
            if path == "commits/main":
                updates._state["queued"] = True   # a press arrived while this check ran
            return real(path, token, raw)
        updates.api.side_effect = github
        updates.check(self.root)
        self.assertEqual(self.done, [], "nothing is downloaded or written again")


class History(TokenHarness):
    """#401 (U23 of the plan in #330): every update leaves lines in cache/update/history.jsonl, and /api/update shows
    the commit this worker loaded, the last lines, and the last restart put together. Every write is best effort."""

    def setUp(self):
        super().setUp()
        updates._clock.update(started=self.now, awake=self.now, looked=self.now)
        patches = [mock.patch.dict(updates._loaded, sha="", at=0.0, sounded=False),
                   mock.patch.dict(updates._tail, key=None, lines=[])]
        for p in patches:
            p.start(); self.addCleanup(p.stop)

    look, poll = AutoCoreMoments.look, AutoCoreMoments.poll

    def lines(self):
        return updates.history(self.root)

    def events(self):
        return [line["event"] for line in self.lines()]

    def test_each_trigger_is_named(self):
        def press_now():
            updates.apply(self.root)

        def press_at_boundary():
            self.playing()
            updates.apply(self.root)
            updates.track_boundary(self.root)

        def press_after_silence():
            self.playing()
            updates.apply(self.root)
            self.look(page_bus.PLAYED_FOR + 1)

        def boot():
            updates.save_settings({"auto_core": True})
            updates._state.update(waiting=True)
            self.look()

        def quiet():
            updates.save_settings({"auto_core": True})
            updates._state.update(waiting=True)
            self.poll()                     # the start is over: a page has sounded
            for _ in range(updates.QUIET_FOR // updates.LOOK + 1):
                self.poll(playing=False)
                self.look()

        def auto_web():
            updates._state.update(files=["ui/queue-view.js"], restart=False)
            updates.auto(self.root)
        cases = [(press_now, "press", "worker"), (press_at_boundary, "press_boundary", "worker"),
                 (press_after_silence, "press_silence", "worker"), (boot, "boot", "worker"),
                 (quiet, "quiet", "worker"), (auto_web, "auto_web", "page")]
        for run, trigger, kind in cases:
            with self.subTest(trigger):
                shutil.rmtree(self.root / "cache", ignore_errors=True)
                updates._state.update(self.fresh)
                updates._clock.update(started=self.now, awake=self.now, looked=self.now)
                page_bus._heard.clear()
                page_bus._seen.clear()
                page_bus._sounded[0] = False
                updates.save_settings({"auto_core": False})
                run()
                applied = [line for line in self.lines() if line["event"] == "applied"]
                self.assertEqual(len(applied), 1, self.lines())
                line = applied[0]
                self.assertEqual((line["trigger"], line["kind"], line["restart"], line["from"], line["to"],
                                  line["mode"]), (trigger, kind, kind == "worker", A[:7], B[:7], "token"))

    def test_an_update_of_docs_alone_is_of_no_kind(self):
        updates._state.update(files=["dev/SPEC.md"], restart=False)
        updates.auto(self.root)
        self.assertEqual(self.lines()[-1]["kind"], "none")

    def test_an_update_that_waits_or_fails_says_so(self):
        updates.save_settings({"auto_core": True})
        updates._state.update(waiting=True)
        real = self.github

        def github(path, token, raw=False):
            out = real(path, token, raw)
            if raw:
                self.poll()                 # music starts while the zip downloads
            return out
        updates.api.side_effect = github
        self.look()
        self.assertEqual(self.lines()[-1]["event"], "deferred")
        self.assertEqual((self.lines()[-1]["trigger"], self.lines()[-1]["to"]), ("boot", B[:7]))
        updates.api.side_effect = self.github
        self.offline = True
        page_bus._heard.clear()             # the music stopped: a press applies at once
        updates.apply(self.root)
        line = self.lines()[-1]
        self.assertEqual((line["event"], line["trigger"], line["error"]), ("failed", "press", "OSError: offline"))

    def test_a_restart_that_fails_and_its_retry_are_recorded(self):
        updates.save_settings({"auto_core": True})
        updates._state.update(waiting=True)
        tries = []

        def restart_worker(*a):
            tries.append(1)
            if len(tries) == 1:
                raise OSError("no python")
            self.done.append("restart")
        updates.restart_worker.side_effect = restart_worker
        self.look()                         # the start: written, and the helper fails
        self.look(updates.RETRY_FIRST)      # still the player's start: tried again
        self.assertEqual(self.events(), ["applied", "restart_failed", "restart_retry"])
        failed, retry = self.lines()[1:]
        self.assertEqual((failed["tries"], failed["error"]), (1, "restart: OSError: no python"))
        self.assertEqual((retry["trigger"], retry["tries"]), ("boot", 1))
        self.assertEqual(updates.status(self.root)["last_restart"]["retries"], 1)

    def test_a_history_that_cannot_be_written_never_stops_the_update(self):
        (self.root / "cache").write_text("not a folder")   # cache/update cannot be made
        s = updates.apply(self.root)
        self.assertEqual(self.done, ["download", "write", "restart"])
        self.assertEqual((s["busy"], s["behind"]), ("restart", 0))
        self.assertEqual(updates.status(self.root)["history"], [])
        with mock.patch.object(updates.json, "dumps", side_effect=TypeError("odd value")):
            updates.record("applied", self.root)   # whatever fails inside, nothing is raised

    def test_serving_records_the_loaded_commit_and_the_first_sound(self):
        (self.root / ".source-sha").write_text(A, encoding="utf-8")
        updates.serving(self.root)
        start = self.now
        s = updates.status(self.root)
        self.assertEqual(s["loaded_sha"], A[:7])
        self.assertEqual((s["history"][-1]["event"], s["history"][-1]["sha"]), ("serving", A[:7]))
        self.now += 4
        self.poll()                         # the first track sounds 4 s after the worker began to serve
        self.look(6)
        self.poll()
        self.look()
        sounds = [line for line in self.lines() if line["event"] == "first_sound"]
        self.assertEqual(len(sounds), 1, "only the first sound")
        self.assertEqual((sounds[0]["at"], sounds[0]["after"]), (round(start + 4, 1), 4.0))

    def test_no_first_sound_is_recorded_before_the_worker_serves(self):
        self.poll()
        self.look()
        self.assertEqual(self.events(), [])

    def test_a_page_heard_just_before_serving_counts_as_heard_at_once(self):
        self.poll()                         # the server listens a moment before serving() runs
        self.now += 0.5
        updates.serving(self.root)
        self.look()
        sound = self.lines()[-1]
        self.assertEqual((sound["event"], sound["after"], sound["at"]), ("first_sound", 0.0, round(self.now - updates.LOOK, 1)))

    def test_a_new_worker_records_its_own_first_sound(self):
        updates.serving(self.root)
        self.poll()
        self.look()
        updates.serving(self.root)          # as a new worker starts with page_bus fresh
        page_bus._sounded[0] = False
        self.poll()
        self.look()
        self.assertEqual(self.events(), ["serving", "first_sound", "serving", "first_sound"])

    def test_the_last_restart_is_put_together_from_its_lines(self):
        lines = [{"at": 50.0, "event": "applied", "restart": True, "from": "old", "to": "a", "trigger": "boot"},
                 {"at": 60.0, "event": "serving", "sha": "a"},
                 {"at": 100.0, "event": "applied", "restart": True, "from": "a", "to": "b", "trigger": "quiet"},
                 {"at": 100.5, "event": "restart_failed", "tries": 1},
                 {"at": 161.0, "event": "restart_retry", "trigger": "quiet", "tries": 1},
                 {"at": 162.0, "event": "exit", "pid": 7},
                 {"at": 169.5, "event": "serving", "sha": "b"},
                 {"at": 170.0, "event": "helper", "ok": True},   # the helper writes after the new worker answers
                 {"at": 175.0, "event": "first_sound", "after": 5.5},
                 {"at": 300.0, "event": "applied", "restart": False, "from": "b", "to": "c", "trigger": "auto_web"}]
        self.assertEqual(updates.last_restart(lines), {
            "from": "a", "to": "b", "trigger": "quiet", "applied_at": 100.0, "retries": 1, "exit_at": 162.0,
            "serving_at": 169.5, "helper_ok": True, "first_sound_at": 175.0, "down": 7.5})
        self.assertEqual(updates.last_restart(lines[:4]), {"from": "a", "to": "b", "trigger": "quiet",
                                                           "applied_at": 100.0, "retries": 1})
        self.assertEqual(updates.last_restart(lines[-1:]), {})

    def test_a_history_that_cannot_be_read_never_stops_the_update_menu(self):
        with mock.patch.object(updates, "last_restart", side_effect=OverflowError("odd")):
            s = updates.status(self.root)
        self.assertEqual((s["history"], s["last_restart"], s["mode"]), ([], {}, "token"))

    def test_an_error_text_with_unusual_line_breaks_keeps_its_line(self):
        for text in ("OSError: x\u2028y", "OSError: x\x85y", "OSError: x\ry"):
            updates.record("failed", self.root, error=text)
        path = self.root / "cache" / "update" / "history.jsonl"
        path.write_bytes(path.read_bytes().replace(b"}\n", b"}\r\n"))   # as text mode writes it on Windows
        self.assertEqual([line["error"] for line in self.lines()], ["OSError: x\u2028y", "OSError: x\x85y", "OSError: x\ry"])

    def test_a_line_that_starts_right_at_the_cut_is_kept(self):
        updates.record("applied", self.root, n=0)
        size = (self.root / "cache" / "update" / "history.jsonl").stat().st_size
        for n in range(1, 6):
            updates.record("applied", self.root, n=n)
        with mock.patch.object(updates, "HISTORY_TAIL", 3 * size):   # all lines have the same length
            self.assertEqual([line["n"] for line in self.lines()], [3, 4, 5])

    def test_an_error_text_that_cannot_be_written_as_utf8_keeps_its_line(self):
        updates.record("failed", self.root, error="OSError: C:/x\ud800.mp3")
        self.assertEqual(self.lines()[-1]["error"], "OSError: C:/x?.mp3")

    def test_status_shows_the_last_five_lines(self):
        for n in range(8):
            updates.record("applied", self.root, n=n)
        s = updates.status(self.root)
        self.assertEqual([line["n"] for line in s["history"]], [3, 4, 5, 6, 7])
        self.assertEqual(s["last_restart"], {})

    def test_the_file_moves_aside_when_it_grows_and_a_bad_line_is_skipped(self):
        path = self.root / "cache" / "update" / "history.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text('{"at": 1, "event": "applied"}\nnot json\n{"at": NaN, "event": "odd"}\n'
                        + '[' * 5000 + '\n{"event": "no time"}\n{"at": 1e400, "event": "too big"}\n{"at": 2, "event": "x", "took": -1e999}\n'
                        + '{"at": true, "event": "a flag"}\n{"at": 1' + '0' * 400 + ', "event": "huge int"}\n'
                        + '{"at": 3, "event": "exit", "pid": 1' + '0' * 16 + '}\n'
                        + '{"at": -1.7e308, "event": "exit"}\n{"at": 4, "event": "x\\ud800"}\n'
                        + '{"at": 5, "event": "deep", "n": ' + '[' * 150 + ']' * 150 + '}\n', encoding="utf-8")
        self.assertEqual(self.events(), ["applied"])
        with mock.patch.object(updates, "HISTORY_MAX", 10):
            updates.record("serving", self.root)
        self.assertTrue(path.with_name("history.jsonl.old").is_file())
        self.assertEqual(self.events(), ["serving"])

    def test_only_the_end_of_a_long_file_is_read(self):
        with mock.patch.object(updates, "HISTORY_TAIL", 200):
            for n in range(50):
                updates.record("applied", self.root, n=n)
            seen = self.lines()
        self.assertLess(len(seen), 10)
        self.assertEqual(seen[-1]["n"], 49)
        self.assertEqual([line["n"] for line in seen], list(range(50 - len(seen), 50)), "no cut first line")


class Classify(unittest.TestCase):
    def test_restart_needed_only_for_worker_code(self):
        self.assertFalse(updates.needs_restart(["player.html", "README.md", "test_player.cjs", "app/icon.svg", "ui/algo-panel.js",
                                                "test_updates.py", "tests/paths.py", "tests/queue/__init__.py", "docs/x.md", ".github/workflows/a.yml"]))
        self.assertTrue(updates.needs_restart(["player.html", "music.py"]))
        self.assertTrue(updates.needs_restart(["desktop/windows/hotkeys/keys.py"]))
        self.assertTrue(updates.needs_restart(["requirements.txt"]))

    def test_each_kind_of_file_has_its_class(self):
        # #393 (U6 of the plan in #330): the exe's own sources, docs, tests and CI need nothing of a running player;
        # the page swaps in place; everything else, an unknown kind of file included, is worker code.
        cases = {
            "none": ["desktop/windows/exe/Frame.cs", "desktop/windows/exe/build.py", "desktop/windows/exe/README.md",
                     "desktop/windows/exe/runtime-requirements.txt", "desktop/windows/exe/admin_keys_helper.c",
                     "README.md", "AGENTS.md", "sources/README.md", "docs/adr/0010-module-map.md", "dev/SPEC.md",
                     "dev/vite/vite.config.mjs", "tests/visual/package.json", "test_player.cjs",
                     ".github/workflows/tests.yml", "experiments/lab/index.py", ".gitignore", ".gitattributes"],
            "page": ["player.html", "ui/algo-panel.js", "app/icon.svg", "app/manifest.json"],
            "worker": ["music.py", "track_media/videos.py", "sources/ytm_home.py", "rules/x.yaml", "platforms/a.json",
                       "requirements.txt", "jev_recording_v1.json", "desktop/windows/hotkeys/keys.py",
                       "desktop/windows/runtime-lock.json", "desktop/windows/volume.py",
                       "desktop/windows/install-startup.ps1", "LICENSE", "styles.css", "newfolder/data.bin"],
        }
        for kind, paths in cases.items():
            for path in paths:
                with self.subTest(path):
                    self.assertEqual(updates.classify(path), kind)

    def test_every_tracked_file_has_a_class_that_fits_it(self):
        # Worker code is never taken for docs: every tracked .py outside tests, dev, experiments and the exe's build
        # script, and every file of the worker's data folders, needs a restart.
        tracked = subprocess.run(["git", "ls-files"], cwd=Path(updates.__file__).resolve().parent, capture_output=True,
                                 text=True, check=True).stdout.splitlines()
        self.assertGreater(len(tracked), 100)
        # Written out here, not read from updates: what a developer or CI runs, and the exe's build script.
        not_loaded = ("tests/", "dev/", "experiments/", ".github/", "desktop/windows/exe/build.py")
        for path in tracked:
            kind = updates.classify(path)
            loaded = (path.endswith(".py") and not path.startswith(not_loaded)
                      and not path.rsplit("/", 1)[-1].startswith("test_")) \
                or path.startswith(("rules/", "sources/", "platforms/", "volume/", "selection/", "track_media/"))
            if loaded and not path.endswith(".md"):
                with self.subTest(path):
                    self.assertEqual(kind, "worker")


class Zipball(unittest.TestCase):
    def test_data_folders_are_never_written(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("bezvozni-adhd-player-abc/player.html", "new")
            z.writestr("bezvozni-adhd-player-abc/sources/a.py", "new")
            z.writestr("bezvozni-adhd-player-abc/state/secret.txt", "bad")
            z.writestr("bezvozni-adhd-player-abc/cache/x", "bad")
            z.writestr("bezvozni-adhd-player-abc/../evil", "bad")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "player"
            (root / "state").mkdir(parents=True)
            (root / "state" / "secret.txt").write_text("mine")
            n = updates.write_tree(zipfile.ZipFile(buf), root)
            self.assertEqual(n, 2)
            self.assertEqual((root / "player.html").read_text(), "new")
            self.assertEqual((root / "state" / "secret.txt").read_text(), "mine")
            self.assertFalse((root / "cache").exists())
            self.assertFalse((Path(d) / "evil").exists())

    def test_only_files_that_changed_are_written(self):
        # #397: an unchanged file keeps its modification time, so the open page does not swap to the same code.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("bezvozni-adhd-player-abc/player.html", "same page")
            z.writestr("bezvozni-adhd-player-abc/ui/queue-view.js", "same block")
            z.writestr("bezvozni-adhd-player-abc/music.py", "new worker")
            z.writestr("bezvozni-adhd-player-abc/docs/a.md", "same length!")
            z.writestr("bezvozni-adhd-player-abc/new.py", "added")
            z.writestr("bezvozni-adhd-player-abc/rules/a.txt", "a longer text now")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "player"
            (root / "ui").mkdir(parents=True)
            (root / "docs").mkdir()
            (root / "rules").mkdir()
            old = {"player.html": "same page", "ui/queue-view.js": "same block", "music.py": "old worker",
                   "docs/a.md": "other text!!", "rules/a.txt": "short"}
            for name, text in old.items():
                (root / name).write_text(text)
                os.utime(root / name, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
            n = updates.write_tree(zipfile.ZipFile(buf), root)
            self.assertEqual(n, 4, "music.py and docs/a.md (same size, other bytes), rules/a.txt (other size), new.py")
            for name in ("player.html", "ui/queue-view.js"):
                self.assertEqual((root / name).stat().st_mtime_ns, 1_000_000_000_000_000_000, name)
            for name, text in (("music.py", "new worker"), ("docs/a.md", "same length!"), ("new.py", "added"),
                               ("rules/a.txt", "a longer text now")):
                self.assertEqual((root / name).read_text(), text)
            self.assertNotEqual((root / "music.py").stat().st_mtime_ns, 1_000_000_000_000_000_000)
            self.assertEqual(sorted(p.name for p in root.rglob("*.update")), [])

    def test_token_mode_needs_a_token_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "player"
            root.mkdir()
            self.assertEqual(updates.mode(root), "none")
            (Path(d) / "github-token.txt").write_text("﻿github_pat_x\n", encoding="utf-8")
            self.assertEqual(updates.mode(root), "token")
            (root / ".payload-id").write_text("eb9c15643a24-dirty-2026")
            self.assertEqual(updates.source_sha(root), "eb9c15643a24")


class Packages(unittest.TestCase):
    """ADR-0005: the exe carries no packages, so an update that changes the lock installs them at the restart."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "player"
        self.python = self.root / "runtime" / "python"
        (self.root / "desktop" / "windows").mkdir(parents=True)
        self.python.mkdir(parents=True)
        self.lock = self.root / "desktop" / "windows" / "runtime-lock.json"
        self.lock.write_text(json.dumps(dict(packages=["new"])))
        # A stand-in for desktop/windows/runtime_packages.py that records how it was called.
        (self.root / "desktop" / "windows" / "runtime_packages.py").write_text(
            "import json\n"
            "from pathlib import Path\n"
            "def lock_id(path): return 'id-of-' + Path(path).read_text()\n"
            "def sync(lock, site, marker):\n"
            "    calls = Path(lock).with_name('calls.json')\n"
            "    if Path(lock).with_name('offline').exists(): raise OSError('offline')\n"
            "    calls.write_text(json.dumps([str(lock), str(site), str(marker)]))\n"
            "    Path(marker).write_text(lock_id(lock))\n"
            "    return [dict(name='new', version='1.0')]\n")
        self.calls = self.root / "desktop" / "windows" / "calls.json"
        quiet = mock.patch.object(updates, "_log")
        self.log = quiet.start()
        self.addCleanup(quiet.stop)

    def sync(self, python=None):
        return updates.sync_packages(python or self.python / "pythonw.exe", self.root)

    def test_a_changed_lock_is_installed_into_the_exes_own_python(self):
        self.assertEqual(self.sync(), 1)
        self.assertEqual(json.loads(self.calls.read_text()),
                         [str(self.lock), str(self.python / "Lib" / "site-packages"), str(self.python / ".runtime-lock")])
        self.assertIn("new 1.0", self.log.call_args.args[0])
        self.calls.unlink()
        self.assertEqual(self.sync(), 0, "the same lock again: nothing to do")
        self.assertFalse(self.calls.exists())

    def test_a_developers_python_is_never_touched(self):
        elsewhere = Path(self.tmp.name) / "Python311"
        elsewhere.mkdir()
        self.assertEqual(self.sync(elsewhere / "python.exe"), 0)
        self.assertFalse(self.calls.exists())

    def test_a_failed_installation_does_not_stop_the_restart(self):
        (self.root / "desktop" / "windows" / "offline").write_text("")
        self.assertEqual(self.sync(), 0)
        self.assertIn("packages not updated: OSError: offline", self.log.call_args.args[0])

    def test_the_restart_helper_installs_before_the_worker_starts_and_holds_the_lock_meanwhile(self):
        import desktop
        order = []
        lock = self.root / "cache" / "worker.lock"

        def packages(root, log):
            order.append(("packages", desktop.is_locked(str(lock))))
        with mock.patch.object(updates, "sync_packages", side_effect=packages), \
             mock.patch.object(updates, "_pid_alive", return_value=False), \
             mock.patch.object(updates, "_start_worker", side_effect=lambda log, root: order.append("worker")):
            updates._restart_main("1", root=self.root, log=lambda msg: None)
        self.assertEqual(order, [("packages", True), "worker"], "nothing else starts a worker on half-installed packages")
        self.assertFalse(desktop.is_locked(str(lock)), "the lock is free again for the new worker")


class WorkerStart(unittest.TestCase):
    """The restart helper's start of the new worker (updates._start_worker, #374), with Popen and /api/ping stood in."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "player"
        (self.root / "cache").mkdir(parents=True)
        self.children, self.lines, self.answers = [], [], []
        self.codes = []          # what each started child's poll() says, one list per child
        self.clock = [0.0]

        def popen(argv, **kwargs):
            child = mock.Mock(pid=4000 + len(self.children), kwargs=kwargs, argv=argv)
            codes = iter(self.codes[len(self.children)] if len(self.codes) > len(self.children) else [])
            child.poll.side_effect = lambda: next(codes, None)
            self.children.append(child)
            return child

        def sleep(seconds):
            self.clock[0] += seconds
        patches = [mock.patch.object(updates.subprocess, "Popen", side_effect=popen),
                   mock.patch.object(updates, "_ping", side_effect=lambda: self.answers.pop(0) if self.answers else None),
                   mock.patch.object(updates, "time", mock.Mock(sleep=sleep, monotonic=lambda: self.clock[0]))]
        for p in patches:
            p.start(); self.addCleanup(p.stop)

    def start(self):
        return updates._start_worker(self.lines.append, self.root)

    def test_its_std_handles_stay_as_the_exe_leaves_them(self):
        # A redirected handle gives a pythonw worker a stdout, which turns off cache/worker.err and the hidden consoles
        # of its child processes (worker._prepare_process, desktop.hide_child_consoles).
        self.answers = [{"pid": 4000, "root": str(self.root)}]
        self.assertTrue(self.start())
        kwargs = self.children[0].kwargs
        self.assertFalse({"stdin", "stdout", "stderr"} & set(kwargs), kwargs)
        self.assertEqual(self.children[0].argv[-2:], [str(self.root / "music.py"), "ensure-worker"])

    def test_only_this_folders_worker_with_the_new_pid_counts(self):
        self.answers = [{"pid": 4000, "root": str(self.root.parent / "other")}, {"pid": 99, "root": str(self.root)},
                        None, {"pid": 4000, "root": str(self.root / "cache" / "..")}]
        self.assertTrue(self.start())
        self.assertEqual(self.answers, [], "every earlier answer was another worker's")
        self.assertEqual(len(self.children), 1)
        self.assertIn("restart: the new worker answers", self.lines)

    def test_a_clean_exit_with_the_lock_held_means_another_worker_runs(self):
        import desktop
        self.codes = [[None, 0]]
        with mock.patch.object(desktop, "is_locked", return_value=True):
            self.assertTrue(self.start())
        self.assertEqual(len(self.children), 1, "no second start beside a running worker")

    def test_a_clean_exit_with_no_lock_is_not_tried_again(self):
        import desktop
        self.codes = [[0]]
        with mock.patch.object(desktop, "is_locked", return_value=False):
            self.assertFalse(self.start())
        self.assertEqual(len(self.children), 1)

    def test_a_slow_start_is_left_running(self):
        self.assertFalse(self.start())
        self.assertEqual(len(self.children), 1)
        self.children[0].kill.assert_not_called()
        self.children[0].terminate.assert_not_called()
        self.assertGreaterEqual(self.clock[0], updates.START_WAIT)

    def test_a_start_that_cannot_run_counts_as_a_failed_try(self):
        real = updates.subprocess.Popen.side_effect
        calls = []

        def popen(argv, **kwargs):
            calls.append(argv)
            if len(calls) == 1:
                raise PermissionError("pythonw.exe is in use")
            return real(argv, **kwargs)
        updates.subprocess.Popen.side_effect = popen
        self.answers = [{"pid": 4000, "root": str(self.root)}]
        self.assertTrue(self.start())
        self.assertEqual(len(calls), 2)

    def test_errors_around_the_lock_and_the_packages_still_start_the_worker(self):
        import desktop
        held = mock.Mock()
        for case in ("looking at the old worker", "the packages step"):
            with self.subTest(case):
                self.children.clear()
                self.answers = [{"pid": 4000, "root": str(self.root)}]
                with mock.patch.object(updates, "_pid_alive",
                                       side_effect=OSError("access") if case.startswith("looking") else lambda pid: False), \
                     mock.patch.object(desktop, "is_locked", return_value=False), \
                     mock.patch.object(desktop, "single_instance", return_value=held), \
                     mock.patch.object(desktop, "unlock_handle"), \
                     mock.patch.object(updates, "sync_packages",
                                       side_effect=RuntimeError("broken lock file") if case.endswith("step") else None):
                    self.assertTrue(updates._restart_main("1", root=self.root, log=self.lines.append))
                self.assertEqual(len(self.children), 1)

    def test_a_lock_file_that_cannot_be_opened_still_starts_the_worker(self):
        import desktop
        with mock.patch.object(updates, "_pid_alive", return_value=False), \
             mock.patch.object(desktop, "is_locked", return_value=False), \
             mock.patch.object(desktop, "single_instance", side_effect=PermissionError("in use")), \
             mock.patch.object(updates, "sync_packages") as packages:
            self.answers = [{"pid": 4000, "root": str(self.root)}]
            self.assertTrue(updates._restart_main("1", root=self.root, log=self.lines.append))
        packages.assert_not_called()
        self.assertEqual(len(self.children), 1)


if __name__ == "__main__":
    unittest.main()
