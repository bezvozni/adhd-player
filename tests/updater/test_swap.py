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
        self.assertEqual(rules.recover_action(swap.journal(self.root), swap._key(self.root), None), "undo")
        with self.assertRaises(swap.SwapError):     # no new swap until it is recovered
            swap.swap(folder, self.root)
        self.assertTrue(swap.undo(self.root))
        self.check_put_back(before)
        self.assertFalse(swap.undo(self.root))      # again: it is done, nothing changes
        self.assertEqual(tree(self.root), before)

    def test_a_process_that_dies_after_the_last_file_is_finished_at_the_next_start(self):
        self.installed()
        files = self.new_files(music_dot_py="m()\n")
        with mock.patch.object(swap, "finish", side_effect=Died()), self.assertRaises(Died):
            swap.swap(self.staged(files), self.root)
        self.assertEqual(rules.recover_action(swap.journal(self.root), swap._key(self.root), None), "finish")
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
        self.assertEqual(swap.journal(self.root)["root"], swap._key(self.root))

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


class Guards(Swap):
    def test_a_delete_the_previous_update_did_not_bring_is_refused(self):
        self.installed()
        self.put({"mine.txt": "mine"})
        folder = self.staged()
        for deletes in (["mine.txt"], ["ui/Card.js"]):
            plan = {"writes": ["ui/card.js"], "deletes": deletes}
            with self.subTest(deletes=deletes), self.assertRaises(swap.SwapError):
                swap.swap(folder, self.root, plan=plan)
        self.assertEqual((self.root / "mine.txt").read_text(encoding="utf-8"), "mine")

    def test_a_delete_that_is_the_same_file_as_a_write_on_windows_is_refused(self):
        old = dict(BASE, **{"ui/Card.js": "old()\n"})
        del old["ui/card.js"]
        self.installed(old)
        with self.assertRaises(swap.SwapError):
            swap.swap(self.staged(), self.root, plan={"writes": ["ui/card.js"], "deletes": ["ui/Card.js"]})
        self.assertIsNone(swap.journal(self.root))

    def test_a_folder_link_in_another_case_is_never_followed(self):
        self.installed({p: t for p, t in BASE.items() if not p.startswith("ui/")})
        outside = self.root.parent / "outside"
        outside.mkdir()
        (self.root / "UI").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(swap.SwapError):
            swap.swap(self.staged(), self.root)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue((self.root / "UI").is_symlink())
        self.assertIsNone(swap.journal(self.root))     # refused before anything changed

    def test_only_ascii_letters_fold(self):
        """NTFS folds ASCII letters only: "straße" and "strasse" are two files there, and the listener's stays."""
        self.installed()
        self.put({"ui/straße.js": "mine\n"})
        swap.swap(self.staged(self.new_files(ui__strasse_dot_js="new()\n")), self.root)
        self.assertEqual(sorted(os.listdir(self.root / "ui")), ["card.js", "strasse.js", "straße.js"])
        self.assertFalse(stage.folds("straße", "STRASSE"))
        self.assertTrue(stage.folds("Card.JS", "card.js"))

    def test_undo_and_finish_leave_another_folders_journal_alone(self):
        self.installed()
        before = tree(self.root)
        journal = self.root / swap.JOURNAL
        journal.parent.mkdir(parents=True, exist_ok=True)
        for phase in ("begun", "written"):
            journal.write_text(json.dumps({"root": "elsewhere", "phase": phase, "backup": "x", "sha": OTHER,
                                           "writes": ["music.py"], "saved": [], "meta": [], "renames": []}))
            self.assertFalse(swap.undo(self.root))
            with self.assertRaises(swap.SwapError):
                swap.finish(self.root)
        self.assertEqual(tree(self.root), before)

    def test_undo_refuses_a_backup_that_is_not_whole_and_touches_nothing(self):
        self.installed()
        folder = self.staged(self.new_files(music_dot_py="m()\n"))
        with mock.patch.object(swap, "finish", side_effect=Died()), self.assertRaises(Died):
            swap.swap(folder, self.root)
        after = tree(self.root)
        backup = self.root / swap.BACKUPS / swap.journal(self.root)["backup"]
        (backup / "files/music.py").unlink()
        with self.assertRaises(swap.SwapError):
            swap.undo(self.root)
        self.assertEqual(tree(self.root), after)

    def test_an_undo_removes_a_temporary_file_a_cut_off_write_left(self):
        self.installed()
        before = tree(self.root)
        real = swap._put

        def dying(root, path, write, recase=True):
            if path == "ui/new.js":
                tmp = Path(root) / (path + swap.TMP)
                tmp.parent.mkdir(parents=True, exist_ok=True)
                write(tmp)
                raise Died()
            real(root, path, write, recase)
        with mock.patch.object(swap, "_put", dying), self.assertRaises(Died):
            swap.swap(self.staged(self.new_files(ui__new_dot_js="n()\n")), self.root)
        swap.undo(self.root)
        self.assertEqual(tree(self.root), before)
        self.assertFalse(list(self.root.rglob("*" + swap.TMP)))


