"""Write a staged update exactly, with a backup and a journal: updater/swap.py (#330 step 12, #421).

Offline, in temporary folders: each test stages a zipball built here and swaps it into a stand-in player folder.
Linux disks keep case, so a Windows folder that holds a name in another case is a folder holding that other name
here; the swap must leave exactly the commit's spelling either way.
"""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.updater.test_stage import BASE, HOST, OTHER, SHA, sha256, zipball
from updater import rules, stage, swap

OLD = "1111111111111111111111111111111111111111"
PAST = 1_700_000_000   # a modification time well before the test runs


class Died(BaseException):
    """The process ends here (power cut, killed): nothing after this line runs, no except clause catches it."""


def tree(root):
    """{path: text} of every file under root, cache/ left out."""
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in sorted(root.rglob("*"))
            if p.is_file() and not p.relative_to(root).as_posix().startswith("cache/")}


class Swap(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="swap-")) / "player"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root.parent, ignore_errors=True)

    def put(self, files):
        for path, text in files.items():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

    def installed(self, files=None, sha=OLD, manifest=True):
        """The folder as an earlier update left it: its files, .source-sha (old mtime) and .source-manifest."""
        files = dict(BASE if files is None else files)
        self.put(files)
        (self.root / ".source-sha").write_text(sha, encoding="utf-8")
        os.utime(self.root / ".source-sha", (PAST, PAST))
        if manifest:
            body = {"sha": sha, "files": {p: sha256(t) for p, t in files.items()}}
            (self.root / ".source-manifest").write_text(json.dumps(body), encoding="utf-8")

    def staged(self, files=None, sha=SHA):
        return stage.stage(zipball(files, sha=sha), sha, self.root)

    def new_files(self, **changes):
        files = dict(BASE)
        for path, text in changes.items():
            path = path.replace("__", "/").replace("_dot_", ".")
            if text is None:
                files.pop(path, None)
            else:
                files[path] = text
        return files


