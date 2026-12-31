"""A mutation gate for volume/flow.py: breaking any one volume rule must fail a test.

The audit of 2026-12-29 found that 11 of 18 deliberate rule breaks passed the page tests. Here each mutant is a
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

# The clamps at lead entry, when the music starts, at a failed read and at a tick, as several mutants break them.
LEAD_CLAMP = "        self._clamp('lead entry', out, last_known=True, kept=kept)\n"
STARTS_CLAMP = "            self._clamp('starts sounding', out, last_known=True, kept=self._swap_kept())\n"
FAILED_READ_CLAMP = ("                self._clamp('silence', out, last_known=not self.sounding or self.muted, "
                     "kept=self._swap_kept())\n")
FAILED_READ_COMMENT = (
    "            # R7 before Windows is forgotten: while the music is silent, the clamp the next tick would have made "
    "comes\n            # now, with the last Windows known. Otherwise a raise the flow saw in silence would sound "
    "when the music\n            # starts while Windows is unknown (the sixth review of #282).\n")
IGNORE_MAY = '(self._swap if self._swap_kept() is None else self._swap_kept())'
TICK_CLAMP = ("            self._clamp('silence', out, last_known=not self.sounding or self.muted, "
              "kept=self._swap_kept())\n        self._first_look(out)")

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
    ('R3 the settle comes one ms late', "now - gesture['last_at'] < SETTLE_MS or",
     "now - gesture['last_at'] <= SETTLE_MS or"),
    ('R3 a smaller raise is a like', 'RAISE_DB = 0.5 ', 'RAISE_DB = 0.45 '),
    ('R3 RAISE_DB applied to lowerings', "if record['net_db'] <= -LOWER_DB:", "if record['net_db'] <= -RAISE_DB:"),
    ('R3 a raise lowers the level after the drain (no max)',
     'level = heard if level is None else max(level, heard)', 'level = heard'),
    ('R3 a gesture counts without sound', 'heard_now = self.sounding and not muted', 'heard_now = not muted'),
    ('R3 sound later in the gesture does not count', '            if heard_now:\n',
     '            if heard_now and opened:\n'),
    ('R3 a hundredth is a gesture threshold of 0.05', 'abs(db - self.windows_db) > EPS_DB',
     'abs(db - self.windows_db) > 0.05'),
    ('R4 the down step is not made up by the gain',
     'self.gain_db = max(GAIN_FLOOR_DB, min(GAIN_CEIL_DB, self.gain_db + rise))',
     'self.gain_db = max(GAIN_FLOOR_DB, min(GAIN_CEIL_DB, self.gain_db))'),
    ('R4 skip the wait for the page (up step)',
     "if pending['ready_at'] is None and self.applied_db <= pending['target_gain'] + EPS_DB:",
     "if pending['ready_at'] is None:"),
    ('R4 no margin after the page answers', 'ACK_MARGIN_MS = 150', 'ACK_MARGIN_MS = 0'),
    ('R4 a longer wait for the page', 'ACK_TIMEOUT_MS = 2_000', 'ACK_TIMEOUT_MS = 2_500'),
    ('R4 no rest', 'REST_MS = 30_000', 'REST_MS = 0'),
    ('R4 the down step does not wait for the page',
     "self.pending = {'kind': 'down', 'phase': 'await_apply'", "self.pending = None and {'kind': 'down'"),
    ('R4 the up step keeps the gain Windows did not give',
     'self.gain_db = min(GAIN_CEIL_DB, self.gain_db + min(want, max(0.0, want - gave)))', 'pass'),
    ('R4 no overshoot correction on an up step',
     '# Overshoot: Windows gave more than asked, so the gain drops by the excess (R1).\n'
     '                self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - excess)', 'pass'),
    ('R4 a step that did not move does not grow the next',
     'self.stuck = min(MAX_STUCK, self.stuck + 1) if gave < EPS_DB else 0', 'self.stuck = 0'),
    ('R4 steps grow without a cap', 'MAX_STUCK = 5', 'MAX_STUCK = 6'),
    ('R4 steps ignore the endpoint increment', 'return math.floor(db / inc + 1e-9) * inc', 'return db'),
    ('R4 return on a coarse endpoint', ' or inc > MAX_INC_FOR_RETURN_DB:', ':'),
    ('R4 return when the audio is elsewhere', 'if not (self.lead and self.audible and self.routed)',
     'if not (self.lead and self.audible)'),
    ('R4 more than one step every 2 s', 'MOVE_EVERY_MS = 2_000', 'MOVE_EVERY_MS = 1_000'),
    ('R4 a wider home band', 'HOME_BAND_PCT = 1.0', 'HOME_BAND_PCT = 2.0'),
    # The cap the contract once had (want + one increment): rounding further down was not made up, and the music
    # sank with nobody touching anything (the review of #282).
    ("R4 a down step's rounding beyond one increment is not made up",
     '_rounding_db(basis, after_db, after_pct)) if readback else gave\n',
     '_rounding_db(basis, after_db, after_pct)) if readback else min(gave, want + max(self.inc_db, EPS_DB))\n'),
    ('R4 a down step read back higher is not taken off the gain',
     '_rounding_db(basis, after_db, after_pct)) if readback else gave\n',
     '_rounding_db(basis, after_db, after_pct)) if readback else max(gave, 0.0)\n'),
    ('R4 a changed step_up keeps its lowered gain',
     "            if kind == 'step_up':\n                self._restore_up_gain()\n            if kind in STEPS:\n"
     "                self.pending = None\n            self._windows_read",
     "            if kind in STEPS:\n                self.pending = None\n            self._windows_read"),
    ('R4 a listener change does not cancel an up step waiting for the page',
     "if self.pending is not None and self.pending['phase'] == 'await_page':\n"
     "                # The listener comes first",
     "if False:\n                # The listener comes first"),
    ('R5 a half instead of a third', '(1 - r) / 3', '(1 - r) / 2'),
    ('R5 the gain takes everything', 'to_gain = max(0.0, -gain if up >= -gain - 1e-9 else up)', 'to_gain = up'),
    ('R5 a tap near the level still raises', 'AT_LEVEL_DB = 0.05', 'AT_LEVEL_DB = 0.0'),
    ('R5 a tap at the level plans Windows past 100%', 'room = self._top_db() - windows', 'room = math.inf'),
    ('R5 a third under TAP_MIN_DB is taken as it is', 'return top - heard if third < TAP_MIN_DB else third',
     'return third'),
    ('R5 at the level a tap does nothing', '        over = to_gain + to_windows < TAP_MIN_DB - EPS_DB\n',
     '        over = False\n'),
    ('R5 a plan the increments cut below TAP_MIN_DB stays under the level',
     '        over = to_gain + to_windows < TAP_MIN_DB - EPS_DB\n', '        over = to_gain + to_windows <= EPS_DB\n'),
    ('R5 a tap at the level whose set went unseen raises nothing at the next reading',
     "            if landed > EPS_DB:\n                self._tap_level(tap, tap['windows'] + landed + tap['gain'], out)",
     "            pass"),
    ('R5 a tap at the level raises the level by its plan, not by what landed',
     "        if tap['over'] and landed > EPS_DB:\n            self._tap_level(tap, windows + tap['gain'], out)",
     "        pass"),
    ('R5 a lowering after a tap at the level inside a gesture keeps the tap\'s level',
     "            if later is not None and later['heard_db'] <= tapped - LOWER_DB:",
     "            if False:"),
    ('R5 a change after a tap at the level inside a gesture is judged from the gesture\'s start',
     "                if self.gesture['tap_level'] is not None:\n                    self.gesture['tap_after'] = 'heard'",
     "                if self.gesture['tap_level'] is not None:\n                    self.gesture['tap_level'] = None"),
    ('R5 increments that cut the third below TAP_MIN_DB send the tap over the level',
     "                if need <= min(limit - to_gain, room) + 1e-9:", "                if False:"),
    ('R5 the least increments may end past the level',
     "                if need <= min(limit - to_gain, room) + 1e-9:", "                if need <= room + 1e-9:"),
    ('R5 follow() drops a tap at the level whose set waits',
     "                             'follow': True, 'tap': over}", "                             'follow': True, 'tap': None}"),
    ('R5 a tap\'s level raised while following is lost at the next lead entry',
     "                self._follow_level = {'key': self._key, 'was': was, 'level': heard}", "                pass"),
    ('R5 the tap publishes its gain after the Set', 'isinstance(action, (SetWindows, SetWindowsPct, Like))]',
     'isinstance(action, Like)]'),
    ('R5 a tap while silent', "        if not self.audible:\n            # Windows unknown",
     '        if False:\n            # Windows unknown'),
    ('R5 a tap while Windows is unknown says silent',
     "'windows_unknown' if unknown and self.sounding and not self.muted else 'silent'", "'silent'"),
    ('R5 a tap while muted and Windows is unknown says windows_unknown',
     "'windows_unknown' if unknown and self.sounding and not self.muted else 'silent'",
     "'windows_unknown' if unknown else 'silent'"),
    ("R5 the tap's Windows move counts as the hand", "self.gesture['start_db'] += moved", 'pass'),
    ('R5 no overshoot correction on a tap',
     "# A tap's Windows part overshot: the gain drops by the excess, so the tap lands where it was planned.\n"
     '                self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - excess)', 'pass'),
    ('R6 holds faster than every 75 ms', 'HOLD_EVERY_MS = 75', 'HOLD_EVERY_MS = 0'),
    ('R6 the hold outlives its lease', 'HOLD_LEASE_MS = 150', 'HOLD_LEASE_MS = 1_000'),
    ('R6 a hold lowers 3 points', 'HOLD_STEP_PCT = 2.0', 'HOLD_STEP_PCT = 3.0'),
    ('R7 no clamp in silence',
     "            self._clamp('silence', out, last_known=not self.sounding or self.muted, kept=self._swap_kept())\n"
     "        self._first_look(out)",
     "            pass\n        self._first_look(out)"),
    ('R7 no clamp when the music starts', STARTS_CLAMP, '            pass\n'),
    ('R7 no clamp at lead entry', LEAD_CLAMP, ''),
    ('R7 no clamp on a device change', "        self._clamp('device', out)\n", ''),
    ('R7 the clamp ignores the floor', 'gain = max(GAIN_FLOOR_DB, min(self.gain_db, ceiling - windows))',
     'gain = min(self.gain_db, ceiling - windows)'),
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
    ("R1 an up step's overshoot beyond one increment is the listener's", 'excess = gave - want',
     'excess = min(gave, want + max(self.inc_db, EPS_DB)) - want'),
    ('R4 the up step raises Windows while the music is silent',
     'if self.audible and self.routed and self.readback is None:', 'if self.routed and self.readback is None:'),
    ('R4 the up step raises Windows while the audio plays elsewhere',
     'if self.audible and self.routed and self.readback is None:', 'if self.audible and self.readback is None:'),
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
    # The review of #282, step 1: a raise the listener made while the music sounded must survive a pause before it
    # settles, and a change made only in silence must not come back louder.
    ('R3 the silence clamp takes back a sounded raise before it settles',
     'ceiling = self._gesture_level(self.gesture, maybe=True)', 'ceiling = self.level_db'),
    ('R3 the settle takes heard at the settle, not what the listener heard',
     "            heard = record['heard_db']\n", '            heard = self.heard_db\n'),
    ('R3 a raise that goes on in silence counts in full', '            if heard_now:\n',
     "            if heard_now or self.gesture['sounded']:\n"),
    ('R3 the gesture keeps its first sounded change, not its last', '            if heard_now:\n',
     "            if heard_now and not self.gesture['sounded']:\n"),
    ('R3 follow loses an open gesture', "            self._settle(now, out, why='follow')\n", '            pass\n'),
    ('R3 a re-adopt loses an open gesture', "            self._settle(now, out, why='adopt')\n", '            pass\n'),
    # The 'unknown' outcome of a set (the adapter's honest result, #284).
    ("unknown: a step is undone as if nothing moved", "        if outcome == 'failed':\n",
     "        if outcome in ('failed', 'unknown'):\n"),
    ("unknown: the read-back is booked as the listener's", 'if action is not None and _finite(db):', 'if False:'),
    ("unknown: a hold step's read-back keeps the mute state from before it",
     "            self.muted = bool(muted)\n            out.append(Log('readback', {'kind': action.kind, 'windows_db'",
     "            out.append(Log('readback', {'kind': action.kind, 'windows_db'"),
    ("unknown: a hold step's read-back is booked as a hand, not the held key",
     'if action is not None and _finite(db):', "if action is not None and _finite(db) and action.kind != 'hold':"),
    ('unknown: another step while a set waits for its read-back',
     '        if self.readback is not None:\n            return                       # a set still waits',
     '        if False:\n            return                       # a set still waits'),
    # The third review of #282 replaced the read-back split with the re-baseline rule: a read-back gives no gain back.
    ('unknown: the read-back of an up step gives back what Windows did not give', '            elif not readback:\n',
     '            else:\n'),
    ('unknown: a hold step while a set waits for its read-back',
     'or self.windows_pct <= 0 or self.readback is not None:', 'or self.windows_pct <= 0:'),
    # Spec additions of step 1 that had no test (the review of #282).
    ("lead entry clamps only when the page has not reported sounding", LEAD_CLAMP,
     "        if not self.audible:\n    " + LEAD_CLAMP),
    ("follow keeps the old page's sounding report",
     "        self._page_sounding = self._reported = False\n        out.append(Log('follow'",
     "        self._reported = False\n        out.append(Log('follow'"),
    ("R4 a drain ends a down step's wait in a rest",
     "self.pending['target_gain'] = min(self.pending['target_gain'], self.gain_db)", 'pass'),
    ('R4 a step that moved part of the way still grows the next', 'if gave < EPS_DB else 0', 'if gave < 0.2 else 0'),
    # The second review of #282: the 'unknown' paths it found untested (its extra mutants that survived).
    ('unknown: a tap has a Windows part while a set waits for its read-back',
     'if not self.routed or self.windows_pct >= 100 or self.readback is not None:\n            return to_gain',
     'if not self.routed or self.windows_pct >= 100:\n            return to_gain'),
    ('unknown: follow does not end the wait for a read-back',
     '        self.lead = False\n        self.gain_db = self.applied_db = None\n'
     '        self.gesture = self.pending = self.hold = self.readback = None',
     '        self.lead = False\n        self.gain_db = self.applied_db = None\n'
     '        self.gesture = self.pending = self.hold = None'),
    ("unknown: an up step's read-back beyond its target is not taken off the gain",
     '            if excess > EPS_DB:\n                # Overshoot: Windows gave more than asked',
     '            if excess > EPS_DB and not readback:\n                # Overshoot: Windows gave more than asked'),
    ('R4 a step that moved the wrong way counts as moved', 'if gave < EPS_DB else 0', 'if abs(gave) < EPS_DB else 0'),
    ("unknown: a tap's read-back beyond its target is not taken off the gain",
     "            if excess > EPS_DB:\n                # A tap's Windows part overshot",
     "            if excess > EPS_DB and not readback:\n                # A tap's Windows part overshot"),
    # The second review of #282: the fixes of its findings.
    ('R5 a tap during an open gesture plans against the old level', 'level = self._gesture_level(self.gesture)\n'
     '        if level is None:\n            return [], \'no_level\'', 'level = self.level_db\n'
     '        if level is None:\n            return [], \'no_level\''),
    ('R5 a tap plans from Windows read before a raise that waits for its read-back',
     'return max(self.windows_db, action.target_db)', 'return self.windows_db'),
    ("unknown: a down step's read-back is the flow's in full, a lowering the listener made included",
     'rise = min(gave, want + self._rounding_db(basis, after_db, after_pct)) if readback else gave',
     'rise = gave'),
    ("unknown: a raise read back short of its target is booked as the listener's lowering",
     '            self._moved(action, float(db), pct, now, out, readback=True)\n',
     "            self._moved(action, float(db) if action.kind == 'hold' else action.target_db, pct, now, out,"
     " readback=True)\n            self._windows_read(db, pct, muted, now, 'hand', out)\n"),
    ("unknown: a down step's partial move is made up in full (louder)",
     'rise = min(gave, want + self._rounding_db(basis, after_db, after_pct)) if readback else gave',
     'rise = max(want, min(gave, want + self._rounding_db(basis, after_db, after_pct))) if readback else gave'),
    ("unknown: a down step's read-back above where it started is not taken off the gain",
     'rise = min(gave, want + self._rounding_db(basis, after_db, after_pct)) if readback else gave',
     'rise = min(max(gave, 0.0), want + self._rounding_db(basis, after_db, after_pct)) if readback else gave'),
    ("unknown: a down step's read-back makes up no rounding", 'want + self._rounding_db(basis, after_db, after_pct)',
     'want + 0.0'),
    ('unknown: the rounding is not measured in percent points',
     'return MAX_INC_FOR_RETURN_DB if point is None else point', 'return MAX_INC_FOR_RETURN_DB'),
    ('unknown: with no percent the rounding is nothing',
     'return MAX_INC_FOR_RETURN_DB if point is None else point', 'return 0.0 if point is None else point'),
    ("R4 the return never learns the endpoint's step",
     '                    self.eff_inc_db, self.eff_at_db = point, float(after_db)\n', '                    pass\n'),
    ("R4 the return's steps ignore the step the endpoint was seen to take",
     'inc = max(self.inc_db, self._eff_here())\n        if not (self.lead',
     'inc = self.inc_db\n        if not (self.lead'),
    ('R4 return on an endpoint seen to step more than 1 dB', 'or inc > MAX_INC_FOR_RETURN_DB:',
     'or self.inc_db > MAX_INC_FOR_RETURN_DB:'),
    ("R4 the endpoint's step is learned from a read-back",
     'if not readback and (gave > want + EPS_DB or self._eff_here() > 0):',
     'if gave > want + EPS_DB or self._eff_here() > 0:'),
    ("R4 a new endpoint keeps the old one's step",
     '        self.eff_inc_db, self.eff_at_db = 0.0, None     # a new endpoint', '        pass     # a new endpoint'),
    ('R3 lead entry drops a level follow just settled for an older store',
     "                self.levels[key] = kept['level']\n", '                pass\n'),
    ("R3 lead entry keeps follow's level over a newer store", "if self.levels.get(key) == kept['was']:", 'if True:'),
    # The third review of #282.
    ("R4 the endpoint's step is kept as the largest seen (it ratchets up and stops the return)",
     'self.eff_inc_db, self.eff_at_db = point, float(after_db)',
     'self.eff_inc_db, self.eff_at_db = max(point, self.eff_inc_db), float(after_db)'),
    ("R4 the endpoint's step is a step's whole move, not one point", 'point = self._point_db(basis, after_db, after_pct)',
     'point = gave'),
    ("R4 the endpoint's step is measured only when a step moved more than it asked",
     'if not readback and (gave > want + EPS_DB or self._eff_here() > 0):',
     'if not readback and gave > want + EPS_DB:'),
    ("R4 the endpoint's step counts wherever Windows is",
     'or abs(self.windows_db - self.eff_at_db) > EPS_DB:', ':'),
    ('R4 an up step asks whole learned steps',
     'want = self._snap(min(max(size, self.inc_db), self.gain_db - GAIN_FLOOR_DB))',
     'want = self._snap(min(max(size, inc), self.gain_db - GAIN_FLOOR_DB), inc)'),
    ("R4 a tap teaches the endpoint's step", '        if kind in STEPS:\n            self.stuck = min',
     '        if True:\n            self.stuck = min'),
    ('R3 a second follow() forgets the level the first one settled',
     '        before, out = self.state(), []\n        if self.lead:\n            # R3: the lead ends',
     '        before, out = self.state(), []\n        self._follow_level = None\n        if self.lead:\n'
     '            # R3: the lead ends'),
    ("R3 a device change while following drops the level follow() settled",
     "if self.levels.get(key) == kept['was']:", "if kept['key'] == self._key and self.levels.get(key) == kept['was']:"),
    ('unknown: follow keeps Windows known while a set waits for its read-back',
     '            self.windows_db = self.windows_pct = None\n        self.lead = False',
     '            pass\n        self.lead = False'),
    ("R5 a tap plans from Windows read before a tap's Windows part that waits for its read-back",
     "action.kind in ('step_up', 'tap')", "action.kind in ('step_up',)"),
    ("R3 'changed' judges the change with the mute state from before it",
     'self.muted if muted is None else muted', 'self.muted'),
    # The third review's extra mutants that still apply to the code of this round.
    ("unknown: a down step's read-back ignores the increment the endpoint reports",
     '        if self.inc_db > 0:\n            return self.inc_db\n', '        if False:\n            return self.inc_db\n'),
    ('R4 a down step ignores the step the endpoint was seen to take',
     'want = self._snap(min(max(size, inc), -self.gain_db), inc)', 'want = self._snap(min(max(size, inc), -self.gain_db))'),
    ('R4 a down step asks less than one learned step',
     'want = self._snap(min(max(size, inc), -self.gain_db), inc)', 'want = self._snap(min(size, -self.gain_db), inc)'),
    ("R4 a step that moved within EPS_DB of its ask teaches the endpoint's step",
     'if not readback and (gave > want + EPS_DB or self._eff_here() > 0):',
     'if not readback and (gave > want or self._eff_here() > 0):'),
    ('R4 an up step asks less than one reported increment',
     'want = self._snap(min(max(size, self.inc_db), self.gain_db - GAIN_FLOOR_DB))',
     'want = self._snap(min(size, self.gain_db - GAIN_FLOOR_DB))'),
    ("R4 a down step's rounding beyond the gain's room is not logged",
     '            if gave > self.gain_db - gain_was + EPS_DB:\n', '            if False:\n'),
    ('follow makes Windows unknown even when no set waits',
     "        if self.readback is not None:\n            # R5: nobody saw where a tap's Windows part landed",
     "        if True:\n            # R5: nobody saw where a tap's Windows part landed"),
    ("R4 the endpoint's step is measured from the wrong reading",
     'return abs(db - basis_db) / abs(pct - self.windows_pct)',
     'return abs(db - self.windows_db) / abs(pct - self.windows_pct) + 0.01'),
    # The fourth review of #282.
    ("R4 an up step that landed below its basis gives back more than it took (above 0 dB, the lowering undone)",
     'self.gain_db = min(GAIN_CEIL_DB, self.gain_db + min(want, max(0.0, want - gave)))',
     'self.gain_db += max(0.0, want - gave)'),
    ("R4 an up step that landed below its basis gives back more than it took, capped at 0 dB",
     'self.gain_db + min(want, max(0.0, want - gave)))', 'self.gain_db + max(0.0, want - gave))'),
    ("R4 an up step's gain goes a hair below the floor",
     'self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - want)      # no float noise',
     'self.gain_db = self.gain_db - want      # no float noise'),
    ('R7 no clamp when Windows becomes known again while leading',
     "                self._clamp('windows known', out, kept=kept)\n                return\n", '                return\n'),
    ("R3 lead entry takes follow's level before the store's ceilingDb and '' level fill the device",
     "        kept, self._follow_level = self._follow_level, None\n        self._move_unknown_device_level()\n",
     "        kept, self._follow_level = self._follow_level, None\n"
     "        if kept is not None and self.levels.get(kept['key']) == kept['was']:\n"
     "            self.levels[kept['key']] = kept['level']\n        self._move_unknown_device_level()\n"),
    ("R9 a level follow() settled before the device was known is not the device's", "key = kept['key'] or self._key",
     "key = kept['key']"),
    ("R5 a tap's read-back does not shift an open gesture's start",
     "            if self.gesture is not None:\n                # The tap's own Windows move",
     "            if self.gesture is not None and not readback:\n                # The tap's own Windows move"),
    ("R5 a tap's read-back shifts an open gesture's start only by what the tap asked",
     "                self.gesture['start_db'] += moved\n",
     "                self.gesture['start_db'] += (action.target_db - basis) if readback else moved\n"),
    # The fifth review of #282: a failed read inside a hand gesture must not take back what the listener set.
    ('R3 a failed read drops an open gesture (the old behaviour)',
     '            self.pending = self.readback = None\n            return\n        db = float(db)',
     '            self.gesture = self.pending = self.readback = None\n            return\n        db = float(db)'),
    ("R3 after a plain failed read the change is shifted out of the gesture, and the clamp takes it back",
     "if self.gesture is not None and gap is not None and not gap['own']:", 'if False:'),
    ("R3 the flow's own set that went through unseen counts as the listener's change",
     "if self.gesture is not None and gap is not None and not gap['own']:",
     'if self.gesture is not None and gap is not None:'),
    ("R3 the flow's own unseen set stays in the open gesture's net (its start is not moved)",
     "                    self.gesture['start_db'] += db - gap['db']\n", '                    pass\n'),
    ("R6 a hold step's unseen move is taken for the flow's own, not the held key's",
     'own=isinstance(action, SetWindows),', 'own=action is not None,'),
    ('R7 no clamp at the first known reading after the gesture took its change',
     "        if late:\n            # R7 at the first known reading, after the gesture took this change.\n"
     "            self._clamp('windows known', out, kept=kept)\n",
     "        if late:\n            # R7 at the first known reading, after the gesture took this change.\n"
     "            pass\n"),
    ('R7 the first known reading keeps the mute state the failed read had',
     "                self.muted = bool(muted)\n                # R7: after follow() ended a set's wait",
     "                # R7: after follow() ended a set's wait"),
    ('R7 the first known reading leaves the percent unknown',
     "                self.windows_pct = float(pct) if _finite(pct) else None\n"
     "                self.muted = bool(muted)\n                # R7: after follow() ended a set's wait",
     "                self.windows_pct = None\n                self.muted = bool(muted)\n"
     "                # R7: after follow() ended a set's wait"),
    # The sixth review of #282: R7 while a failed read left Windows unknown, and the gesture across the gap.
    ('R7 no silence clamp at a failed read (the music starts over the level while Windows is unknown)',
     FAILED_READ_CLAMP + "            if self.windows_db is not None:",
     "                pass\n            if self.windows_db is not None:"),
    # The seventh review of #282: the failed read's own mute state (it can only add a mute) counts before its clamp.
    ("R7 a failed read's clamp looks at the mute state from before it",
     "            self.muted = self.muted or bool(muted)\n" + FAILED_READ_COMMENT
     + "            if self.lead and not self.audible:\n" + FAILED_READ_CLAMP,
     FAILED_READ_COMMENT + "            if self.lead and not self.audible:\n" + FAILED_READ_CLAMP
     + "            self.muted = self.muted or bool(muted)\n"),
    ('R7 no clamp with the last Windows known when the music starts',
     "self._clamp('starts sounding', out, last_known=True, kept=", "self._clamp('starts sounding', out, kept="),
    ('R7 no clamp with the last Windows known at lead entry',
     "self._clamp('lead entry', out, last_known=True, kept=", "self._clamp('lead entry', out, kept="),
    ('R7 no silence clamp with the last Windows known at a tick', TICK_CLAMP,
     "            self._clamp('silence', out, kept=self._swap_kept())\n        self._first_look(out)"),
    ('R7 a tick clamps with the last Windows known while the music may sound (heard)', TICK_CLAMP,
     "            self._clamp('silence', out, last_known=True, kept=self._swap_kept())\n        self._first_look(out)"),
    ("R7 a device change keeps the old baseline's last Windows known",
     "        self._gap = None                                # the last Windows known was the old baseline's\n", ''),
    ("R3 a second failed read takes the flow's own unseen set for a plain failure",
     "                self._gap = {'db': self.windows_db, 'own': own, 'target': target}\n",
     "                self._gap = {'db': self.windows_db, 'own': own, 'target': target}\n"
     "            elif self._gap is not None:\n                self._gap.update(own=own, target=target)\n"),
    ('R7 the first known reading takes off older excess too (audibly)',
     '        if kept is not None:\n            ceiling = max(ceiling, kept)\n', ''),
    ("R3 the own-set shift moves the gesture's start only upward",
     "self.gesture['start_db'] += db - gap['db']", "self.gesture['start_db'] += max(0.0, db - gap['db'])"),
    ('R3 a gesture settles while Windows is unknown (the first known reading takes the raise back)',
     ' or self.windows_db is None)):', ')):'),
    ('R3 a device change drops an open gesture', "            self._settle(now, out, why='device')\n",
     '            pass\n'),
    # The seventh review of #282.
    ('R7 a failed read unmutes (#284 sends every failed read as unmuted)',
     "            self.muted = self.muted or bool(muted)\n", "            self.muted = bool(muted)\n"),
    ('R7 lead entry clamps with the last Windows known only before the page reports sounding (page first)',
     "self._clamp('lead entry', out, last_known=True, kept=",
     "self._clamp('lead entry', out, last_known=not self.sounding, kept="),
    ('R3 a re-adopt does not settle the open gesture while Windows is unknown',
     "            self._settle(now, out, why='adopt')\n",
     "            if self.windows_db is not None:\n                self._settle(now, out, why='adopt')\n"),
    ("R7 the first known reading keeps heard as planned only after a plain failed read, not the flow's own unseen set",
     "        if gap is not None and self.gain_db is not None:\n            kept =",
     "        if gap is not None and self.gain_db is not None and not gap['own']:\n            kept ="),
    ("R7 the first known reading plans the flow's own unseen set from the last Windows known, not from its target",
     "            kept = (gap['db'] if gap['target'] is None else gap['target']) + self.gain_db",
     "            kept = gap['db'] + self.gain_db"),
    ('R7 a second failed read clamps while the music may sound (heard)', FAILED_READ_CLAMP,
     FAILED_READ_CLAMP.replace('last_known=not self.sounding or self.muted', 'last_known=True')),
    ('R7 lead entry after follow() takes older excess off while the music may sound',
     '        kept = self._swap_kept()\n', '        kept = None\n'),
    ('R7 the first report after a page swap takes older excess off while the music plays', STARTS_CLAMP,
     STARTS_CLAMP.replace(', kept=self._swap_kept()', '')),
    ("R7 a tick before a page swap's first report takes older excess off", TICK_CLAMP,
     TICK_CLAMP.replace(', kept=self._swap_kept()', '')),
    ("R7 a failed read before a page swap's first report takes older excess off", FAILED_READ_CLAMP,
     FAILED_READ_CLAMP.replace(', kept=self._swap_kept()', '')),
    ('R7 a page swap keeps heard from before follow() although the music was known silent then',
     "            self._swap = self._heard_last_known() if self._may_sound() else None\n",
     "            self._swap = self._heard_last_known()\n"),
    ('R7 a page swap outlives the first report after the lead entry (a change made during it is never judged)',
     "        if self.lead or not sounding:\n", "        if not sounding:\n"),
    ('R7 a report that the music is silent does not end a page swap',
     "        if self.lead or not sounding:\n", "        if self.lead:\n"),
    ('R7 a page swap outlives a page that stopped reporting',
     "        if self._swap is not None and now - self._page_at >= SOUNDING_STALE_MS:\n", "        if False:\n"),
    ('R7 a page swap keeps heard while Windows is muted',
     "        if not (self.sounding or self._swap is not None) or self.muted:\n",
     "        if not (self.sounding or self._swap is not None):\n"),
    ('R7 a device change keeps heard from before a page swap',
     "        self._swap = None                               # so was heard before a page swap\n", ''),
    ('R7 a page swap while Windows is unknown keeps nothing (no last Windows known)',
     "        windows = self._planned_windows()\n        return None if windows is None",
     "        windows = self._planned_windows() if self.windows_db is not None else None\n"
     "        return None if windows is None"),
    # The eighth review of #282. A re-adopt while the music may sound keeps heard just before it.
    ('R7 a re-adopt while the music may sound takes older excess off (heard before it is not kept)',
     "            heard_before = self.heard_db if self.windows_db is not None else self._heard_last_known()\n",
     "            heard_before = None\n"),
    ('R7 a re-adopt keeps heard before it although the music is known silent',
     "        if self.lead and self._may_sound():\n            heard_before",
     "        if self.lead:\n            heard_before"),
    ('R7 a re-adopt while Windows is unknown keeps nothing (no last Windows known)',
     "if self.windows_db is not None else self._heard_last_known()\n", "if self.windows_db is not None else None\n"),
    # The eleventh review of #282 (probe11b): heard before a re-adopt measured as the clamp measures Windows.
    ("R7 a re-adopt while a down step's set waits for its read-back takes older excess off (heard before it by the "
     "set's target, the clamp by Windows as read)",
     "heard_before = self.heard_db if self.windows_db is not None else self._heard_last_known()\n",
     "heard_before = self._heard_last_known()\n"),
    ('R7 a re-adopt during a page swap does not keep what it kept until the swap ends',
     "                self._swap = max(self._swap, heard_before)\n", "                pass\n"),
    # A change made during a page swap waits for the new page's first report.
    ('R3 a change during a page swap is taken as made in silence at once (lost, and clamped while it may sound)',
     "                self.gesture['maybe'] = record\n", "                pass\n"),
    ('R3 a first report that says the music is silent still makes a change during the swap sounded',
     "            if sounded:\n                gesture['heard']",
     "            if True:\n                gesture['heard']"),
    ('R3 a gesture settles while its change during a page swap waits for the first report',
     "        if why == 'quiet' and gesture['maybe'] is not None:\n", "        if False:\n"),
    ('R3 a silence clamp takes off a change during a page swap while muted, before the first report says',
     "ceiling = self._gesture_level(self.gesture, maybe=True)", "ceiling = self._gesture_level(self.gesture)"),
    ('R7 a small change during a page swap is taken off while the music may sound',
     "        return self._swap if maybe is None else max(self._swap, maybe['heard_db'])\n",
     "        return self._swap\n"),
    ('R3 a page swap that ends with no report keeps its waiting change for a later report',
     "            # change made during the swap was made in silence (R3).\n            self._end_swap(False)\n",
     "            # change made during the swap was made in silence (R3).\n            self._swap = None\n"),
    ('R3 the first known reading after a failed read takes off a change during a page swap before the first report',
     "        ceiling = self._gesture_level(self.gesture, maybe=True)\n",
     "        ceiling = self._gesture_level(self.gesture, maybe=why != 'windows known')\n"),
    ('R3 a change made while muted during a page swap waits for the first report too',
     "            elif not muted and self._swap is not None:\n", "            elif self._swap is not None:\n"),
    ('R3 a change of lead settles a change made during a page swap as sounded',
     "        record = gesture['heard']\n        level, verdict",
     "        record = self._record(gesture, maybe=True)\n        level, verdict"),
    # The swap's heard ends SOUNDING_STALE_MS after follow() without a lead entry, whatever reports come.
    ('R7 a page swap outlives a long follow while reports come',
     "        if self._swap is not None and not self.lead and now - self._swap_at >= SOUNDING_STALE_MS:\n",
     "        if False:\n"),
    ('R7 a page swap ends 30 s after follow()', "now - self._swap_at >= SOUNDING_STALE_MS",
     "now - self._swap_at >= 2 * SOUNDING_STALE_MS"),
    ('R7 follow() does not note when the swap began',
     "            self._swap = self._heard_last_known() if self._may_sound() else None\n"
     "            self._swap_at = now\n",
     "            self._swap = self._heard_last_known() if self._may_sound() else None\n"),
    # The music may sound only while not muted and Windows is not known under SILENT_PCT, at every clamp (the eighth
    # reviewer's Me, Mf, Mm, Mo, Ml, Ma). IGNORE_MAY keeps the swap's heard whatever the music does, and only that.
    ("R7 a tick keeps a page swap's heard while the music is known silent", TICK_CLAMP,
     TICK_CLAMP.replace('kept=self._swap_kept()', 'kept=' + IGNORE_MAY)),
    ("R7 lead entry keeps a page swap's heard while the music is known silent",
     '        kept = self._swap_kept()\n', '        kept = ' + IGNORE_MAY + '\n'),
    ("R7 a failed read keeps a page swap's heard while the music is known silent", FAILED_READ_CLAMP,
     FAILED_READ_CLAMP.replace('kept=self._swap_kept()', 'kept=' + IGNORE_MAY)),
    ("R7 the first report keeps a page swap's heard while Windows is muted", STARTS_CLAMP,
     STARTS_CLAMP.replace('kept=self._swap_kept()', 'kept=' + IGNORE_MAY)),
    ('R7 follow() keeps heard whenever the page sounds, muted or under 2% too',
     "            self._swap = self._heard_last_known() if self._may_sound() else None\n",
     "            self._swap = self._heard_last_known() if self.sounding else None\n"),
    ('R7 Windows under 2% (or with no percent) counts as music that may sound',
     "        return self.windows_db is None or (self.windows_pct is not None and self.windows_pct >= SILENT_PCT)\n",
     "        return True\n"),
    # The ninth and tenth reviews of #282. follow() ends a set's wait as a failed re-read does, so the first known
    # reading after it keeps heard as the flow planned it while the music may sound, and only then.
    ("R7 a read-back after a page swap's lead entry takes older excess off while the music may sound (follow() "
     "leaves no last Windows known)",
     "            if self.windows_db is not None:\n                own = isinstance(self.readback, SetWindows)\n",
     "            if False:\n                own = isinstance(self.readback, SetWindows)\n"),
    ("R7 a read-back after a page swap's lead entry keeps heard as planned while Windows is muted",
     "                if gap is not None and gap.get('follow') and not self._may_sound():\n"
     "                    kept = None\n", ''),
    # The new page's hello right at its lead entry leaves no change waiting for a report.
    ('R3 a change during a page swap waits for the first report although a report already says the music sounds',
     '            if heard_now:\n', '            if heard_now and self._swap is None:\n'),
    ("R3 lead entry forgets the new page's hello reported just before it while following",
     "        self.lead = True\n", "        self._page_sounding = self._page_sounding and self.lead\n        self.lead = True\n"),
    # The tenth review of #282. Windows as the flow planned it: the target of its own set that went through unseen.
    ("R7 the clamps and a swap's heard while Windows is unknown take the last Windows known, not the target of the "
     "flow's own set that went through unseen",
     "        return gap['db'] if gap['target'] is None else gap['target']\n", "        return gap['db']\n"),
    ("R7 a clamp while Windows is unknown takes the last Windows known, not the target of the flow's own unseen set",
     "        if windows is None and last_known:\n            windows = self._planned_windows()\n",
     "        if windows is None and last_known:\n            windows = (self._gap or {}).get('db')\n"),
    ("R7 a page swap's heard while Windows is unknown takes the last Windows known, not the target of the flow's own "
     "unseen set",
     "        windows = self._planned_windows()\n        return None if windows is None",
     "        windows = self.windows_db if self.windows_db is not None else (self._gap or {}).get('db')\n"
     "        windows = self.readback.target_db if isinstance(self.readback, SetWindows) else windows\n"
     "        return None if windows is None"),
    ("R7 a page swap's heard while a set waits for its read-back takes the set's start, not its target",
     "        if isinstance(self.readback, SetWindows):\n            return self.readback.target_db\n", ''),
    ("R7 lead entry after follow() ended a set's wait clamps nothing (no Windows to clamp with)",
     "        if windows is None and last_known:\n            windows = self._planned_windows()\n",
     "        if windows is None and last_known and not (self._gap or {}).get('follow'):\n"
     "            windows = self._planned_windows()\n"),
    ("R7 the read-back after follow() keeps heard as planned only while the swap's heard holds (a report right after "
     "the lead entry ends it)",
     "if gap is not None and gap.get('follow') and not self._may_sound():",
     "if gap is not None and gap.get('follow') and self._swap_kept() is None:"),
    ("R4 follow() takes off an up step's lowering that the old page has not played yet",
     "                self._restore_up_gain()\n            # R7: the page may swap itself in place",
     "                pass\n            # R7: the page may swap itself in place"),
    # A restart under a sounding page keeps heard as the page last played it (the second review of #285).
    ("R7 a restart's lead entry takes older excess off while the music sounds",
     "        if (restarted and not reentry and", "        if (False and not reentry and"),
    ("R7 a lead entry keeps heard as the store last played it although the owner says no restart",
     "        if (restarted and not reentry and", "        if (not reentry and"),
    ("R7 a restart keeps the stored heard although Windows moved since",
     "                and abs(self.windows_db - float(played)) <= EPS_DB and",
     "                and"),
    ("R7 a restart keeps the stored heard of another device",
     "isinstance(store.get('deviceId'), str) and store['deviceId'] == self.device_id",
     "isinstance(store.get('deviceId'), str)"),
    ("R7 a restart keeps the stored heard although the hello said the music does not sound",
     "(self._page_sounding or not self._reported)", "True"),
    # key_up never says it raised more than it did (the second review of #285).
    ("R5 a tap's like records what it planned, not what it raised",
     "tap = {'action': None, 'to_gain': to_gain, 'to_windows': to_windows,",
     "tap = {'action': None, 'to_gain': up - to_windows, 'to_windows': to_windows,"),
    ("R5 a tap with nothing to raise says raised and records a like",
     "        if to_gain + to_windows <= EPS_DB:\n            # Nothing to raise",
     "        if False:\n            # Nothing to raise"),
    ("R5 a tap with a gain part of a hundredth or less and no Windows part says raised",
     "        if to_gain + to_windows <= EPS_DB:\n            # Nothing to raise",
     "        if to_gain + to_windows <= 0:\n            # Nothing to raise"),
    # The eleventh review of #282 (probe11 T1): a tap's like and its answer are what its Windows part really raised.
    ("R5 a tap with a Windows part likes its plan at once, whatever its set does",
     "            self._tap = tap\n        else:\n            self._tap_like(tap, 0.0, out)\n",
     "            self._tap_like(tap, to_windows, out)\n        else:\n            self._tap_like(tap, 0.0, out)\n"),
    ("R5 a tap's like counts its planned Windows part whatever the set did",
     "        part = 0.0 if landed is None else max(0.0, min(tap['to_windows'], landed))\n",
     "        part = tap['to_windows']\n"),
    ("R5 a tap's like counts a Windows part nobody saw land",
     "        part = 0.0 if landed is None else", "        part = tap['to_windows'] if landed is None else"),
    ("R5 a tap's like counts what landed beyond the part it asked (an overshoot that comes off the gain)",
     "max(0.0, min(tap['to_windows'], landed))", "max(0.0, landed)"),
    ("R5 a tap's like counts a landing below the basis against its gain part",
     "max(0.0, min(tap['to_windows'], landed))", "min(tap['to_windows'], landed)"),
    ("R5 a failed tap set leaves its like waiting",
     "            self._tap_result(action, 0.0, out)\n            return self._finish(before, out)\n"
     "        if outcome == 'unknown':",
     "            return self._finish(before, out)\n        if outcome == 'unknown':"),
    ("R5 a pre-empted ('changed') tap set leaves its like waiting",
     "            self._tap_result(action, 0.0, out)          # a tap's Windows part did not happen\n", ""),
    ("R5 a tap set that moved leaves its like waiting",
     "        self._tap_result(action, after_db - action.basis_db if _finite(after_db) else None, out)\n", ""),
    ("R5 a tap's read-back leaves its like waiting",
     "            self._tap_result(action, float(db) - action.basis_db, out)\n", ""),
    ("R5 a tap's failed re-read leaves its like waiting", "            self._tap_result(action, None, out)\n", ""),
    ("R5 follow() during a tap's wait leaves its like waiting",
     "            self._tap_result(self.readback, None, out)\n            # The set went through",
     "            # The set went through"),
    ("R5 a device change during a tap's wait leaves its like waiting",
     "        self._tap_result(self.readback, None, out)      # R5:", "        pass      # R5:"),
    ("R5 a tap that raised nothing in total still records a like",
     "        if raised <= EPS_DB:\n            return False", "        if raised < 0:\n            return False"),
    ("R5 a tap's like takes no raise time", "        self.raise_times.append(tap['at'])\n", ""),
    ("R5 a tap whose set raised nothing still answers raised",
     "            self.tap_said = 'raised' if liked else 'no_room'", "            self.tap_said = 'raised'"),
    ("R5 an earlier tap's set result changes a later tap's answer", "        if tap['last']:", "        if True:"),
    ("R5 key_up leaves tap_said as it was", "        self.tap_said = said\n        return actions, said",
     "        return actions, said"),
    # The eleventh review of #282 (probe11 T2): a tap plans from the gain a page that has not played an up step's lower
    # gain may still play.
    ("R5 a tap while an up step waits for the page plans from the lowered gain the page has not played",
     "        restore = (pending is not None and", "        restore = False and (pending is not None and"),
    ("R5 a tap gives an up step's gain back although the page plays the lower gain",
     "pending['phase'] == 'await_page'\n                   and pending['ready_at'] is None)",
     "pending['phase'] == 'await_page')"),
    ("R5 a tap with nothing to raise gives a waiting up step's gain back",
     "with no like.\n            return [], 'no_room'", "with no like.\n            self._restore_up_gain()\n"
     "            return [], 'no_room'"),
    ("R5 a tap with nothing to raise clears a pending step",
     "with no like.\n            return [], 'no_room'", "with no like.\n            self.pending = None\n"
     "            return [], 'no_room'"),
    ("R5 a Windows part of a hundredth or less is still sent",
     "(to_windows if to_windows > EPS_DB else 0.0)", "(to_windows if to_windows > 0 else 0.0)"),
    # The eleventh review of #282 (probe11 R1): a Windows raise made in silence is clamped at its reading.
    ("R7 a Windows raise made in silence waits for the next tick's clamp (a restart right after it keeps it)",
     "        elif rose and self.lead and not self.audible:\n", "        elif False:\n"),
    # The eleventh review of #282: the four points its own mutants found untested.
    ("R7 a re-adopt counts restarted (heard as the page last played it kept at a re-adopt)",
     "        if (restarted and not reentry and", "        if (restarted and"),
    ("R7 a read-back after follow() keeps heard as planned while the hello says the music is paused (only a mute "
     "counts as silent)",
     "if gap is not None and gap.get('follow') and not self._may_sound():",
     "if gap is not None and gap.get('follow') and self.muted:"),
]


def load(source):
    """A module made from `source`, registered as volume.flow (dataclasses look their module up while being made)."""
    spec = importlib.util.spec_from_loader('volume.flow', loader=None, origin=str(FLOW))
    module = importlib.util.module_from_spec(spec)
    module.__file__ = str(FLOW)
    sys.modules['volume.flow'] = module
    exec(compile(source, str(FLOW), 'exec'), module.__dict__)
    return module


class StopAtFailure(unittest.TestResult):
    """Stops at the first failed assertion. A test that only crashes does not stop the run: a mutant killed by a crash
    alone would survive the next refactor that removes the crash, so the gate wants an assertion to fail. It notes in
    `times` the longest each test has taken, by test_key."""

    def __init__(self, times=None):
        super().__init__()
        self.times = {} if times is None else times
        self._started = None

    def startTest(self, test):
        super().startTest(test)
        self._started = time.monotonic()

    def stopTest(self, test):
        key = test_key(test)
        self.times[key] = max(self.times.get(key, 0.0), time.monotonic() - self._started)
        super().stopTest(test)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.stop()

    def addSubTest(self, test, subtest, err):
        # A failed assertion inside subTest() is reported here, not to addFailure.
        super().addSubTest(test, subtest, err)
        if err is not None and issubclass(err[0], test.failureException):
            self.stop()


_CODE = {}


def suite_code(path):
    """The compiled test file, compiled once per run of the gate: only the flow changes between mutants."""
    if path not in _CODE:
        _CODE[path] = compile(path.read_text(encoding='utf-8'), str(path), 'exec')
    return _CODE[path]


def flat(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from flat(test)
        else:
            yield test


def test_key(test):
    """A test method's id without its module's gate name or a subtest's parameters, the same for every mutant."""
    test = getattr(test, 'test_case', test)
    return test.id().split('._gate_', 1)[-1]