class Shape(Swap):
    """A commit may turn a file into a folder of the same name, or the reverse."""

    def test_a_file_becomes_a_folder(self):
        self.installed(dict(BASE, **{"ui/foo": "a file\n"}))
        before = tree(self.root)
        result = swap.swap(self.staged(dict(BASE, **{"ui/foo/a.js": "a()\n"})), self.root)
        self.assertEqual((self.root / "ui/foo/a.js").read_text(encoding="utf-8"), "a()\n")
        swap.restore(self.root, result["backup"])
        self.assertEqual(tree(self.root), before)

    def test_a_folder_becomes_a_file(self):
        self.installed(dict(BASE, **{"x/a.py": "a = 1\n"}))
        before = tree(self.root)
        result = swap.swap(self.staged(dict(BASE, **{"x": "a file\n"})), self.root)
        self.assertEqual((self.root / "x").read_text(encoding="utf-8"), "a file\n")
        swap.restore(self.root, result["backup"])
        self.assertEqual(tree(self.root), before)

    def test_a_folder_with_an_empty_folder_in_it_becomes_a_file(self):
        self.installed(dict(BASE, **{"x/a.py": "a = 1\n"}))
        (self.root / "x/empty/deeper").mkdir(parents=True)
        swap.swap(self.staged(dict(BASE, **{"x": "a file\n"})), self.root)
        self.assertEqual((self.root / "x").read_text(encoding="utf-8"), "a file\n")

    def test_a_case_change_and_a_shape_change_at_once(self):
        for installed, new in (({"A/b": "f\n", "A/k.py": "k = 1\n"}, {"a/B/c.js": "c()\n", "a/k.py": "k = 1\n"}),
                               ({"A/b": "f\n"}, {"a/B/c.js": "c()\n"}),
                               ({"ui/FOO": "f\n"}, {"ui/foo/a.js": "a()\n"})):
            with self.subTest(new=new):
                self.setUp()
                self.installed(dict(BASE, **installed))
                before = tree(self.root)
                result = swap.swap(self.staged(dict(BASE, **new)), self.root)
                self.assertEqual({p: t for p, t in tree(self.root).items() if not p.startswith(".source")},
                                 dict(BASE, **new))
                swap.restore(self.root, result["backup"])
                self.assertEqual(tree(self.root), before)

    def test_a_restore_that_something_new_stands_in_the_way_of_is_refused_before_it_starts(self):
        self.installed(dict(BASE, **{"ui/foo": "a file\n"}))
        result = swap.swap(self.staged(dict(BASE, **{"ui/foo/a.js": "a()\n"})), self.root)
        self.put({"ui/foo/notes.txt": "mine\n"})
        after = tree(self.root)
        with self.assertRaisesRegex(swap.SwapError, "stands where"):
            swap.restore(self.root, result["backup"])
        self.assertEqual(tree(self.root), after)
        self.assertEqual(swap.recover(self.root), "none")

    def test_a_link_put_into_a_folder_the_swap_made_stops_a_restore_before_it_starts(self):
        self.installed(dict(BASE, **{"ui/foo": "a file\n"}))
        result = swap.swap(self.staged(dict(BASE, **{"ui/foo/a.js": "a()\n"})), self.root)
        elsewhere = self.root.parent / "elsewhere"
        elsewhere.mkdir()
        (self.root / "ui/foo/mydir").symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(swap.SwapError, "stands where"):
            swap.restore(self.root, result["backup"])
        self.assertEqual(swap.recover(self.root), "none")

    def test_a_folder_turned_into_a_link_after_the_swap_stops_a_restore(self):
        self.installed()
        result = swap.swap(self.staged(self.new_files(ui__new_dot_js="n()\n")), self.root)
        outside = self.root.parent / "outside"
        shutil.move(str(self.root / "ui"), str(outside))
        (self.root / "ui").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(swap.SwapError, "stands where"):
            swap.restore(self.root, result["backup"])
        self.assertEqual(sorted(os.listdir(outside)), ["card.js", "new.js"])

    def test_a_name_too_long_for_its_temporary_file_is_refused(self):
        self.installed()
        name = "ui/" + "n" * (swap.NAME_MAX - len(swap.TMP)) + ".js"
        with self.assertRaises(swap.SwapError):
            swap.swap(self.staged(dict(BASE, **{name: "n()\n"})), self.root)
        self.assertIsNone(swap.journal(self.root))

    def test_a_folder_where_a_temporary_file_goes_stops_a_swap_and_a_restore(self):
        self.installed()
        (self.root / ("music.py" + swap.TMP)).mkdir()
        with self.assertRaisesRegex(swap.SwapError, "stands where"):
            swap.swap(self.staged(self.new_files(music_dot_py="m()\n")), self.root)
        os.rmdir(self.root / ("music.py" + swap.TMP))
        result = swap.swap(self.staged(self.new_files(music_dot_py="m()\n")), self.root)
        (self.root / ("music.py" + swap.TMP)).mkdir()
        with self.assertRaisesRegex(swap.SwapError, "stands where"):
            swap.restore(self.root, result["backup"])
        self.assertEqual(swap.recover(self.root), "none")

    def test_a_link_where_a_restored_files_folder_goes_stops_the_restore(self):
        self.installed(dict(BASE, **{"x/a.py": "a = 1\n"}))
        result = swap.swap(self.staged(dict(BASE, **{"x": "a file\n"})), self.root)
        self.put({"mine/a.py": "mine\n"})
        os.remove(self.root / "x")
        for target in ("nowhere", self.root / "mine"):
            with self.subTest(target=str(target)):
                if os.path.lexists(self.root / "x"):
                    os.remove(self.root / "x")
                (self.root / "x").symlink_to(target, target_is_directory=True)
                with self.assertRaisesRegex(swap.SwapError, "stands where"):
                    swap.restore(self.root, result["backup"])
                self.assertEqual((self.root / "mine/a.py").read_text(encoding="utf-8"), "mine\n")
                self.assertEqual(swap.recover(self.root), "none")

    def test_a_link_where_a_deleted_files_folder_goes_back_stops_the_restore(self):
        self.installed(dict(BASE, **{"y/a.py": "a = 1\n"}))
        result = swap.swap(self.staged(), self.root)
        self.assertFalse(os.path.lexists(self.root / "y"))
        self.put({"mine/a.py": "mine\n"})
        (self.root / "y").symlink_to(self.root / "mine", target_is_directory=True)
        with self.assertRaisesRegex(swap.SwapError, "stands where"):
            swap.restore(self.root, result["backup"])
        self.assertEqual((self.root / "mine/a.py").read_text(encoding="utf-8"), "mine\n")

    def test_a_link_in_a_folder_that_becomes_a_file_stops_the_swap(self):
        self.installed(dict(BASE, **{"x/a.py": "a = 1\n"}))
        elsewhere = self.root.parent / "elsewhere"
        (elsewhere / "inner").mkdir(parents=True)
        (self.root / "x/link").symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(swap.SwapError, "stands where"):
            swap.swap(self.staged(dict(BASE, **{"x": "a file\n"})), self.root)
        self.assertTrue((elsewhere / "inner").is_dir())
        self.assertIsNone(swap.journal(self.root))

    def test_a_previous_file_that_became_a_folder_stops_the_swap(self):
        self.installed(dict(BASE, **{"old.py": "o = 1\n"}))
        os.remove(self.root / "old.py")
        self.put({"old.py/mine.txt": "mine\n"})
        folder = self.staged()
        with self.assertRaisesRegex(swap.SwapError, "stands where"):
            swap.swap(folder, self.root, plan={"writes": [], "deletes": ["old.py"]})
        self.assertIsNone(swap.journal(self.root))
        swap.swap(folder, self.root)        # stage.plan() leaves it alone: it is no file the update brought
        self.assertEqual((self.root / "old.py/mine.txt").read_text(encoding="utf-8"), "mine\n")

    def test_what_the_update_did_not_bring_in_the_way_is_refused_before_anything_changes(self):
        for installed, mine, new in (({}, {"ui/foo": "mine\n"}, {"ui/foo/a.js": "a()\n"}),
                                     ({"x/a.py": "a = 1\n"}, {"x/mine.txt": "mine\n"}, {"x": "a file\n"})):
            with self.subTest(new=new):
                self.setUp()
                self.installed(dict(BASE, **installed))
                self.put(mine)
                before = tree(self.root)
                with self.assertRaisesRegex(swap.SwapError, "stands where"):
                    swap.swap(self.staged(dict(BASE, **new)), self.root)
                self.assertEqual(tree(self.root), before)
                self.assertIsNone(swap.journal(self.root))


