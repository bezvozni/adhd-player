"""One pinned example per update rule (updater/rules.py, the plan in #330, #412).

Each test names its rule and checks it at its edges: one second (or one step) on each side of every limit, so a
limit moved by one fails here. The numbers are the plan's, written out, not read from the module.
"""

import unittest

from updater import rules as r

T = 1_000_000.0   # an arbitrary "now"; every time below is relative to it


def quiet(now=T, started=T - 600, awake=T - 600, last_sound=None, last_key=None, hold_open=False, pages=()):
    return r.quiet(now, started, awake, last_sound, last_key, hold_open, list(pages))


class U1Quiet(unittest.TestCase):
    def test_no_page_and_a_long_watch_is_quiet(self):
        self.assertTrue(quiet())

    def test_the_worker_must_have_watched_60_s(self):
        self.assertFalse(quiet(started=T - 59.9, awake=T - 59.9))
        self.assertTrue(quiet(started=T - 60, awake=T - 60))

    def test_started_alone_is_not_enough_after_a_sleep(self):
        self.assertFalse(quiet(started=T - 600, awake=T - 59))
        self.assertFalse(quiet(started=T - 59, awake=T - 600))

    def test_never_watched_is_not_quiet(self):
        self.assertFalse(quiet(started=None))
        self.assertFalse(quiet(awake=None))

    def test_sound_in_the_last_60_s_blocks_it(self):
        self.assertFalse(quiet(last_sound=T - 59.9))
        self.assertTrue(quiet(last_sound=T - 60))

    def test_a_key_in_the_last_10_s_blocks_it(self):
        self.assertFalse(quiet(last_key=T - 9.9))
        self.assertTrue(quiet(last_key=T - 10))

    def test_an_open_hold_blocks_it(self):
        self.assertFalse(quiet(hold_open=True))

    def test_every_open_page_must_be_able_to_report(self):
        self.assertTrue(quiet(pages=[(5, True), (29.9, True)]))
        self.assertFalse(quiet(pages=[(5, True), (30, True)]))   # a page that stopped polling may still play
        self.assertFalse(quiet(pages=[(5, True), (1, False)]))   # an old page that never reported blocks it

    def test_a_look_after_a_sleep_starts_the_clock_again(self):
        self.assertEqual(r.awake_since(T, T - 500, T - 13), T - 500)       # LOOK + SLEPT later: still awake
        self.assertEqual(r.awake_since(T, T - 500, T - 13.1), T)           # later: the computer slept
        self.assertEqual(r.awake_since(T, None, T - 1), T)
        self.assertEqual(r.awake_since(T, T - 500, None), T)


class U2Moments(unittest.TestCase):
    def test_booting_before_any_sound_within_180_s(self):
        self.assertTrue(r.booting(T, T - 179.9, False))
        self.assertFalse(r.booting(T, T - 180, False))
        self.assertFalse(r.booting(T, T - 10, True))
        self.assertFalse(r.booting(T, None, False))

    def test_boot_ready_waits_8_s_for_a_page_that_kept_playing(self):
        self.assertFalse(r.boot_ready(T, T - 7.9, False))
        self.assertTrue(r.boot_ready(T, T - 8, False))
        self.assertFalse(r.boot_ready(T, T - 8, True))

    def test_boot_then_quiet_then_nothing(self):
        self.assertEqual(r.worker_moment(True, True), "boot")
        self.assertEqual(r.worker_moment(False, True), "quiet")
        self.assertEqual(r.worker_moment(False, False), "")

    def test_a_track_event_is_never_a_moment(self):
        for event in r.TRACK_EVENTS:
            self.assertEqual(r.worker_moment(False, False, event), "", event)
            self.assertEqual(r.worker_moment(False, True, event), "quiet", event)