def run_suites(source, first=(), times=None):
    """Runs the flow's tests against `source` in place of volume/flow.py; stops at the first failed assertion. The
    tests named in `first` (by test_key) run first, in that order, then every other test, the quickest first by
    `times` (the longest each has taken, which the run updates; a test not run yet counts as quick). The set is always
    all of them, only the order changes, so a mutant that no test fails still runs every test."""
    times = {} if times is None else times
    saved = sys.modules['volume.flow'], volume.flow
    try:
        volume.flow = load(source)
        tests = []
        for path in SUITES:
            name = f'tests.volume._gate_{path.stem}'
            spec = importlib.util.spec_from_loader(name, loader=None, origin=str(path))
            module = importlib.util.module_from_spec(spec)
            module.__file__ = str(path)
            sys.modules[name] = module
            try:
                exec(suite_code(path), module.__dict__)
            finally:
                del sys.modules[name]
            tests.extend(flat(unittest.defaultTestLoader.loadTestsFromModule(module)))
        rank = {key: i for i, key in enumerate(first)}
        tests.sort(key=lambda test: (rank.get(test_key(test), len(rank)), times.get(test_key(test), 0.0)))
        result = StopAtFailure(times)
        unittest.TestSuite(tests).run(result)
        return result
    finally:
        sys.modules['volume.flow'], volume.flow = saved


