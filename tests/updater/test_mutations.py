"""A mutation gate for updater/rules.py (#412): breaking any one update rule must fail a test.

Each mutant is a small edit of the rules' source that breaks one rule of the plan in #330; it is loaded in place of
`updater.rules`, the rules' tests run against it, and at least one assertion must fail (an exception alone does not
count: it would mean the tests crash rather than catch the break). The tests are the pinned examples (test_rules.py)
and the invariant walks written from the plan (test_rules_invariants.py). The unmutated source must pass them all, so
a surviving mutant means the tests miss that rule. When rules.py changes so that a mutant no longer applies, update the
mutant; never drop it without a replacement that breaks the same rule.
"""

import importlib.util
import sys
import time
import unittest

import updater
import updater.rules
from tests.paths import ROOT

RULES = ROOT / 'updater' / 'rules.py'
SUITES = [ROOT / 'tests' / 'updater' / 'test_rules.py', ROOT / 'tests' / 'updater' / 'test_rules_invariants.py']

# (the rule it breaks, the text in rules.py, its replacement); the text must occur exactly once.
MUTANTS = [
    # U1 quiet
    ('U1 a longer gap still counts as awake', 'SLEPT = 3 ', 'SLEPT = 4 '),
    ('U1 a gap of exactly LOOK + SLEPT is a sleep', 'now - looked > LOOK + SLEPT', 'now - looked >= LOOK + SLEPT'),
    ('U1 a first look keeps an old clock', 'if awake is None or looked is None or now - looked > LOOK + SLEPT:',
     'if awake is None or (looked is not None and now - looked > LOOK + SLEPT):'),
    ('U1 quiet one second early', 'QUIET_FOR = 60 ', 'QUIET_FOR = 59 '),
    ('U1 the worker need not have watched', 'if now - started < QUIET_FOR or now - awake < QUIET_FOR:',
     'if now - awake < QUIET_FOR:'),
    ('U1 a sleep does not start the clock again', 'if now - started < QUIET_FOR or now - awake < QUIET_FOR:',
     'if now - started < QUIET_FOR:'),
    ('U1 sound only blocks for the key time', 'now - last_sound < QUIET_FOR', 'now - last_sound < KEY_QUIET'),
    ('U1 keys block one second less', 'KEY_QUIET = 10 ', 'KEY_QUIET = 9 '),
    ('U1 an open hold is ignored', '    if hold_open:\n        return False\n', ''),
    ('U1 a page that never reported counts as silent', 'return reported and polled < POLL_FRESH',
     'return polled < POLL_FRESH'),
    ('U1 a poll exactly 30 s old is fresh', 'reported and polled < POLL_FRESH', 'reported and polled <= POLL_FRESH'),
    ('U1 one silent page is enough', 'return all(can_report(page) for page in pages)',
     'return not pages or any(can_report(page) for page in pages)'),
    # U2, U2a moments of a worker update
    ('U2a the boot window is longer', 'BOOT_WINDOW = 180 ', 'BOOT_WINDOW = 181 '),
    ('U2a the boot grace is shorter', 'BOOT_GRACE = 8 ', 'BOOT_GRACE = 7 '),
    ('U2a booting after a page sounded', ' and not ever_sounded', ''),
    ('U2a boot ready without the grace', ' and now - started >= BOOT_GRACE', ''),
    ('U2 a track event is a moment', '    return ""\n\n\n# U3', '    return "track" if event else ""\n\n\n# U3'),
    ('U2 quiet wins over boot', 'if is_boot_ready:\n        return "boot"\n    if is_quiet:\n        return "quiet"',
     'if is_quiet:\n        return "quiet"\n    if is_boot_ready:\n        return "boot"'),
    # U3 moments of an exe swap, a reload, a package install
    ('U3 a pause one second short', 'PAUSE_FOR = 60 ', 'PAUSE_FOR = 59 '),
    ('U3 a stall counts as a pause', 'if stalled or paused_since is None', 'if paused_since is None'),
    ('U3 no page open is a moment at once',
     'return "no_page" if worker_up is not None and now - worker_up >= PAUSE_FOR else ""', 'return "no_page"'),
    ('U3 one paused page is enough', '            return ""\n    return "pause"',
     '            continue\n    return "pause"'),
    # U6 classes
    ('U6 a doc restarts the worker', ' or name.endswith(".md")', ''),
    ('U6 a test file restarts the worker', 'name.startswith("test_") or ', ''),
    ('U6 the exe sources restart the worker', '("desktop/windows/exe/", "docs/"', '("docs/"'),
    ('U6 a live-host change is a plain page', 'return "host" if host_differs else "page"', 'return "page"'),
    ('U6 the runtime lock is plain worker code', 'PACKAGES_FILES = ("desktop/windows/runtime-lock.json",)',
     'PACKAGES_FILES = ()'),
    ('U6 an unknown file needs nothing', '    return "worker"\n\n\ndef classes', '    return "none"\n\n\ndef classes'),
    ('U6 a folder that only starts like ui is a page', 'PAGE_FOLDERS = ("ui/", "app/")', 'PAGE_FOLDERS = ("ui", "app/")'),
    ('U6 the live host ends at the last script', r"(.*?)</script>", r"(.*)</script>"),
    ('U6 packages need no restart', 'return "worker" in kinds or "packages" in kinds', 'return "worker" in kinds'),
    ('U6 a reload needs no pause', 'return "host" in kinds or "packages" in kinds', 'return "packages" in kinds'),
    # U5, U7 the page
    ('U5 a page goes in place beside a worker change', 'return kinds == {"page"}', 'return "page" in kinds'),
    ('U7 player.html is not last', '            return 2\n        return 1', '            return 0\n        return 1'),
    # U8, U24 writes
    ('U24 runtime/ is written', '"browser/", "runtime/", ', '"browser/", '),
    ('U24 an empty part is written', 'any(part in ("", ".", "..") for part in parts)', 'False'),
    ('U24 a part ending in a dot (.. included) is written', '    if any(part.endswith((".", " ")) for part in parts):\n        return False\n', ''),
    ('U24 a non-ASCII path is written', ' or not path.isascii()', ''),
    ('U24 KEEP in other case is written', 'return not path.lower().startswith(KEEP)', 'return not path.startswith(KEEP)'),
    ('U8 equal bytes are written again', 'if (current.get(p) != h or p in renamed) and writable(p)',
     'if writable(p)'),
    ('U8 a file the update never brought is deleted', 'for p in previous_manifest\n                     if p not in new_files',
     'for p in current\n                     if p not in new_files'),
    ('U8 a case-only rename deletes the new file on Windows', ' and p.casefold() not in folded and p in current',
     ' and p in current'),
    ('U8 a case-only rename keeps the old name on disk', '(current.get(p) != h or p in renamed)',
     '(current.get(p) != h)'),
    ('U8 KEEP is deleted', 'and p in current and writable(p))', 'and p in current)'),
    ('U8 two backups kept', 'BACKUPS_KEPT = 3', 'BACKUPS_KEPT = 2'),
    ('U8 .source-sha before the manifest', '(".source-manifest", ".source-sha")', '(".source-sha", ".source-manifest")'),
    # U11 health
    ('U11 healthy a second early', 'HEALTH_ALIVE = 120 ', 'HEALTH_ALIVE = 119 '),
    ('U11 a slow start given up a second early', 'HEALTH_GIVE_UP = 600 ', 'HEALTH_GIVE_UP = 599 '),
    ('U11 the measured p90 is ignored', 'max(HEALTH_GIVE_UP, HEALTH_P90_TIMES * p90) if p90 else',
     'HEALTH_GIVE_UP if p90 else'),
    ('U11 an answer after the limit is rolled back', '    if answered_since is not None:\n',
     '    if answered_since is not None and now - started_at < give_up_after(p90):\n'),
    ('U11 an exit after the first answer is no failure', '    if exited:\n',
     '    if exited and answered_since is None:\n'),
    ('U11 the old pid passes as new', 'answer.get("pid") not in (None, old_pid)', 'answer.get("pid") is not None'),
    ('U11 another root passes', ' and answer.get("root") == root', ''),
    ('U11 a git checkout is reset', 'return "log" if mode == "git" else "restore"', 'return "restore"'),
    # U12 quarantine
    ('U12 a timeout quarantines', 'return reason in ("exited", "traceback")', 'return bool(reason)'),
    ('U12 quarantine never expires', ' and now < entry.get("until", 0)', ''),
    ('U12 update-now does not clear it', 'and not update_now ', ''),
    ('U12 quarantine lasts longer', 'QUARANTINE_FOR = 24 * 3600', 'QUARANTINE_FOR = 25 * 3600'),
    ('U12 every commit is held back', ' and entry.get("sha") == sha', ''),
    # U13 recovery
    ('U13 a journal of another root is acted on', ' or journal.get("root") != root', ''),
    ('U13 a heartbeat counts as live longer', 'HEARTBEAT_LIVE = 15 ', 'HEARTBEAT_LIVE = 16 '),
    ('U13 recovery does not wait for a live helper', '        return "wait"', '        return "undo"'),
    ('U13 an unknown phase is finished', 'return "finish" if journal.get("phase") == "written" else "undo"',
     'return "undo" if journal.get("phase") == "begun" else "finish"'),
    ('U13 a written swap is undone', 'return "finish" if journal.get("phase") == "written" else "undo"',
     'return "undo"'),
    # U14, U15
    ('U14 a check stays busy longer', '"check": 120', '"check": 121'),
    ('U14 a write stays busy longer', '"write": 300', '"write": 301'),
    ('U14 a download stays busy longer', '"download": 1800', '"download": 1801'),
    ('U14 an unknown busy state never times out', 'BUSY_MAX.get(busy, max(BUSY_MAX.values()))',
     'BUSY_MAX.get(busy, float("inf"))'),
    ('U15 back-off without a cap', 'return BACKOFF[min(failures, len(BACKOFF)) - 1]',
     'return BACKOFF[min(failures, len(BACKOFF)) - 1] * max(1, failures - 3)'),
    ('U15 the last back-off is longer', 'BACKOFF = (60, 120, 300, 600)', 'BACKOFF = (60, 120, 300, 900)'),
    ('U15 failing shows a second early', 'FAILING_SHOWN = 3600 ', 'FAILING_SHOWN = 3599 '),
    # U17 boundary_at
    ('U17 boundary_at starts at 0', 'kept = max(previous or 0, 1)', 'kept = previous or 0'),
    ('U17 boundary_at moves outside a pause', '    if pause_since is None:\n        return kept\n',
     '    if pause_since is None:\n        pause_since = now\n'),
    ('U17 boundary_at moves right after a restart',
     '    if restarted_at is not None and now - restarted_at < BOUNDARY_AFTER_RESTART:\n        return kept\n', ''),
    ('U17 boundary_at moves a second later', 'BOUNDARY_EVERY = 300 ', 'BOUNDARY_EVERY = 301 '),
    ('U17 boundary_at can decrease', 'return max(kept, now)', 'return now'),
    ('U17 boundary_at misses the start of a pause', 'if kept >= pause_since and now - kept < BOUNDARY_EVERY:',
     'if now - kept < BOUNDARY_EVERY:'),
    ('U17 boundary_at moves twice at the start of a pause', 'if kept >= pause_since and', 'if kept > pause_since and'),
    # U18 the exe
    ('U18 the grant ignores auto_exe', '(moment in ("pause", "no_page") and auto_exe)', '(moment in ("pause", "no_page"))'),
    ('U18 a grant during a worker transaction', '    if worker_busy:\n        return False\n    return aggressive', '    return aggressive'),
    ('U18 a quiet moment is a grant', 'moment in ("pause", "no_page")', 'moment in ("pause", "no_page", "quiet")'),
    ('U18 dead a second early', 'DEAD_S = 300 ', 'DEAD_S = 299 '),
    ('U18 a lease does not block', 'return not lease_live(now, lease_at)', 'return True'),
    ('U18 a never-answering worker is dead at the exe start', 'since = started if last_answer is None else',
     'since = float("-inf") if last_answer is None else'),
    ('U18 a lease lasts longer', 'LEASE_MAX = 180 ', 'LEASE_MAX = 181 '),
    ('U18 a live helper does not block a dead swap',
     '    if heartbeat_age is not None and heartbeat_age < HEARTBEAT_LIVE:\n        return False\n    return not',
     '    return not'),
    # U19 start paused
    ('U19 a grant alone starts paused', '("lease", "host_write")', '("lease", "host_write", "grant")'),
    ('U19 no page open starts paused', ' or performed.get("moment") != "pause"', ''),
    ('U19 starts paused a second longer', 'START_PAUSED_WITHIN = 120 ', 'START_PAUSED_WITHIN = 121 '),
    # U20, U21 spacing
    ('U21 restarts a second closer', 'RESTART_SPACING = 600 ', 'RESTART_SPACING = 599 '),
    ('U21 a rollback waits for the spacing', 'if rollback or disk_changed_silent or (aggressive and not last_failed) or last_restart is None:',
     'if disk_changed_silent or (aggressive and not last_failed) or last_restart is None:'),
    ('U20 a changed disk waits for the spacing', 'if rollback or disk_changed_silent or (aggressive and not last_failed) or last_restart is None:',
     'if rollback or (aggressive and not last_failed) or last_restart is None:'),
    ('U21 a period is shared', '    if period_used:\n        return ""\n', ''),
    ('U21 the exe starves', 'if exe_ready and (exe_owed or not worker_ready):', 'if exe_ready and not worker_ready:'),
    ('U21 the worker starves while the exe is owed', '    if worker_ready:\n', '    if worker_ready and not exe_owed:\n'),
    ('U21 the exe always goes first', 'if exe_ready and (exe_owed or not worker_ready):', 'if exe_ready:'),
    # U25 aggressive updates
    ('U25 aggressive is not a worker moment', '    if aggressive:\n        return "aggressive"\n', ''),
    ('U25 aggressive wins over boot', '    if is_boot_ready:\n        return "boot"\n    if is_quiet:\n        return "quiet"\n    if aggressive:\n        return "aggressive"\n',
     '    if aggressive:\n        return "aggressive"\n    if is_boot_ready:\n        return "boot"\n    if is_quiet:\n        return "quiet"\n'),
    ('U25 aggressive skips the spacing after a failed restart too', '(aggressive and not last_failed)', 'aggressive'),
    ('U25 an aggressive exe waits for a pause', 'return aggressive or (moment', 'return (moment'),
    ('U25 an aggressive exe still needs auto_exe', 'return aggressive or (moment in ("pause", "no_page") and auto_exe)',
     'return (aggressive or moment in ("pause", "no_page")) and auto_exe'),
    ('U25 aggressive restarts wait for the spacing', 'if rollback or disk_changed_silent or (aggressive and not last_failed) or last_restart is None:',
     'if rollback or disk_changed_silent or last_restart is None:'),
    ('U25 aggressive checks every 10 minutes too', 'return AGGRESSIVE_EVERY if aggressive else CHECK_EVERY',
     'return CHECK_EVERY'),
    ('U25 aggressive checks a second later', 'AGGRESSIVE_EVERY = 60 ', 'AGGRESSIVE_EVERY = 61 '),
    ('U25 checks a second later', 'CHECK_EVERY = 600 ', 'CHECK_EVERY = 601 '),
    ('U25 a page waits for auto_web', 'return bool(auto_web or aggressive)', 'return bool(auto_web)'),
    ('U25 a page always applies', 'return bool(auto_web or aggressive)', 'return True'),
]