class U3PauseMoment(unittest.TestCase):
    def test_every_page_paused_60_s(self):
        self.assertEqual(r.pause_moment(T, T - 600, [(T - 60, False), (T - 300, False)]), "pause")
        self.assertEqual(r.pause_moment(T, T - 600, [(T - 59.9, False), (T - 300, False)]), "")

    def test_a_playing_page_blocks_it(self):
        self.assertEqual(r.pause_moment(T, T - 600, [(None, False), (T - 300, False)]), "")

    def test_a_stall_is_not_a_pause(self):
        self.assertEqual(r.pause_moment(T, T - 600, [(T - 300, True)]), "")

    def test_no_page_with_the_worker_up_60_s(self):
        self.assertEqual(r.pause_moment(T, T - 60, []), "no_page")
        self.assertEqual(r.pause_moment(T, T - 59.9, []), "")
        self.assertEqual(r.pause_moment(T, None, []), "")


HOST = '<!doctype html>\n<script id="live-host">\n/* host */ check();\n</script>\n<body>{}</body>'


class U6Classes(unittest.TestCase):
    def test_none(self):
        for path in ("desktop/windows/exe/Frame.cs", "desktop/windows/exe/runtime-requirements.txt", "docs/adr/x.md",
                     "dev/SPEC.md", "tests/core/helper.py", ".github/workflows/tests.yml", "experiments/a/b.py",
                     "sources/test_thing.py", "README.md", "volume/notes.md", ".gitignore", ".gitattributes"):
            self.assertEqual(r.classify(path), "none", path)

    def test_page(self):
        for path in ("player.html", "ui/card.js", "app/icon-192.png"):
            self.assertEqual(r.classify(path), "page", path)

    def test_host(self):
        self.assertEqual(r.classify("player.html", host_differs=True), "host")
        self.assertEqual(r.classify("ui/card.js", host_differs=True), "page")

    def test_packages(self):
        self.assertEqual(r.classify("desktop/windows/runtime-lock.json"), "packages")

    def test_worker_and_unknown(self):
        for path in ("music.py", "updates.py", "volume/flow.py", "rules/x.json", "desktop/windows/hotkeys/keys.py",
                     "something/new.bin", "uix/a.js", "player.htm"):
            self.assertEqual(r.classify(path), "worker", path)

    def test_the_live_host_text(self):
        self.assertEqual(r.live_host(HOST), "\n/* host */ check();\n")
        self.assertIsNone(r.live_host("<body></body>"))
        self.assertEqual(r.live_host(HOST + "<script>later()</script>"), "\n/* host */ check();\n")   # its own end
        self.assertFalse(r.host_changed(HOST.format(1), HOST.format(2)))
        self.assertTrue(r.host_changed(HOST, HOST.replace("check()", "check(1)")))
        self.assertTrue(r.host_changed(HOST, "<body></body>"))

    def test_classes_of_a_change(self):
        self.assertEqual(r.classes(["README.md", "ui/a.js"]), {"page"})
        self.assertEqual(r.classes(["README.md"]), frozenset())
        self.assertEqual(r.classes(["player.html", "music.py"], host_differs=True), {"host", "worker"})

    def test_what_each_class_waits_for(self):
        self.assertTrue(r.needs_restart({"worker"}))
        self.assertTrue(r.needs_restart({"packages"}))
        self.assertFalse(r.needs_restart({"page", "host"}))
        self.assertTrue(r.needs_pause({"host"}))
        self.assertTrue(r.needs_pause({"packages"}))
        self.assertFalse(r.needs_pause({"page", "worker"}))


class U5U7Page(unittest.TestCase):
    def test_a_page_alone_is_written_in_place(self):
        self.assertTrue(r.page_in_place({"page"}))
        self.assertTrue(r.page_in_place(frozenset({"page"})))

    def test_a_page_behind_a_worker_change_or_a_reload_waits(self):
        self.assertFalse(r.page_in_place({"page", "worker"}))
        self.assertFalse(r.page_in_place({"page", "host"}))
        self.assertFalse(r.page_in_place(frozenset()))

    def test_ui_and_app_first_player_html_last(self):
        self.assertEqual(r.write_order(["player.html", "music.py", "ui/b.js", "app/a.png", "ui/a.js", "a.py"]),
                         ["app/a.png", "ui/a.js", "ui/b.js", "a.py", "music.py", "player.html"])