class MutationGate(unittest.TestCase):
    def test_the_unmutated_flow_passes(self):
        result = run_suites(FLOW.read_text(encoding='utf-8'))
        self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
        self.assertGreater(result.testsRun, 50)

    def test_every_mutant_fails_a_test(self):
        # Each mutant runs the whole set of tests until the first failed assertion. To keep that short, the tests that
        # failed earlier mutants run first, the quickest of them first, and then the rest, also the quickest first (the
        # eleventh review of #282: the gate took 55 s of its 60 s limit on a quiet machine and failed once on a loaded
        # one; most of that was one slow test that ran before the killer of nearly every mutant).
        source = FLOW.read_text(encoding='utf-8')
        self.assertGreaterEqual(len(MUTANTS), 20)
        started = time.monotonic()
        killers, times = set(), {}
        for rule, old, new in MUTANTS:
            with self.subTest(rule):
                self.assertEqual(source.count(old), 1, 'the mutant no longer applies to flow.py: update it')
                # A slow killer (the random walks, which run all their seeds before they report) goes with the rest,
                # by its time: first it would cost every later mutant its full run (#354, 750 s instead of 50).
                first = sorted((key for key in killers if times.get(key, 0.0) < 1.0), key=lambda key: times.get(key, 0.0))
                result = run_suites(source.replace(old, new), first=first, times=times)
                self.assertTrue(result.failures, 'no test assertion fails when this rule is broken'
                                + (f' (only errors: {result.errors[0][0].id()})' if result.errors else ''))
                if result.failures:
                    killers.add(test_key(result.failures[0][0]))
        self.assertLess(time.monotonic() - started, 60)


if __name__ == "__main__":
    unittest.main()