def load(source):
    """A module made from `source` in place of updater.rules."""
    spec = importlib.util.spec_from_loader('updater.rules', loader=None, origin=str(RULES))
    module = importlib.util.module_from_spec(spec)
    module.__file__ = str(RULES)
    exec(compile(source, str(RULES), 'exec'), module.__dict__)
    return module


class StopAtFailure(unittest.TestResult):
    """Stops the run at the first failed assertion: one is enough to kill a mutant."""

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.stop()

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None and issubclass(err[0], test.failureException):
            self.stop()


_CODE = {}


def suite_code(path):
    if path not in _CODE:
        _CODE[path] = compile(path.read_text(encoding='utf-8'), str(path), 'exec')
    return _CODE[path]


def run_suites(source):
    """Runs the rules' tests against `source` in place of updater/rules.py; stops at the first failed assertion."""
    saved = sys.modules['updater.rules'], updater.rules
    try:
        sys.modules['updater.rules'] = updater.rules = load(source)
        suite = unittest.TestSuite()
        for path in SUITES:
            name = f'tests.updater._gate_{path.stem}'
            spec = importlib.util.spec_from_loader(name, loader=None, origin=str(path))
            module = importlib.util.module_from_spec(spec)
            module.__file__ = str(path)
            sys.modules[name] = module
            try:
                exec(suite_code(path), module.__dict__)
            finally:
                del sys.modules[name]
            suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(module))
        result = StopAtFailure()
        suite.run(result)
        return result
    finally:
        sys.modules['updater.rules'], updater.rules = saved


