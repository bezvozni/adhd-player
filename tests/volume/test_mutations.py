"""A mutation gate for volume/flow.py: breaking any one volume rule must fail a test.

The audit of 2026-12-29 found that 11 of 18 deliberate rule breaks passed the page tests (V19). Here each mutant is a
small edit of the flow's source that breaks one rule; it is loaded in place of `volume.flow`, the flow's tests run
against it, and at least one of them must fail. The tests are the pinned examples (test_flow.py) and the independent
invariant walks written from the contract alone (test_flow_invariants.py). The unmutated source must pass them all, so
a surviving mutant means the tests miss that rule. When flow.py changes so that a mutant no longer applies, update the
mutant, never drop it without a replacement that breaks the same rule.
"""

import importlib.util
import sys
import time
import unittest

import volume
import volume.flow
from tests.paths import ROOT

FLOW = ROOT / 'volume' / 'flow.py'
SUITES = [ROOT / 'tests' / 'volume' / 'test_flow.py', ROOT / 'tests' / 'volume' / 'test_flow_invariants.py']

# (the rule it breaks, the text in flow.py, its replacement); the text must occur exactly once.
MUTANTS = [
    ('R2 the drain comes later', 'DRAIN_MIN_MS = 10_000', 'DRAIN_MIN_MS = 10_250'),
    ('R2 the drain waits one interval too long', 'if now - self.last_drain_at < interval:',
     'if now - self.last_drain_at <= interval:'),
    ('R2 raises do not slow the drain', 'DRAIN_MIN_MS * (1 + len(self.raise_times))', 'DRAIN_MIN_MS'),
    ('R2 no cap on the interval', 'interval = min(DRAIN_MAX_MS, ', 'interval = min(10 * DRAIN_MAX_MS, '),
    ('R2 a raise counts one ms too long', 'now - t < RAISE_WINDOW_MS', 'now - t <= RAISE_WINDOW_MS'),
    ('R2 drain below the floor', 'self.gain_db = max(GAIN_FLOOR_DB, self.gain_db + DRAIN_DB)',
     'self.gain_db = self.gain_db + DRAIN_DB'),
    ('R2 drain while silent',
     "        if not (self.lead and self.audible):\n            return\n        self.raise_times",
     "        if not self.lead:\n            return\n        self.raise_times"),
    ('R3 the settle comes one ms late', "if gesture is None or now - gesture['last_at'] < SETTLE_MS:",
     "if gesture is None or now - gesture['last_at'] <= SETTLE_MS:"),
    ('R3 a smaller raise is a like', 'RAISE_DB = 0.5 ', 'RAISE_DB = 0.45 '),
    ('R3 RAISE_DB applied to lowerings', 'elif net <= -LOWER_DB:', 'elif net <= -RAISE_DB:'),
    ('R3 a raise lowers the level after the drain (no max)',
     "self.levels[self._key] = heard if level is None else max(level, heard)", 'self.levels[self._key] = heard'),
    ('R3 a gesture counts without sound', "if not gesture['sounded'] or not self.lead:", 'if not self.lead:'),
    ('R3 sound later in the gesture does not count',
     "self.gesture['sounded'] = self.gesture['sounded'] or heard_now", 'pass'),
    ('R3 a hundredth is a gesture threshold of 0.05', 'abs(db - self.windows_db) > EPS_DB',
     'abs(db - self.windows_db) > 0.05'),
    ('R4 the down step is not made up by the gain', 'self.gain_db = min(GAIN_CEIL_DB, self.gain_db + credited)',
     'self.gain_db = min(GAIN_CEIL_DB, self.gain_db)'),
    ('R4 skip the wait for the page (up step)',
     "if pending['ready_at'] is None and self.applied_db <= pending['target_gain'] + EPS_DB:",
     "if pending['ready_at'] is None:"),
    ('R4 no margin after the page answers', 'ACK_MARGIN_MS = 150', 'ACK_MARGIN_MS = 0'),
    ('R4 a longer wait for the page', 'ACK_TIMEOUT_MS = 2_000', 'ACK_TIMEOUT_MS = 2_500'),
    ('R4 no rest', 'REST_MS = 30_000', 'REST_MS = 0'),
    ('R4 the down step does not wait for the page',
     "self.pending = {'kind': 'down', 'phase': 'await_apply'", "self.pending = None and {'kind': 'down'"),
    ('R4 the up step keeps the gain Windows did not give',
     'self.gain_db = min(self.gain_db + max(0.0, want - credited), self._up_gain_before(), GAIN_CEIL_DB)', 'pass'),
    ('R4 no overshoot correction on an up step',
     '# Overshoot: Windows gave more than asked, so the gain drops by the excess (R1).\n'
     '                self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - excess)', 'pass'),
    ('R4 a step that did not move does not grow the next',
     'self.stuck = min(MAX_STUCK, self.stuck + 1) if credited < EPS_DB else 0', 'self.stuck = 0'),
    ('R4 steps grow without a cap', 'MAX_STUCK = 5', 'MAX_STUCK = 6'),
    ('R4 steps ignore the endpoint increment', 'return math.floor(db / self.inc_db + 1e-9) * self.inc_db', 'return db'),
    ('R4 return on a coarse endpoint', ' or self.inc_db > MAX_INC_FOR_RETURN_DB:', ':'),
    ('R4 return when the audio is elsewhere', 'if not (self.lead and self.audible and self.routed)',
     'if not (self.lead and self.audible)'),
    ('R4 more than one step every 2 s', 'MOVE_EVERY_MS = 2_000', 'MOVE_EVERY_MS = 1_000'),
    ('R4 a wider home band', 'HOME_BAND_PCT = 1.0', 'HOME_BAND_PCT = 2.0'),
    ('R4 the whole move is credited', 'want + max(self.inc_db, EPS_DB)', 'want + 100'),
    ('R4 a changed step_up keeps its lowered gain',
     "            if kind == 'step_up':\n                self._restore_up_gain()\n            if kind in STEPS:\n"
     "                self.pending = None\n            self._windows_read",
     "            if kind in STEPS:\n                self.pending = None\n            self._windows_read"),
    ('R4 a listener change does not cancel an up step waiting for the page',
     "if self.pending is not None and self.pending['phase'] == 'await_page':", 'if False:'),
    ('R5 a half instead of a third', '(1 - r) / 3', '(1 - r) / 2'),
    ('R5 the gain takes everything', 'to_gain = min(up, -self.gain_db)', 'to_gain = up'),
    ('R5 a tap near the level still raises', 'AT_LEVEL_DB = 0.05', 'AT_LEVEL_DB = 0.0'),
    ('R5 Windows rises at 100%', 'if not self.routed or self.windows_pct >= 100:', 'if not self.routed:'),
    ('R5 the tap publishes its gain after the Set', 'isinstance(action, (SetWindows, SetWindowsPct, Like))]',
     'isinstance(action, Like)]'),
    ('R5 a tap while silent', "        if not self.audible:\n            return [], 'silent'", ''),
    ("R5 the tap's Windows move counts as the hand", "self.gesture['start_db'] += credited", 'pass'),
    ('R5 no overshoot correction on a tap',
     "# A tap's Windows part overshot: the gain drops by the excess, so the tap lands where it was planned.\n"
     '                self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - excess)', 'pass'),
    ('R6 holds faster than every 75 ms', 'HOLD_EVERY_MS = 75', 'HOLD_EVERY_MS = 0'),
    ('R6 the hold outlives its lease', 'HOLD_LEASE_MS = 150', 'HOLD_LEASE_MS = 1_000'),
    ('R6 a hold lowers 3 points', 'HOLD_STEP_PCT = 2.0', 'HOLD_STEP_PCT = 3.0'),
    ('R7 no clamp in silence', "        if self.lead and not self.audible:\n            self._clamp('silence', out)\n",
     ''),
    ('R7 no clamp when the music starts', "            self._clamp('starts sounding', out)\n", '            pass\n'),
    ('R7 no clamp at lead entry', "            self._clamp('lead entry', out)\n", '            pass\n'),
    ('R7 no clamp on a device change', "        self._clamp('device', out)\n", ''),
    ('R7 the clamp ignores the floor', 'gain = max(GAIN_FLOOR_DB, min(self.gain_db, level - self.windows_db))',
     'gain = min(self.gain_db, level - self.windows_db)'),
    ('R7 the page never goes stale', 'SOUNDING_STALE_MS = 15_000', 'SOUNDING_STALE_MS = 15_001'),
    ('R8 no first look', '        self._first_look(out)\n', ''),
    ('R9 the unknown device level is not moved', "self.levels[self.device_id] = self.levels.pop('')", 'pass'),
    ('adopt: the store wins over the gain the page plays', 'if _finite(applied):\n            gain = float(applied)',
     'if False:\n            gain = float(applied)'),
    ('adopt again may be louder', 'gain = min(self.gain_db, gain)', 'gain = gain'),
    ('adopt keeps a NaN level', "{str(k): float(v) for k, v in stored.items() if _finite(v)}",
     '{str(k): float(v) for k, v in stored.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}'),
    ('the like moment does not move on', "round(moment['pos'] + (now - self._moment_at) / 1000, 3)",
     "round(moment['pos'], 3)"),
    # Found by the independent invariant suite (test_flow_invariants.py) in the cross-check of #282.
    ("R1 an up step's overshoot beyond one increment is the listener's", 'credited = max(0.0, moved)',
     'credited = max(0.0, min(moved, want + max(self.inc_db, EPS_DB)))'),
    ('R4 the up step raises Windows while the music is silent',
     "if self.audible and self.routed:\n                    pending['phase'] = 'setting'",
     "if self.routed:\n                    pending['phase'] = 'setting'"),
    ('R4 the up step raises Windows while the audio plays elsewhere',
     "if self.audible and self.routed:\n                    pending['phase'] = 'setting'",
     "if self.audible:\n                    pending['phase'] = 'setting'"),
    ('R4 an up step waits for the music forever',
     "elif now >= pending['deadline']:\n                    # R4 moves Windows only while audible",
     "elif False:\n                    # R4 moves Windows only while audible"),
    ('R4 an up step starts while the page still plays an older gain',
     'if self.applied_db is None or abs(self.applied_db - self.gain_db) > EPS_DB:\n                return',
     'if self.applied_db is None:\n                return'),
    ('R4 a refused step does not space the next one',
     "if kind in STEPS:\n            # R4: one step at most every MOVE_EVERY_MS",
     "if kind in STEPS and outcome == 'moved':\n            # R4: one step at most every MOVE_EVERY_MS"),
    ('R2 raise times from a restarted clock slow the drain', 'if _finite(t) and t <= now]', 'if _finite(t)]'),
    ('R9 lead entry leaves the unknown device level behind',
     "        self._move_unknown_device_level()\n        if _finite(store.get('ceilingDb')):",
     "        if _finite(store.get('ceilingDb')):"),
]