class U8U24Writes(unittest.TestCase):
    def test_keep_and_runtime_are_never_written(self):
        for path in ("cache/x", "auth/t.json", "state/update-settings.json", "library/a", "browser/b", "runtime/py",
                     "webview/c", "models/m", ".git/HEAD", "/etc/passwd", "ui/../state/x", "Cache/x", "./state/x",
                     "STATE/y", "ui//a.js", "ui\\a.js", "C:/x.py", "ui/", "state./x", "state /x", "\u017ftate/x"):
            self.assertFalse(r.writable(path), path)
        self.assertTrue(r.writable("music.py"))
        self.assertTrue(r.writable("ui/cache/x.js"))

    def test_only_changed_bytes_are_written(self):
        writes, deletes = r.exact_writes({"a.py", "b.py"}, {"a.py": "1", "b.py": "2", "c.py": "3"},
                                         {"a.py": "1", "b.py": "9"})
        self.assertEqual(writes, ["b.py", "c.py"])
        self.assertEqual(deletes, [])

    def test_only_files_of_the_previous_manifest_are_deleted(self):
        writes, deletes = r.exact_writes({"a.py", "old.py", "gone.py"}, {"a.py": "1"},
                                         {"a.py": "1", "old.py": "2", "mine.py": "3"})
        self.assertEqual(writes, [])
        self.assertEqual(deletes, ["old.py"])   # mine.py was never the update's; gone.py is already gone

    def test_keep_is_neither_written_nor_deleted(self):
        writes, deletes = r.exact_writes({"state/x"}, {"cache/y": "1"}, {"state/x": "2"})
        self.assertEqual((writes, deletes), ([], []))

    def test_a_rename_that_only_changes_case(self):
        # Windows sees one file under both names: deleting the old name would delete the new commit's file
        both = {"ui/Card2.js": "1", "ui/card2.js": "1"}
        self.assertEqual(r.exact_writes({"ui/Card2.js"}, {"ui/card2.js": "1"}, both), (["ui/card2.js"], []))
        self.assertEqual(r.exact_writes({"ui/card2.js"}, {"ui/card2.js": "1"}, both), ([], []))

    def test_source_sha_last(self):
        self.assertEqual(r.FINISH_ORDER, (".source-manifest", ".source-sha"))

    def test_three_backups_kept(self):
        self.assertEqual(r.backups_to_drop(["3", "1", "4", "2"]), ["1"])
        self.assertEqual(r.backups_to_drop(["3", "1", "2"]), [])


class U11Health(unittest.TestCase):
    def test_a_new_process_of_this_root_with_the_new_sha(self):
        good = {"pid": 2, "root": "R", "loaded_sha": "new"}
        self.assertTrue(r.answers_as_new(good, 1, "R", "new"))
        self.assertFalse(r.answers_as_new(dict(good, pid=1), 1, "R", "new"))
        self.assertFalse(r.answers_as_new(dict(good, pid=None), 1, "R", "new"))
        self.assertFalse(r.answers_as_new(dict(good, root="other"), 1, "R", "new"))
        self.assertFalse(r.answers_as_new(dict(good, loaded_sha="old"), 1, "R", "new"))
        self.assertFalse(r.answers_as_new(None, 1, "R", "new"))

    def test_healthy_after_120_s_alive(self):
        self.assertEqual(r.health(T, T - 900, T - 119.9, False, False), ("alive", ""))
        self.assertEqual(r.health(T, T - 900, T - 120, False, False), ("healthy", ""))

    def test_roll_back_only_on_evidence(self):
        self.assertEqual(r.health(T, T - 5, None, True, False), ("rollback", "exited"))
        self.assertEqual(r.health(T, T - 5, None, False, True), ("rollback", "traceback"))
        self.assertEqual(r.health(T, T - 5, T - 1, True, False), ("rollback", "exited"))

    def test_a_slow_start_is_waited_for_600_s(self):
        self.assertEqual(r.health(T, T - 599.9, None, False, False), ("wait", ""))
        self.assertEqual(r.health(T, T - 600, None, False, False), ("rollback", "timeout"))

    def test_three_times_the_measured_p90_when_longer(self):
        self.assertEqual(r.give_up_after(), 600)
        self.assertEqual(r.give_up_after(150), 600)
        self.assertEqual(r.give_up_after(300), 900)
        self.assertEqual(r.health(T, T - 899, None, False, False, p90=300), ("wait", ""))
        self.assertEqual(r.health(T, T - 900, None, False, False, p90=300), ("rollback", "timeout"))

    def test_git_mode_never_resets(self):
        self.assertEqual(r.rollback_action("git"), "log")
        self.assertEqual(r.rollback_action("token"), "restore")