class Spelling(Swap):
    def test_a_pending_journal_is_found_however_the_folder_is_written(self):
        self.installed()
        folder = self.staged(self.new_files(music_dot_py="m()\n", ui__new_dot_js="n()\n"))
        beats = iter([None, Died()])

        def beat():
            step = next(beats)
            if step:
                raise step
        with self.assertRaises(Died):
            swap.swap(folder, self.root, beat=beat)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.root.parent)
        with self.assertRaises(swap.SwapError):
            swap.swap(folder, Path("player"))
        self.assertTrue(swap.undo(Path("player")))

    def windows_read_only(self):
        """os.replace and os.remove refuse a read-only file, as on Windows."""
        real_replace, real_remove = os.replace, os.remove

        def guarded(real):
            def call(*args):
                target = args[-1] if real is real_replace else args[0]
                if os.path.isfile(target) and not os.stat(target).st_mode & 0o200:
                    raise PermissionError(13, "Access is denied", str(target))
                return real(*args)
            return call
        return [mock.patch.object(os, "replace", guarded(real_replace)),
                mock.patch.object(os, "remove", guarded(real_remove)), mock.patch.object(swap, "TRY_AFTER", 0)]

    def test_a_read_only_file_is_replaced_and_undone_as_windows_needs(self):
        self.installed()
        os.chmod(self.root / "music.py", 0o444)
        os.chmod(self.root / "server.py", 0o444)
        before = tree(self.root)
        patches = self.windows_read_only()
        for patch in patches:
            patch.start()
        self.addCleanup(lambda: [patch.stop() for patch in patches])
        folder = self.staged(self.new_files(music_dot_py="m()\n", server_dot_py="s()\n", zz_dot_py="z()\n"))
        real, calls = swap._put, []

        def failing(root, path, write, recase=True):
            calls.append(path)
            if path == "zz.py":
                raise PermissionError("in use")
            real(root, path, write, recase)
        with mock.patch.object(swap, "_put", failing), self.assertRaises(swap.SwapError):
            swap.swap(folder, self.root)
        self.assertEqual(tree(self.root), before)
        self.assertEqual(swap.recover(self.root), "none")
        for name in ("music.py", "server.py"):   # the put-back copies are writable; make them read-only again
            os.chmod(self.root / name, 0o444)
        swap.swap(folder, self.root)
        self.assertEqual((self.root / "music.py").read_text(encoding="utf-8"), "m()\n")
        self.assertEqual(swap.journal(self.root)["phase"], "done")

    def test_a_previous_file_that_is_read_only_is_deleted_as_windows_needs(self):
        self.installed(dict(BASE, **{"old.py": "o = 1\n"}))
        os.chmod(self.root / "old.py", 0o444)
        patches = self.windows_read_only()
        for patch in patches:
            patch.start()
        self.addCleanup(lambda: [patch.stop() for patch in patches])
        swap.swap(self.staged(), self.root)
        self.assertFalse((self.root / "old.py").exists())

    def test_a_link_into_keep_is_refused(self):
        self.installed({p: t for p, t in BASE.items() if not p.startswith("ui/")})
        (self.root / "cache/ui").mkdir(parents=True)
        (self.root / "ui").symlink_to(self.root / "cache/ui", target_is_directory=True)
        with self.assertRaises(swap.SwapError):
            swap.swap(self.staged(), self.root)
        self.assertEqual(list((self.root / "cache/ui").iterdir()), [])

    def test_a_read_only_file_is_backed_up_and_its_copy_can_go(self):
        self.installed()
        os.chmod(self.root / "music.py", 0o444)
        result = swap.swap(self.staged(self.new_files(music_dot_py="m()\n")), self.root)
        copy = self.root / swap.BACKUPS / result["backup"] / "files/music.py"
        self.assertTrue(os.access(copy, os.W_OK) or os.geteuid() == 0)
        self.assertTrue(copy.stat().st_mode & 0o200)

    def test_a_beat_that_fails_is_undone_at_once(self):
        self.installed()
        before = tree(self.root)

        def beat():
            raise RuntimeError("the heartbeat file could not be written")
        with self.assertRaises(swap.SwapError):
            swap.swap(self.staged(self.new_files(music_dot_py="m()\n")), self.root, beat=beat)
        self.assertEqual(tree(self.root), before)

    def test_a_journal_without_a_backup_is_refused(self):
        self.installed()
        journal = self.root / swap.JOURNAL
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text(json.dumps({"root": swap._key(self.root), "phase": "begun"}), encoding="utf-8")
        with self.assertRaises(swap.SwapError):
            swap.undo(self.root)

    def test_a_delete_of_a_file_the_new_commit_has_in_another_case_is_refused(self):
        self.installed()
        with self.assertRaises(swap.SwapError):
            swap.swap(self.staged(), self.root, plan={"writes": [], "deletes": ["ui/Card.js"]})

    def test_older_backups_without_a_number_go_first(self):
        self.installed()
        base = self.root / swap.BACKUPS
        for n in range(3):
            (base / f"2026123{n}T000000Z-{OLD[:12]}").mkdir(parents=True)
            (base / f"2026123{n}T000000Z-{OLD[:12]}" / swap.RECORD).write_text("{}", encoding="utf-8")
        result = swap.swap(self.staged(self.new_files(music_dot_py="m()\n")), self.root)
        self.assertIn(result["backup"], os.listdir(base))
        self.assertEqual(len(os.listdir(base)), 3)