class ExactWrites(Swap):
    def test_only_changed_bytes_are_written_then_the_manifest_then_source_sha(self):
        self.installed()
        for name in ("server.py", "ui/card.js"):
            os.utime(self.root / name, (PAST, PAST))
        files = dict(BASE, **{"music.py": "print('new')\n", "ui/new.js": "n()\n"})
        result = swap.swap(self.staged(files), self.root)
        self.assertEqual((result["sha"], result["written"], result["deleted"]), (SHA, 2, 0))
        self.assertEqual(tree(self.root), {**files, ".source-sha": SHA,
                                                ".source-manifest": tree(self.root)[".source-manifest"]})
        self.assertEqual((self.root / "server.py").stat().st_mtime, PAST)    # equal bytes: not touched
        self.assertEqual((self.root / "ui/card.js").stat().st_mtime, PAST)
        manifest = json.loads((self.root / ".source-manifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest, {"sha": SHA, "files": {p: sha256(t) for p, t in files.items()}})
        self.assertEqual(stage.previous_manifest(self.root), set(files))   # the format the next plan reads
        self.assertEqual(swap.journal(self.root)["phase"], "done")
        self.assertFalse(list(self.root.rglob("*" + swap.TMP)))

    def test_source_sha_is_written_last(self):
        self.installed()
        order = []
        real = swap._atomic

        def spy(path, data):
            order.append(Path(path).name)
            real(path, data)
        with mock.patch.object(swap, "_atomic", spy):
            swap.swap(self.staged(self.new_files(music_dot_py="print(2)\n")), self.root)
        names = [n for n in order if n in rules.FINISH_ORDER or n == "journal.json"]
        self.assertEqual(names[-3:], [".source-manifest", ".source-sha", "journal.json"])
        self.assertEqual(names.count("journal.json"), 3)    # begun, written, done

    def test_page_folders_first_and_player_html_last(self):
        self.installed()
        files = dict(BASE, **{"player.html": HOST.format("new"), "music.py": "m()\n", "ui/card.js": "c2()\n",
                              "app/a.js": "a()\n", "zz.py": "z = 1\n"})
        order = []
        real = swap._put

        def spy(root, path, write, recase=True):
            order.append(path)
            real(root, path, write, recase)
        with mock.patch.object(swap, "_put", spy):
            swap.swap(self.staged(files), self.root)
        self.assertEqual(order, ["app/a.js", "ui/card.js", "music.py", "zz.py", "player.html"])

    def test_a_beat_after_every_file(self):
        self.installed()
        beats = []
        swap.swap(self.staged(self.new_files(music_dot_py="m()\n", server_dot_py="s()\n")), self.root,
                  beat=lambda: beats.append(1))
        self.assertEqual(len(beats), 2)


class Deletes(Swap):
    def test_only_what_the_previous_update_brought_and_its_empty_folder(self):
        self.installed(dict(BASE, **{"old/gone.py": "g = 1\n"}))
        self.put({"mine.txt": "my own file\n", "state/settings.json": "{}"})
        result = swap.swap(self.staged(), self.root)
        self.assertEqual(result["deleted"], 1)
        self.assertFalse((self.root / "old").exists())
        self.assertEqual((self.root / "mine.txt").read_text(encoding="utf-8"), "my own file\n")
        self.assertEqual((self.root / "state/settings.json").read_text(encoding="utf-8"), "{}")

    def test_keep_is_never_written_or_deleted_even_if_a_plan_says_so(self):
        self.installed()
        self.put({"state/x.json": "mine"})
        folder = self.staged()
        before = tree(self.root)
        for plan in ({"writes": ["state/x.json"], "deletes": []}, {"writes": [], "deletes": ["STATE/x.json"]},
                     {"writes": ["../x.py"], "deletes": []}, {"writes": ["nothere.py"], "deletes": []}):
            with self.subTest(plan=plan), self.assertRaises(swap.SwapError):
                swap.swap(folder, self.root, plan=plan)
            self.assertEqual(tree(self.root), before)
            self.assertIsNone(swap.journal(self.root))

    def test_a_folder_that_leads_out_of_the_player_is_refused(self):
        self.installed()
        outside = self.root.parent / "outside"
        outside.mkdir()
        shutil.rmtree(self.root / "ui")
        (self.root / "ui").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(swap.SwapError):
            swap.swap(self.staged(self.new_files(ui__card_dot_js="c2()\n")), self.root)
        self.assertEqual(list(outside.iterdir()), [])


class Backups(Swap):
    def test_a_hand_edit_is_kept_in_the_backup(self):
        self.installed()
        self.put({"player.html": HOST.format("my edit")})
        result = swap.swap(self.staged(self.new_files(player_dot_html=HOST.format("new"))), self.root)
        backup = self.root / swap.BACKUPS / result["backup"]
        self.assertTrue(result["backup"].endswith("-" + OLD[:12]))
        self.assertEqual((backup / "files/player.html").read_text(encoding="utf-8"), HOST.format("my edit"))
        self.assertEqual((backup / "files/.source-sha").read_text(encoding="utf-8"), OLD)
        self.assertFalse((backup / "files/music.py").exists())    # unchanged files are not copied

    def test_the_newest_three_are_kept(self):
        self.installed()
        names = []
        for n in range(5):
            sha = (SHA, OTHER)[n % 2]
            result = swap.swap(self.staged(self.new_files(music_dot_py=f"print({n})\n"), sha=sha), self.root,
                               now=PAST + 3600 * n)
            names.append(result["backup"])
        kept = sorted(p.name for p in (self.root / swap.BACKUPS).iterdir())
        self.assertEqual(kept, sorted(names[-3:]))

    def test_restore_after_a_done_swap_brings_back_the_folder_and_source_sha_time(self):
        self.installed()
        before = tree(self.root)
        result = swap.swap(self.staged(self.new_files(music_dot_py="m()\n", ui__new_dot_js="n()\n",
                                                      README_dot_md=None)), self.root)
        swap.restore(self.root, result["backup"])
        self.assertEqual(tree(self.root), before)
        self.assertEqual((self.root / ".source-sha").stat().st_mtime, PAST)
        self.assertEqual(swap.journal(self.root)["phase"], "done")

    def test_restore_refuses_another_folders_backup(self):
        self.installed()
        result = swap.swap(self.staged(self.new_files(music_dot_py="m()\n")), self.root)
        record = self.root / swap.BACKUPS / result["backup"] / swap.RECORD
        record.write_text(json.dumps(dict(json.loads(record.read_text()), root="elsewhere")), encoding="utf-8")
        with self.assertRaises(swap.SwapError):
            swap.restore(self.root, result["backup"])


class Failures(Swap):
    def check_put_back(self, before):
        self.assertEqual(tree(self.root), before)
        self.assertEqual((self.root / ".source-sha").stat().st_mtime, PAST)
        self.assertEqual(swap.journal(self.root)["phase"], "done")
        self.assertTrue(swap.journal(self.root)["undone"])

    def test_a_staged_file_that_does_not_match_its_manifest_is_undone(self):
        self.installed()
        before = tree(self.root)
        folder = self.staged(self.new_files(music_dot_py="m()\n", server_dot_py="s()\n", ui__new_dot_js="n()\n"))
        (folder / "files/server.py").write_text("tampered\n", encoding="utf-8")
        with self.assertRaises(swap.SwapError):
            swap.swap(folder, self.root)
        self.check_put_back(before)

    def test_a_write_that_fails_halfway_is_undone(self):
        self.installed(dict(BASE, **{"old/gone.py": "g = 1\n"}))
        before = tree(self.root)
        real, calls = swap._put, []

        def failing(root, path, write, recase=True):
            calls.append(path)
            if len(calls) == 3:
                raise PermissionError("in use")
            real(root, path, write, recase)
        files = self.new_files(music_dot_py="m()\n", ui__new_dot_js="n()\n", zz_dot_py="z()\n")
        folder = self.staged(files)
        with mock.patch.object(swap, "_put", failing), self.assertRaises(swap.SwapError):
            swap.swap(folder, self.root)
        self.check_put_back(before)

    def test_a_process_that_dies_while_writing_is_undone_at_the_next_start(self):
        self.installed()
        before = tree(self.root)
        folder = self.staged(self.new_files(music_dot_py="m()\n", ui__new_dot_js="n()\n"))
        beats = iter([None, Died()])

        def beat():
            step = next(beats)
            if step:
                raise step
        with self.assertRaises(Died):
            swap.swap(folder, self.root, beat=beat)
        self.assertEqual(swap.journal(self.root)["phase"], "begun")
        self.assertEqual(rules.recover_action(swap.journal(self.root), str(self.root), None), "undo")
        with self.assertRaises(swap.SwapError):     # no new swap until it is recovered
            swap.swap(folder, self.root)
        self.assertTrue(swap.undo(self.root))
        self.check_put_back(before)
        self.assertTrue(swap.undo(self.root))       # again: nothing changes
        self.assertEqual(tree(self.root), before)

    def test_a_process_that_dies_after_the_last_file_is_finished_at_the_next_start(self):
        self.installed()
        files = self.new_files(music_dot_py="m()\n")
        with mock.patch.object(swap, "finish", side_effect=Died()), self.assertRaises(Died):
            swap.swap(self.staged(files), self.root)
        self.assertEqual(rules.recover_action(swap.journal(self.root), str(self.root), None), "finish")
        self.assertEqual((self.root / ".source-sha").read_text(encoding="utf-8"), OLD)
        swap.finish(self.root)
        self.assertEqual((self.root / ".source-sha").read_text(encoding="utf-8"), SHA)
        self.assertEqual(swap.journal(self.root)["phase"], "done")

    def test_an_undo_cut_off_halfway_can_run_again(self):
        self.installed()
        before = tree(self.root)
        folder = self.staged(self.new_files(music_dot_py="m()\n", server_dot_py="s()\n", ui__new_dot_js="n()\n"))
        with mock.patch.object(swap, "finish", side_effect=Died()), self.assertRaises(Died):
            swap.swap(folder, self.root)
        real, calls = swap._put, []

        def dying(root, path, write, recase=True):
            calls.append(path)
            if len(calls) == 2:
                raise Died()
            real(root, path, write, recase)
        with mock.patch.object(swap, "_put", dying), self.assertRaises(Died):
            swap.undo(self.root)
        swap.undo(self.root)
        self.check_put_back(before)

    def test_a_journal_of_another_folder_is_ignored(self):
        self.installed()
        journal = self.root / swap.JOURNAL
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text(json.dumps({"root": "elsewhere", "phase": "begun", "backup": "x"}), encoding="utf-8")
        swap.swap(self.staged(self.new_files(music_dot_py="m()\n")), self.root)
        self.assertEqual(swap.journal(self.root)["root"], str(self.root))

    def test_an_unfinished_stage_is_refused(self):
        self.installed()
        folder = self.staged()
        (folder / stage.MANIFEST).unlink()
        with self.assertRaises(swap.SwapError):
            swap.swap(folder, self.root)


class Case(Swap):
    """Windows folds case: a name the disk holds in another case is the commit's file there. The swap renames it so
    the disk takes the commit's spelling (Python's import checks case), and an undo gives back the old one."""

    def names(self, folder=""):
        return sorted(os.listdir(self.root / folder))

    def test_a_file_renamed_only_in_case_takes_the_new_name(self):
        self.installed(dict(BASE, **{"ui/Card.js": BASE["ui/card.js"]}), manifest=False)
        os.remove(self.root / "ui/card.js")
        self.assertEqual(stage.plan(self.staged(), self.root)["writes"], ["ui/card.js"])
        swap.swap(self.staged(), self.root)
        self.assertEqual(self.names("ui"), ["card.js"])

    def test_a_folder_renamed_only_in_case_takes_the_new_name_and_an_undo_gives_back_the_old(self):
        files = {p: t for p, t in BASE.items() if not p.startswith("ui/")}
        self.installed(dict(files, **{"UI/Card.js": BASE["ui/card.js"], "UI/other.js": "o()\n"}), manifest=False)
        before = tree(self.root)
        folder = self.staged(dict(BASE, **{"ui/other.js": "o()\n"}))
        result = swap.swap(folder, self.root)
        self.assertIn("ui", self.names())
        self.assertNotIn("UI", self.names())
        self.assertEqual(self.names("ui"), ["card.js", "other.js"])
        swap.restore(self.root, result["backup"])
        self.assertEqual(tree(self.root), before)
        self.assertNotIn("ui", self.names())

    def test_an_undo_renames_a_folder_back_around_files_the_update_did_not_bring(self):
        files = {p: t for p, t in BASE.items() if not p.startswith("ui/")}
        self.installed(dict(files, **{"UI/card.js": "old()\n"}), manifest=False)
        self.put({"UI/mine.txt": "my own\n"})
        before = tree(self.root)
        result = swap.swap(self.staged(), self.root)
        self.assertEqual(self.names("ui"), ["card.js", "mine.txt"])
        swap.restore(self.root, result["backup"])
        self.assertEqual(tree(self.root), before)
        self.assertEqual(self.names("UI"), ["card.js", "mine.txt"])
        self.assertNotIn("ui", self.names())

    def test_every_other_spelling_of_a_written_file_is_kept_in_the_backup(self):
        self.installed()
        self.put({"ui/CARD.js": "another spelling\n"})
        before = tree(self.root)
        result = swap.swap(self.staged(self.new_files(ui__card_dot_js="c2()\n")), self.root)
        self.assertEqual(self.names("ui"), ["card.js"])
        swap.restore(self.root, result["backup"])
        self.assertEqual(tree(self.root), before)

    def test_a_previous_name_in_another_case_is_not_deleted_but_renamed(self):
        old = dict(BASE, **{"ui/Card.js": BASE["ui/card.js"]})
        del old["ui/card.js"]
        self.installed(old)
        swap.swap(self.staged(), self.root)
        self.assertEqual(self.names("ui"), ["card.js"])
        self.assertEqual((self.root / "ui/card.js").read_text(encoding="utf-8"), BASE["ui/card.js"])


class OnDisk(Swap):
    def test_exact_first_then_without_case(self):
        self.put({"UI/Card.js": "x", "ui/card.js": "y", "A/b.js": "z"})
        self.assertEqual(stage.on_disk(self.root, "ui/card.js"), ("ui/card.js", []))
        self.assertEqual(stage.on_disk(self.root, "a/B.js"), ("A/b.js", []))
        self.assertEqual(stage.on_disk(self.root, "a/c.js"), (None, []))
        self.put({"ui/CARD.js": "w"})
        self.assertEqual(stage.on_disk(self.root, "ui/card.js"), ("ui/card.js", ["ui/CARD.js"]))

    def test_recased_lists_only_names_held_in_another_case(self):
        self.put({"UI/x.js": "", "ok.py": "", "Up.py": ""})
        self.assertEqual(stage.recased(self.root, ["ui/x.js", "ok.py", "up.py", "missing.py"]), ["ui/x.js", "up.py"])

    def test_one_folder_spelled_two_ways_is_not_staged(self):
        with self.assertRaisesRegex(stage.StageError, "spelled two ways"):
            self.staged(dict(BASE, **{"UI/other.js": "o()\n"}))


if __name__ == "__main__":
    unittest.main()