class U12Quarantine(unittest.TestCase):
    def test_only_a_crash_quarantines(self):
        self.assertTrue(r.quarantines("exited"))
        self.assertTrue(r.quarantines("traceback"))
        self.assertFalse(r.quarantines("timeout"))
        self.assertFalse(r.quarantines(""))

    def test_it_expires_after_a_day(self):
        entry = r.quarantine(T, "bad")
        self.assertEqual(entry, {"sha": "bad", "until": T + 86400})
        self.assertTrue(r.quarantined(T + 86399, entry, "bad"))
        self.assertFalse(r.quarantined(T + 86400, entry, "bad"))

    def test_only_that_commit(self):
        self.assertFalse(r.quarantined(T, r.quarantine(T, "bad"), "newer"))
        self.assertFalse(r.quarantined(T, None, "bad"))
        self.assertFalse(r.quarantined(T, {"sha": "bad"}, "bad"))   # no end: lifted, never held for good

    def test_update_now_clears_it(self):
        self.assertFalse(r.quarantined(T, r.quarantine(T, "bad"), "bad", update_now=True))


class U13Recovery(unittest.TestCase):
    def test_another_root_or_no_journal_is_ignored(self):
        self.assertEqual(r.recover_action(None, "R", None), "none")
        self.assertEqual(r.recover_action({"root": "other", "phase": "begun"}, "R", None), "none")
        self.assertEqual(r.recover_action({"root": "R", "phase": "done"}, "R", None), "none")
        self.assertEqual(r.recover_action({"phase": "begun"}, "R", None), "none")   # no root: not provably ours

    def test_it_waits_while_a_helper_heartbeat_is_live(self):
        self.assertEqual(r.recover_action({"root": "R", "phase": "begun"}, "R", 14.9), "wait")
        self.assertEqual(r.recover_action({"root": "R", "phase": "begun"}, "R", 15), "undo")

    def test_finish_a_written_swap_undo_a_half_one(self):
        self.assertEqual(r.recover_action({"root": "R", "phase": "written"}, "R", None), "finish")
        self.assertEqual(r.recover_action({"root": "R", "phase": "begun"}, "R", None), "undo")
        self.assertEqual(r.recover_action({"root": "R", "phase": "odd"}, "R", None), "undo")   # unknown: the safe way


class U14Busy(unittest.TestCase):
    def test_every_busy_state_times_out(self):
        self.assertFalse(r.busy_expired(T, "check", T - 119))
        self.assertTrue(r.busy_expired(T, "check", T - 120))
        self.assertFalse(r.busy_expired(T, "download", T - 1799))
        self.assertTrue(r.busy_expired(T, "download", T - 1800))
        self.assertFalse(r.busy_expired(T, "write", T - 299))
        self.assertTrue(r.busy_expired(T, "write", T - 300))
        self.assertFalse(r.busy_expired(T, "restart", T - 899))
        self.assertTrue(r.busy_expired(T, "restart", T - 900))
        self.assertFalse(r.busy_expired(T, "odd", T - 1799))
        self.assertTrue(r.busy_expired(T, "odd", T - 1800))

    def test_not_busy_never_expires(self):
        self.assertFalse(r.busy_expired(T, "", T - 10_000))
        self.assertFalse(r.busy_expired(T, "check", None))


