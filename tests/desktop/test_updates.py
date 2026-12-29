"""Updates from main shown in the exe's title bar: git checkout mode, token mode, settings, auto-apply rules, zipball
writing."""
import io, json, subprocess, tempfile, threading, unittest, zipfile
from pathlib import Path
from unittest import mock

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
                   mock.patch.object(updates, "restart_worker", lambda *a, **k: None)]
        for p in patches:
            p.start(); self.addCleanup(p.stop)
        updates._state.update(behind=0, subjects=[], files=[], error="", busy="", waiting=False, restart=False)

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

    def test_worker_change_waits_for_the_button_by_default(self):
        self.push("music.py", "v2", "faster start")
        s = updates.check(self.root)
        self.assertEqual((s["behind"], s["subjects"], s["restart"]), (1, ["faster start"], True))
        self.assertEqual((self.root / "music.py").read_text(), "v1")
        updates.track_boundary(self.root)   # auto_core is off: a track end changes nothing
        self.assertEqual((self.root / "music.py").read_text(), "v1")
        updates.apply(self.root)            # the title bar's button
        self.assertEqual((self.root / "music.py").read_text(), "v2")

    def test_auto_core_applies_at_the_next_track_boundary(self):
        updates.save_settings({"auto_core": True})
        self.push("music.py", "v2", "faster start")
        updates.check(self.root)
        self.assertTrue(updates.status()["waiting"])
        self.assertEqual((self.root / "music.py").read_text(), "v1")
        real_thread = updates.threading.Thread

        def run_apply_inline(*args, **kwargs):
            # Only the update thread runs inline. Every other thread stays real: on Windows,
            # subprocess.run reads git's output with threads of its own.
            if kwargs.get("target") is updates.apply:
                return mock.Mock(start=lambda: updates.apply(*kwargs.get("args", ())))
            return real_thread(*args, **kwargs)
        with mock.patch.object(updates.threading, "Thread", side_effect=run_apply_inline):
            updates.track_boundary(self.root)
        self.assertEqual((self.root / "music.py").read_text(), "v2")

    def test_track_boundary_is_reported_for_the_exe_swap(self):
        before = updates.status()["boundary_at"]
        updates.track_boundary(self.root)
        self.assertGreater(updates.status()["boundary_at"], before)

    def test_auto_web_off_leaves_the_page_alone(self):
        updates.save_settings({"auto_web": False})
        self.push("player.html", "v2", "new look")
        self.assertEqual(updates.check(self.root)["behind"], 1)
        self.assertEqual((self.root / "player.html").read_text(), "v1")
        self.assertEqual(updates.status()["settings"], {"auto_web": False, "auto_core": False, "auto_exe": False})

    def test_a_busy_update_still_answers_with_the_settings(self):
        # The exe keeps the POST reply as its update state: without "settings" its menu shows every box unchecked.
        updates.save_settings({"auto_core": True})
        updates._state["busy"] = "check"
        self.addCleanup(updates._state.update, busy="")
        for action, reply in (("check", updates.check(self.root)), ("apply", updates.apply(self.root))):
            with self.subTest(action):
                self.assertEqual(reply["busy"], "check")
                self.assertEqual(reply["settings"], {"auto_web": True, "auto_core": True, "auto_exe": False})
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
                   mock.patch.object(updates, "api", side_effect=self.github)]
        for p in patches:
            p.start(); self.addCleanup(p.stop)
        fresh = dict(latest="", latest_sha="", behind=0, subjects=[], files=[], error="", busy="", waiting=False, restart=False)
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
        # After a worker restart the exe's menu still shows the old worker's "Обновить сейчас" for a few seconds.
        self.push(B, "faster start", {"music.py": "B"})
        self.offline = True
        s = updates.apply(self.root)
        self.assertEqual((s["error"], s["busy"]), ("OSError: offline", ""))
        self.assertEqual((self.read("music.py"), self.read(".source-sha")), ("A", A))
        self.offline = False
        s = updates.apply(self.root)
        self.assertEqual((self.read("music.py"), self.read(".source-sha"), s["busy"]), ("B", B, "restart"))
        self.assertTrue(self.restarted.wait(5))


class Classify(unittest.TestCase):
    def test_restart_needed_only_for_worker_code(self):
        self.assertFalse(updates.needs_restart(["player.html", "README.md", "test_player.cjs", "app/icon.svg", "ui/algo-panel.js",
                                                "test_updates.py", "tests/paths.py", "tests/queue/__init__.py", "docs/x.md", ".github/workflows/a.yml"]))
        self.assertTrue(updates.needs_restart(["player.html", "music.py"]))
        self.assertTrue(updates.needs_restart(["desktop/windows/hotkeys/keys.py"]))
        self.assertTrue(updates.needs_restart(["requirements.txt"]))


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

    def test_the_restart_helper_installs_before_the_worker_starts(self):
        order = []
        with mock.patch.object(updates, "sync_packages", side_effect=lambda: order.append("packages")), \
             mock.patch.object(updates.subprocess, "Popen", side_effect=lambda *a, **k: order.append("worker")), \
             mock.patch("desktop.is_locked", side_effect=lambda path: order.append("lock free") or False):
            updates._restart_main("1")
        self.assertEqual(order, ["lock free", "packages", "worker"])


if __name__ == "__main__":
    unittest.main()