class RestoreGuards(Swap):
    def test_only_the_latest_swap_is_restored(self):
        self.installed()
        first = swap.swap(self.staged(self.new_files(music_dot_py="m1()\n")), self.root)
        swap.swap(self.staged(self.new_files(music_dot_py="m2()\n", ui__new_dot_js="n()\n"), sha=OTHER), self.root)
        with self.assertRaises(swap.SwapError):
            swap.restore(self.root, first["backup"])
        self.assertTrue((self.root / "ui/new.js").exists())

    def test_a_restore_goes_back_one_swap_only(self):
        self.installed()
        first = swap.swap(self.staged(self.new_files(music_dot_py="m1()\n")), self.root)
        second = swap.swap(self.staged(self.new_files(music_dot_py="m2()\n"), sha=OTHER), self.root)
        swap.restore(self.root, second["backup"])
        with self.assertRaises(swap.SwapError):
            swap.restore(self.root, first["backup"])
        self.assertEqual((self.root / "music.py").read_text(encoding="utf-8"), "m1()\n")

    def test_a_pending_swap_is_recovered_before_any_restore(self):
        self.installed()
        first = swap.swap(self.staged(self.new_files(music_dot_py="m1()\n")), self.root)
        beats = iter([Died()])

        def beat():
            raise next(beats)
        with self.assertRaises(Died):
            swap.swap(self.staged(self.new_files(ui__y_dot_js="y()\n", zz_dot_py="z()\n"), sha=OTHER), self.root,
                      beat=beat)
        with self.assertRaises(swap.SwapError):
            swap.restore(self.root, first["backup"])
        self.assertEqual(swap.journal(self.root)["phase"], "begun")

    def test_the_swaps_own_backup_survives_a_clock_that_steps_back(self):
        self.installed()
        for n in range(4):
            sha = (SHA, OTHER)[n % 2]
            result = swap.swap(self.staged(self.new_files(music_dot_py=f"print({n})\n"), sha=sha), self.root,
                               now=PAST + 3600 * (10 - 3 * n))
        names = sorted(os.listdir(self.root / swap.BACKUPS))
        self.assertEqual(len(names), 3)
        self.assertEqual(names[-1], result["backup"])
        self.assertEqual([n[:6] for n in names], ["000002", "000003", "000004"])
        swap.restore(self.root, result["backup"])
        self.assertEqual((self.root / "music.py").read_text(encoding="utf-8"), "print(2)\n")

    def test_a_backup_cut_off_while_copying_goes_first(self):
        self.installed()
        real = swap._copy
        calls = []

        def dying(source, target):
            calls.append(1)
            if len(calls) == 2:
                raise Died()
            real(source, target)
        with mock.patch.object(swap, "_copy", dying), self.assertRaises(Died):
            swap.swap(self.staged(self.new_files(music_dot_py="m()\n")), self.root)
        self.assertIsNone(swap.journal(self.root))      # nothing was written, nothing to recover
        result = swap.swap(self.staged(self.new_files(music_dot_py="p()\n"), sha=OTHER), self.root)
        self.assertEqual(os.listdir(self.root / swap.BACKUPS), [result["backup"]])