def load(source):
    """A module made from `source`, registered as volume.flow (dataclasses look their module up while being made)."""
    spec = importlib.util.spec_from_loader('volume.flow', loader=None, origin=str(FLOW))
    module = importlib.util.module_from_spec(spec)
    module.__file__ = str(FLOW)
    sys.modules['volume.flow'] = module
    exec(compile(source, str(FLOW), 'exec'), module.__dict__)
    return module


def run_suites(source):
    """Runs the flow's tests against `source` in place of volume/flow.py; stops at the first failure."""
    saved = sys.modules['volume.flow'], volume.flow
    try:
        volume.flow = load(source)
        suite = unittest.TestSuite()
        for path in SUITES:
            spec = importlib.util.spec_from_file_location(f'tests.volume._gate_{path.stem}', path)
            tests = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(tests)
            suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(tests))
        result = unittest.TestResult()
        result.failfast = True
        suite.run(result)
        return result
    finally:
        sys.modules['volume.flow'], volume.flow = saved


class MutationGate(unittest.TestCase):
    def test_the_unmutated_flow_passes(self):
        result = run_suites(FLOW.read_text(encoding='utf-8'))
        self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
        self.assertGreater(result.testsRun, 50)

    def test_every_mutant_fails_a_test(self):
        source = FLOW.read_text(encoding='utf-8')
        self.assertGreaterEqual(len(MUTANTS), 20)
        started = time.monotonic()
        for rule, old, new in MUTANTS:
            with self.subTest(rule):
                self.assertEqual(source.count(old), 1, 'the mutant no longer applies to flow.py: update it')
                self.assertFalse(run_suites(source.replace(old, new)).wasSuccessful(),
                                 'no test fails when this rule is broken')
        self.assertLess(time.monotonic() - started, 60)


if __name__ == "__main__":
    unittest.main()