class MutationGate(unittest.TestCase):
    def test_the_unmutated_rules_pass(self):
        result = run_suites(RULES.read_text(encoding='utf-8'))
        self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
        self.assertGreater(result.testsRun, 60)

    def test_every_mutant_fails_a_test(self):
        source = RULES.read_text(encoding='utf-8')
        self.assertGreaterEqual(len(MUTANTS), 40)
        self.assertEqual(len({rule for rule, _, _ in MUTANTS}), len(MUTANTS), 'two mutants share a name')
        started = time.monotonic()
        for rule, old, new in MUTANTS:
            with self.subTest(rule):
                self.assertEqual(source.count(old), 1, 'the mutant no longer applies to rules.py: update it')
                result = run_suites(source.replace(old, new))
                self.assertTrue(result.failures, 'no test assertion fails when this rule is broken'
                                + (f' (only errors: {result.errors[0][0].id()})' if result.errors else ''))
        self.assertLess(time.monotonic() - started, 60)

    def test_every_rule_of_the_plan_has_a_mutant(self):
        names = ' '.join(rule for rule, _, _ in MUTANTS)
        for rule in ('U1 ', 'U2 ', 'U2a ', 'U3 ', 'U5 ', 'U6 ', 'U7 ', 'U8 ', 'U11 ', 'U12 ', 'U13 ', 'U14 ', 'U15 ',
                     'U17 ', 'U18 ', 'U19 ', 'U20 ', 'U21 ', 'U24 '):
            self.assertIn(rule, names)


if __name__ == "__main__":
    unittest.main()