class KillAnywhere(Swap):
    """The process dies at each call that changes the disk, during the swap and again during its recovery. Whatever
    the point, recovery ends with the folder exactly as before the swap or exactly as the commit."""

    CALLS = ("replace", "remove", "rename", "rmdir")

    def scenario(self, kind):
        root = Path(tempfile.mkdtemp(prefix="kill-")) / "player"
        root.mkdir()
        self.addCleanup(shutil.rmtree, root.parent, ignore_errors=True)
        self.root = root
        if kind == "plain":
            self.installed(dict(BASE, **{"old/gone.py": "g = 1\n", "ui/keep.js": "k\n"}))
            new = dict(BASE, **{"music.py": "m2\n", "ui/new.js": "n\n", "ui/keep.js": "k2\n",
                                "player.html": HOST.format("x")})
        elif kind == "folder case":
            old = {p: t for p, t in BASE.items() if not p.startswith("ui/")}
            self.installed(dict(old, **{"UI/Card.js": BASE["ui/card.js"], "UI/o.js": "o\n"}), manifest=False)
            self.put({"UI/mine.txt": "mine\n"})
            new = dict(BASE, **{"ui/o.js": "o2\n"})
        elif kind == "file case":
            old = dict(BASE)
            old["ui/Card.js"] = old.pop("ui/card.js")
            self.installed(old)
            new = dict(BASE, **{"music.py": "m3\n"})
        elif kind == "file to folder":
            self.installed(dict(BASE, **{"ui/foo": "a file\n"}))
            new = dict(BASE, **{"ui/foo/a.js": "a()\n", "music.py": "m4\n"})
        elif kind == "folder to file":
            self.installed(dict(BASE, **{"x/a.py": "a = 1\n", "x/b.py": "b = 1\n"}))
            (root / "x/empty").mkdir()
            new = dict(BASE, **{"x": "now a file\n"})
        else:   # case and shape at once
            self.installed(dict(BASE, **{"A/b": "a file\n", "A/k.py": "k = 1\n"}))
            new = dict(BASE, **{"a/B/c.js": "c()\n", "a/k.py": "k = 1\n"})
        self.put({"mine.txt": "mine\n"})
        return root, self.staged(new)

    def snapshot(self, root):
        found = {}
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root).as_posix()
            if rel.startswith("cache") or rel.endswith(swap.TMP):
                continue
            if path.is_file():
                found[rel] = (path.read_text(encoding="utf-8"), path.stat().st_mtime if rel == ".source-sha" else 0)
            elif any(p.is_file() for p in path.rglob("*")):   # an empty folder may go: it holds nothing to lose
                found[rel + "/"] = None
        return found

    def dies_at(self, limit, action):
        """Run `action` with the limit-th disk-changing call raising Died; True if it ran to its end."""
        count = [0]
        reals = {name: getattr(os, name) for name in self.CALLS}
        real_copy = shutil.copy2

        def wrap(real):
            def call(*args, **kwargs):
                count[0] += 1
                if count[0] == limit:
                    raise Died()
                return real(*args, **kwargs)
            return call
        patches = [mock.patch.object(os, name, wrap(real)) for name, real in reals.items()]
        patches.append(mock.patch.object(shutil, "copy2", wrap(real_copy)))
        for patch in patches:
            patch.start()
        try:
            action()
            return True
        except Died:
            return False
        finally:
            for patch in patches:
                patch.stop()

    def recover(self, root):
        swap.recover(root)

    def test_every_point(self):
        for kind in ("plain", "folder case", "file case", "file to folder", "folder to file", "case and shape"):
            root, folder = self.scenario(kind)
            before = self.snapshot(root)
            swap.swap(folder, root)
            after = {k: v for k, v in self.snapshot(root).items() if k != ".source-sha"}
            limit = 1
            while True:
                root, folder = self.scenario(kind)
                if self.dies_at(limit, lambda: swap.swap(folder, root)):
                    break
                cut = root.parent.parent / (root.parent.name + "-cut")
                shutil.copytree(root.parent, cut, symlinks=True)
                again = 1
                while True:
                    shutil.rmtree(root.parent)
                    shutil.copytree(cut, root.parent, symlinks=True)
                    finished = self.dies_at(again, lambda: self.recover(root))
                    self.recover(root)
                    now = self.snapshot(root)
                    with self.subTest(kind=kind, swap_died_at=limit, recovery_died_at=again):
                        self.assertIn(now if now == before else {k: v for k, v in now.items() if k != ".source-sha"},
                                      (before, after))
                        self.assertIn((swap.journal(root) or {"phase": "none yet"})["phase"], ("done", "none yet"))
                    if finished:
                        break
                    again += 1
                shutil.rmtree(cut)
                limit += 1
            self.assertGreater(limit, 10, kind)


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