class U15Backoff(unittest.TestCase):
    def test_1_2_5_10_minutes(self):
        self.assertEqual([r.backoff(n) for n in range(7)], [0, 60, 120, 300, 600, 600, 600])

    def test_failing_for_an_hour_shows(self):
        self.assertFalse(r.failing_shown(T, T - 3599))
        self.assertTrue(r.failing_shown(T, T - 3600))
        self.assertFalse(r.failing_shown(T, None))


class U17Boundary(unittest.TestCase):
    def test_above_0_from_the_first_status(self):
        self.assertEqual(r.boundary_at(T, 0, None, None), 1)
        self.assertEqual(r.boundary_at(T, None, None, None), 1)

    def test_moves_at_the_start_of_a_pause(self):
        self.assertEqual(r.boundary_at(T, T - 100, T - 60, None), T)
        self.assertEqual(r.boundary_at(T + 1, T, T, None), T)   # stamped on the pause's first tick: once

    def test_and_every_300_s_while_it_lasts(self):
        self.assertEqual(r.boundary_at(T, T - 299, T - 600, None), T - 299)
        self.assertEqual(r.boundary_at(T, T - 300, T - 600, None), T)

    def test_never_outside_a_pause(self):
        self.assertEqual(r.boundary_at(T, T - 10_000, None, None), T - 10_000)

    def test_never_within_300_s_of_a_restart(self):
        self.assertEqual(r.boundary_at(T, T - 10_000, T - 60, T - 299), T - 10_000)
        self.assertEqual(r.boundary_at(T, T - 10_000, T - 60, T - 300), T)

    def test_never_decreases(self):
        self.assertEqual(r.boundary_at(T, T + 50, T - 600, None), T + 50)
        self.assertEqual(r.boundary_at(T, T + 50, T + 100, None), T + 50)   # the clock was set back


class U18ExeSwap(unittest.TestCase):
    def test_on_the_grant(self):
        self.assertTrue(r.exe_swap_allowed("pause", False, True))
        self.assertTrue(r.exe_swap_allowed("no_page", False, True))
        self.assertFalse(r.exe_swap_allowed("", False, True))
        self.assertFalse(r.exe_swap_allowed("quiet", False, True))
        self.assertFalse(r.exe_swap_allowed("pause", True, True))
        self.assertFalse(r.exe_swap_allowed("pause", False, False))

    def test_after_5_minutes_dead(self):
        self.assertFalse(r.exe_swap_dead(T, T - 900, T - 299, None, None))
        self.assertTrue(r.exe_swap_dead(T, T - 900, T - 300, None, None))

    def test_never_answered_counts_from_the_exe_start(self):
        self.assertFalse(r.exe_swap_dead(T, T - 299, None, None, None))
        self.assertTrue(r.exe_swap_dead(T, T - 300, None, None, None))
        self.assertFalse(r.exe_swap_dead(T, T - 10, T - 900, None, None))   # an answer older than the exe

    def test_not_while_a_helper_or_a_lease_lives(self):
        self.assertFalse(r.exe_swap_dead(T, T - 900, None, 14, None))
        self.assertTrue(r.exe_swap_dead(T, T - 900, None, 15, None))
        self.assertFalse(r.exe_swap_dead(T, T - 900, None, None, T - 179))
        self.assertTrue(r.exe_swap_dead(T, T - 900, None, None, T - 180))

    def test_a_lease_lasts_3_minutes(self):
        self.assertTrue(r.lease_live(T, T - 179.9))
        self.assertFalse(r.lease_live(T, T - 180))
        self.assertFalse(r.lease_live(T, None))


class U19StartPaused(unittest.TestCase):
    def test_after_a_swap_the_module_made_in_a_pause(self):
        self.assertTrue(r.start_paused(T, {"kind": "lease", "at": T - 120, "moment": "pause"}))
        self.assertTrue(r.start_paused(T, {"kind": "host_write", "at": T - 1, "moment": "pause"}))

    def test_not_long_after(self):
        self.assertFalse(r.start_paused(T, {"kind": "lease", "at": T - 120.1, "moment": "pause"}))

    def test_never_after_a_grant_alone_or_no_page(self):
        self.assertFalse(r.start_paused(T, {"kind": "grant", "at": T - 1, "moment": "pause"}))
        self.assertFalse(r.start_paused(T, {"kind": "lease", "at": T - 1, "moment": "no_page"}))
        self.assertFalse(r.start_paused(T, None))
        self.assertFalse(r.start_paused(T, {"kind": "lease", "moment": "pause"}))
        self.assertFalse(r.start_paused(T, {"kind": "lease", "at": T - 1}))   # no moment: not a pause


class U20U21Spacing(unittest.TestCase):
    def test_two_restarts_10_minutes_apart(self):
        self.assertFalse(r.restart_spaced(T, T - 599))
        self.assertTrue(r.restart_spaced(T, T - 600))
        self.assertTrue(r.restart_spaced(T, None))

    def test_unless_a_rollback_or_a_changed_disk_in_silence(self):
        self.assertTrue(r.restart_spaced(T, T - 1, rollback=True))
        self.assertTrue(r.restart_spaced(T, T - 1, disk_changed_silent=True))

    def test_aggressive_updates_restart_without_the_spacing(self):
        self.assertTrue(r.restart_spaced(T, T - 1, aggressive=True))
        self.assertFalse(r.restart_spaced(T, T - 1, aggressive=True, last_failed=True), "a failed commit is not retried every minute")
        self.assertTrue(r.restart_spaced(T, T - 600, aggressive=True, last_failed=True))

    def test_one_period_one_action(self):
        self.assertEqual(r.next_action(True, True, True, True), "")
        self.assertEqual(r.next_action(False, True, False, False), "worker")
        self.assertEqual(r.next_action(False, False, True, False), "exe")
        self.assertEqual(r.next_action(False, False, False, True), "")
        self.assertEqual(r.next_action(False, True, False, True), "worker")   # owed, but no exe moment: no waste

    def test_no_starvation(self):
        self.assertEqual(r.next_action(False, True, True, False), "worker")
        self.assertEqual(r.next_action(False, True, True, True), "exe")


class U25Aggressive(unittest.TestCase):
    def test_every_moment_is_a_moment(self):
        self.assertEqual(r.worker_moment(False, False, aggressive=True), "aggressive")
        self.assertEqual(r.worker_moment(False, False, "end", True), "aggressive")
        self.assertEqual(r.worker_moment(True, True, aggressive=True), "boot")   # the start keeps its name
        self.assertEqual(r.worker_moment(False, True, aggressive=True), "quiet")
        self.assertEqual(r.worker_moment(False, False, aggressive=False), "")

    def test_the_exe_swaps_at_once_but_never_during_a_worker_transaction(self):
        self.assertTrue(r.exe_swap_allowed("", False, False, aggressive=True))
        self.assertTrue(r.exe_swap_allowed("quiet", False, True, aggressive=True))
        self.assertFalse(r.exe_swap_allowed("pause", True, True, aggressive=True))
        self.assertFalse(r.exe_swap_allowed("", False, True, aggressive=False))

    def test_checks_every_minute(self):
        self.assertEqual(r.check_every(True), 60)
        self.assertEqual(r.check_every(False), 600)

    def test_a_page_applies_with_either_switch(self):
        self.assertTrue(r.page_applies(True, False))
        self.assertTrue(r.page_applies(False, True))
        self.assertFalse(r.page_applies(False, False))


class Purity(unittest.TestCase):
    def test_the_rules_import_nothing_but_re(self):
        import ast
        from tests.paths import ROOT
        tree = ast.parse((ROOT / "updater" / "rules.py").read_text(encoding="utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add(node.module)
        self.assertEqual(names, {"re"})
        called = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        self.assertFalse(called & {"open", "__import__", "eval", "exec", "compile", "input", "print", "globals"})


if __name__ == "__main__":
    unittest.main()
