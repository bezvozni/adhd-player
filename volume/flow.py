"""The volume rules, pure: what the listener hears is the Windows volume plus the player's gain, both in dB.

`Flow` takes inputs (a Windows reading, a device change, a page report, a key, a tick every 250 ms) and returns a list
of actions: set Windows, publish the state, record a like, log a decision. It does no I/O, reads no clock, starts no
thread and draws no random number: `now` is the caller's monotonic time in integer milliseconds. The owner performs the
actions in list order, and after a SetWindows or SetWindowsPct it calls `set_result` for it before any other input;
the actions after the Set in the same list come after that `set_result`. docs/adr/0009 says why this module alone owns
the Windows volume. Units: dB as float, Windows percent as float 0..100.

The rules (issue #280; each lives in one place below, and its comment names it):

R1  heard = Windows dB + gain dB. Every automatic change is inaudible; the player is never louder than the listener's
    level (the owner 2026-12-04, dev/SPEC.md H3). Every rule uses the published gain, never the gain a page reports,
    except the up step's wait for the page.
R2  Drain: the gain falls by DRAIN_DB (half a percent of loudness) once per interval, 10 s plus 10 s per raise in the
    last 10 minutes, at most 120 s (M44); floor -40 dB. Only while audible.
R3  Level: the listener sets it with the Windows volume. A gesture settles SETTLE_MS after its last change, and counts
    only if music sounded at some moment during it (the owner 2026-12-29, #104). A net raise of at least RAISE_DB is
    one like and level = max(old, heard) (the owner 2026-12-30, #104); a net lowering of at least LOWER_DB sets the
    level to what is heard.
R4  Return: while audible and nothing else is going on, Windows moves toward WINDOWS_HOME (the owner 2026-12-08), one
    step at most every MOVE_EVERY_MS, each step made up by the gain. Down: Windows first, then the gain up by what
    Windows gave. Up: only from a page that plays the published gain; the gain down first, Windows up only once the
    page plays the lower gain and while the music is audible, then the gain back by what Windows did not give, or
    down by all it gave beyond what was asked. The gain never goes above 0 dB.
R5  Key tap: a third of what is left up to the level, the gain first and Windows for the rest (the Alt+C rule, the
    owner 2026-12-08). One like; never sets the level; nothing while silent or at the level.
R6  Hold (the key held longer than 500 ms, the owner 2026-12-30; keys.py decides when): Windows down HOLD_STEP_PCT
    points at most every HOLD_EVERY_MS while the keys keep repeating; it is the listener's lowering and settles like
    one (R3).
R7  Silence clamp: while the music does not sound, at the moment it starts sounding, at lead entry and on a device
    change, gain = max(floor, min(gain, level - Windows)). A Windows raise made in silence never comes back as louder
    music, while Windows itself just moves (the owner 2026-12-29).
R8  First look: no level known for this device and the music sounds with no gesture open: the level is what is heard
    (dev/SPEC.md V8).
R9  One level per output device; '' holds a level set before the device was known. The gain is one value.
R10 The keys' own label and the end of the flyout presses belong to keys.py (agent design choice 2026-12-30); here a
    tap only answers what it did (`key_up` returns `said`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

WINDOWS_HOME = 50.0          # percent
HOME_BAND_PCT = 1.0          # no return while |pct - 50| <= 1
SILENT_PCT = 2.0             # Windows below this is silence
GAIN_FLOOR_DB = -40.0
GAIN_CEIL_DB = 0.0
DRAIN_DB = 20 * math.log10(0.995)      # about -0.04354
DRAIN_MIN_MS = 10_000
DRAIN_MAX_MS = 120_000
RAISE_WINDOW_MS = 600_000
SETTLE_MS = 4_000
RAISE_DB = 0.5               # a net raise of at least this is a like
LOWER_DB = 0.05              # a net lowering of at least this sets the level
AT_LEVEL_DB = 0.05           # a tap within this of the level does nothing
MOVE_STEP_DB = 0.5
MOVE_EVERY_MS = 2_000
MAX_STUCK = 5
MAX_INC_FOR_RETURN_DB = 1.0
ACK_MARGIN_MS = 150
ACK_TIMEOUT_MS = 2_000
REST_MS = 30_000
HOLD_STEP_PCT = 2.0
HOLD_EVERY_MS = 75
HOLD_LEASE_MS = 150
SOUNDING_STALE_MS = 15_000
EPS_DB = 0.01                # "changed", "applied", "moved" tolerance

STEPS = ('step_down', 'step_up')


@dataclass(frozen=True)
class SetWindows:
    """Set Windows to target_db if it still reads basis_db (compare-and-set). kind: step_down, step_up or tap."""
    target_db: float
    basis_db: float
    kind: str


@dataclass(frozen=True)
class SetWindowsPct:
    """Set the Windows volume to target_pct if it still reads basis_db. kind: hold."""
    target_pct: float
    basis_db: float
    kind: str


@dataclass(frozen=True)
class Publish:
    """state() changed; the owner publishes it to the page."""


@dataclass(frozen=True)
class Like:
    """A raise the listener made (source 'hand': a settled Windows raise; 'key': a tap), at the moment it began."""
    source: str
    moment: dict | None
    net_db: float
    windows_db: float
    gain_db: float
    heard_db: float


@dataclass(frozen=True)
class Log:
    """One decision, for the owner's diagnosis log."""
    event: str
    fields: dict


def _finite(value) -> bool:
    """A real number: not a bool, not NaN or infinite. Reports and stores come from a browser and may hold anything."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class Flow:
    """The volume rules' state. Read the attributes; change them only through the inputs."""

    def __init__(self, now: int):
        self.lead = False                 # True while the active page speaks protocol 2 and the flow leads
        self.gain_db = None               # the published gain target
        self.applied_db = None            # the gain the active page last said it plays
        self.device_id = None
        self.levels = {}                  # R9: the listener's level per device id
        self.windows_db = None
        self.windows_pct = None
        self.muted = False
        self.inc_db = 0.0                 # the endpoint's volume increment in dB, 0.0 = unknown
        self.routed = True                # the page's audio goes to this endpoint
        self.gesture = None               # R3: {'start_db', 'last_at', 'sounded', 'moment', 'source'}
        self.pending = None               # R4: {'kind', 'phase', 'target_gain', 'want', 'deadline', 'ready_at'}
        self.hold = None                  # R6: {'id', 'last_repeat'}
        self.raise_times = []
        self.last_drain_at = now
        self.last_move_at = None          # None: no return step yet
        self.stuck = 0
        self.rest_until = now
        self._page_sounding = False
        self._page_at = now
        self._moment = None
        self._moment_at = now
        self._last_hold_step = None

    # ---- what the rules read ----

    @property
    def _key(self) -> str:
        return self.device_id or ''

    @property
    def level_db(self) -> float | None:
        return self.levels.get(self._key)

    @property
    def heard_db(self) -> float | None:
        # R1: what the listener hears is the Windows volume plus the published gain.
        if self.windows_db is None or self.gain_db is None:
            return None
        return self.windows_db + self.gain_db

    @property
    def sounding(self) -> bool:
        return self.lead and self._page_sounding

    @property
    def audible(self) -> bool:
        return (self.sounding and not self.muted and self.windows_db is not None and self.windows_pct is not None
                and self.windows_pct >= SILENT_PCT)

    def state(self) -> dict:
        return {'lead': self.lead, 'gainDb': self.gain_db, 'levelDb': self.level_db, 'levels': dict(self.levels),
                'raiseTimes': list(self.raise_times), 'lastDrainAt': self.last_drain_at,
                'windowsDb': self.windows_db, 'windowsPct': self.windows_pct, 'muted': self.muted,
                'deviceId': self.device_id, 'sounding': self.sounding, 'audible': self.audible,
                'routed': self.routed, 'gesture': self.gesture is not None,
                'pending': self.pending['kind'] if self.pending else None}

    # ---- inputs ----

    def adopt(self, report: dict, now: int) -> list:
        """Lead entry from the active page's report {'appliedGainDb', 'store'}; again while leading: re-adopt."""
        before, out = self.state(), []
        report = report if isinstance(report, dict) else {}
        store = report.get('store') if isinstance(report.get('store'), dict) else {}
        applied = report.get('appliedGainDb')
        # The gain the page actually plays wins, so lead entry is never louder than what is heard (R1).
        if _finite(applied):
            gain = float(applied)
        elif _finite(store.get('gainDb')):
            gain = float(store['gainDb'])
        else:
            gain = 0.0
        stored = store.get('levels')
        stored = {str(k): float(v) for k, v in stored.items() if _finite(v)} if isinstance(stored, dict) else {}
        if self.lead:
            # Re-adopt (another page took over while leading): never louder than either. The flow's own levels,
            # raises and drain time are newer than any page's copy; the store only fills a device the flow lacks.
            gain = min(self.gain_db, gain)
            for key, level in stored.items():
                self.levels.setdefault(key, level)
        else:
            self.levels = stored
            times = store.get('raiseTimes')
            # Flow time in the future comes from a clock that restarted (the store outlived a reboot), so it is not
            # valid: a raise time there would slow the drain (R2) until the clock reached it, days later perhaps, and
            # a drain time there would stop the drain.
            self.raise_times = [int(t) for t in times if _finite(t) and t <= now] if isinstance(times, list) else []
            drained = store.get('lastDrainAt')
            self.last_drain_at = int(drained) if _finite(drained) and drained <= now else now
        self._move_unknown_device_level()
        if _finite(store.get('ceilingDb')):
            # An old page's store {gainDb, ceilingDb} gives the current device's level.
            self.levels.setdefault(self._key, float(store['ceilingDb']))
        self.lead = True
        self.gain_db = max(GAIN_FLOOR_DB, min(GAIN_CEIL_DB, gain))
        self.applied_db = float(applied) if _finite(applied) else None
        self.gesture = self.pending = self.hold = None
        self.stuck = 0
        self.rest_until = now
        out.append(Log('adopt', {'gain_db': self.gain_db, 'level_db': self.level_db}))
        if not self.audible:
            self._clamp('lead entry', out)
        return self._finish(before, out, always=True)

    def follow(self, now: int) -> list:
        """Lead off: an old page runs its own flow. Levels, raises and Windows are kept."""
        before = self.state()
        self.lead = False
        self.gain_db = self.applied_db = None
        self.gesture = self.pending = self.hold = None
        # The page that reported has given up; its last sounding report must not count at the next lead entry.
        self._page_sounding = False
        return self._finish(before, [Log('follow', {})], always=True)

    def reading(self, db: float | None, pct: float | None, muted: bool, now: int) -> list:
        """The Windows volume as read now; db None: unknown (the adapter is failing)."""
        before, out = self.state(), []
        self._windows_read(db, pct, muted, now, 'hand', out)
        return self._finish(before, out)

    def device(self, device_id: str | None, db, pct, muted: bool, inc_db: float, now: int) -> list:
        """A new output endpoint (None: no device): a new baseline."""
        before, out = self.state(), []
        self.gesture = self.pending = self.hold = None
        self.stuck = 0
        self.device_id = device_id
        self._move_unknown_device_level()
        self.windows_db = float(db) if _finite(db) else None
        self.windows_pct = float(pct) if _finite(pct) and self.windows_db is not None else None
        self.muted = bool(muted)
        self.inc_db = float(inc_db) if _finite(inc_db) and inc_db > 0 else 0.0
        out.append(Log('device', {'device_id': device_id, 'windows_db': self.windows_db, 'inc_db': self.inc_db}))
        # R7 even while sounding: a switch is a jump in loudness anyway, and the new device must not be louder.
        self._clamp('device', out)
        return self._finish(before, out, always=True)

    def page(self, sounding: bool, moment: dict | None, applied_db: float | None, routed: bool, now: int) -> list:
        """A report from the active page: whether music sounds, where it is, the gain it plays, where its audio goes."""
        before, out = self.state(), []
        sounding = bool(sounding)
        if sounding and not self.sounding:
            # R7 at the moment the music starts sounding, with the state from before this report.
            self._clamp('starts sounding', out)
        self._page_sounding = sounding
        self._page_at = now
        self._moment = dict(moment) if isinstance(moment, dict) else None
        self._moment_at = now
        if _finite(applied_db):
            self.applied_db = float(applied_db)
        self.routed = bool(routed)
        self._see_ack(now)
        return self._finish(before, out)

    def set_result(self, action, outcome: str, after_db: float | None, after_pct: float | None, now: int) -> list:
        """What the owner's SetWindows or SetWindowsPct did: 'moved', 'changed' (someone else moved Windows first,
        after_* is that reading) or 'failed' (nothing moved)."""
        before, out = self.state(), []
        kind = action.kind
        if kind in STEPS:
            # R4: one step at most every MOVE_EVERY_MS counts every compare-and-set the flow made, whatever its
            # outcome, so a device switch or a re-adopt right after a refused step does not fire the next one early.
            self.last_move_at = now
        if outcome == 'failed':
            if kind in STEPS:
                if kind == 'step_up':
                    self._restore_up_gain()     # R4: the gain back by what Windows did not give, here all of it
                self.pending = None
                self._rest(now, 'set failed', out)
            # A tap just loses its Windows part (its gain is published already); a hold step is not taken.
            return self._finish(before, out)
        if outcome == 'changed':
            # Compare-and-set: the listener's change landed first and wins; the step does not happen.
            if kind == 'step_up':
                self._restore_up_gain()
            if kind in STEPS:
                self.pending = None
            self._windows_read(after_db, after_pct, self.muted, now, 'hand', out)
            return self._finish(before, out)
        if outcome != 'moved':
            raise ValueError(f'unknown set outcome {outcome!r}')
        if kind == 'hold' or not _finite(after_db):
            # R6: a hold step is the listener's own lowering, so it opens or extends a gesture from where Windows was.
            self._windows_read(after_db, after_pct, self.muted, now, 'key', out)
            return self._finish(before, out)
        basis = action.basis_db
        sign = -1.0 if kind == 'step_down' else 1.0
        want = sign * (action.target_db - basis)
        moved = sign * (after_db - basis)
        if kind == 'step_down':
            # Credited: the part of the move that is the flow's own, at most one endpoint increment beyond what it
            # asked. A deeper lowering read back with it is the listener's, and it stays a lowering they hear.
            credited = max(0.0, min(moved, want + max(self.inc_db, EPS_DB)))
        else:
            # R1 decides an up step's or a tap's overshoot: all of it comes off the gain, however far beyond one
            # increment it went. An endpoint that rounds to whole percent while it reports no increment overshoots by
            # up to half a point (1.4 dB at 5% on a 34.32*log10 taper), and booking that as the listener's would make
            # the music louder with no one touching anything. A listener's raise in the instant between the set and
            # its read-back is absorbed instead, which is the quieter mistake.
            credited = max(0.0, moved)
        excess = credited - want
        if kind == 'step_down':
            # R4 down: Windows went first; now the gain rises by what Windows gave, never above 0 dB.
            self.gain_db = min(GAIN_CEIL_DB, self.gain_db + credited)
            self.pending = {'kind': 'down', 'phase': 'await_apply', 'target_gain': self.gain_db, 'want': want,
                            'deadline': now + ACK_TIMEOUT_MS, 'ready_at': None}
        elif kind == 'step_up':
            gain_was = self.gain_db
            if excess > EPS_DB:
                # Overshoot: Windows gave more than asked, so the gain drops by the excess (R1).
                self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - excess)
            else:
                # R4 up: the gain back by what Windows did not give, never above where it was before the step.
                self.gain_db = min(self.gain_db + max(0.0, want - credited), self._up_gain_before(), GAIN_CEIL_DB)
            self.pending = None
            if self.gain_db > gain_was:
                self.pending = {'kind': 'up', 'phase': 'await_apply', 'target_gain': self.gain_db, 'want': want,
                                'deadline': now + ACK_TIMEOUT_MS, 'ready_at': None}
        else:
            if excess > EPS_DB:
                # A tap's Windows part overshot: the gain drops by the excess, so the tap lands where it was planned.
                self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - excess)
            if self.gesture is not None:
                # The tap's own Windows move is not the listener's hand: the open gesture starts that much higher.
                self.gesture['start_db'] += credited
        if kind in STEPS:
            self.stuck = min(MAX_STUCK, self.stuck + 1) if credited < EPS_DB else 0
            out.append(Log('step', {'kind': kind, 'want_db': want, 'credited_db': credited, 'gain_db': self.gain_db}))
        # Windows is where the flow's own move put it; whatever moved beyond that is someone else's change.
        self.windows_db = basis + sign * credited
        self._windows_read(after_db, after_pct, self.muted, now, 'hand', out)
        return self._finish(before, out)

    def key_up(self, now: int) -> tuple[list, str]:
        """R5, a tap of the volume key. Returns (actions, said): raised, at_level, silent, no_level or forward."""
        if not self.lead:
            return [], 'forward'
        if not self.audible:
            return [], 'silent'
        level = self.level_db
        if level is None:
            return [], 'no_level'
        if self.heard_db >= level - AT_LEVEL_DB:
            return [], 'at_level'
        before, out = self.state(), []
        # Taps are never dropped: a pending step gives way. An up step waiting for the page keeps its lowered gain.
        self._cancel_pending('tap', out)
        heard = self.heard_db
        r = 10 ** ((heard - level) / 20)
        up = min(level - heard, level + 20 * math.log10(r + (1 - r) / 3) - heard)
        to_gain = min(up, -self.gain_db)
        to_windows = up - to_gain
        if not self.routed or self.windows_pct >= 100:
            to_windows = 0.0
        else:
            to_windows = self._snap(to_windows)
        # The gain first (published before the Windows set), Windows for the rest.
        self.gain_db = min(GAIN_CEIL_DB, self.gain_db + to_gain)
        windows_after = self.windows_db
        if to_windows > EPS_DB:
            windows_after += to_windows
            out.append(SetWindows(self.windows_db + to_windows, self.windows_db, 'tap'))
        out.append(Like('key', self._moment_now(now), up, windows_after, self.gain_db, windows_after + self.gain_db))
        self.raise_times.append(now)
        out.append(Log('like', {'source': 'key', 'net_db': up, 'to_gain_db': to_gain, 'to_windows_db': to_windows}))
        return self._finish(before, out), 'raised'

    def key_down(self, hold_id, now: int) -> list:
        """R6, a repeat of a held volume key: a lease on the hold. Works in follow mode too (the owner is the only
        writer), but there it opens no gesture."""
        before, out = self.state(), []
        if self.hold is None or self.hold['id'] != hold_id:
            self.hold = {'id': hold_id, 'last_repeat': now}
        else:
            self.hold['last_repeat'] = now
        self._cancel_pending('hold', out)
        self._hold_step(now, out)
        return self._finish(before, out)

    def key_cancel(self, hold_id, now: int) -> list:
        """Ends that hold, with nothing restored: what it lowered is the listener's."""
        if self.hold is None or self.hold['id'] != hold_id:
            return []
        self.hold = None
        return [Log('hold', {'ended': 'cancel'})]

    def tick(self, now: int) -> list:
        """Every 250 ms: the timed rules, in this order."""
        before, out = self.state(), []
        if self._page_sounding and now - self._page_at >= SOUNDING_STALE_MS:
            # No report for 15 s: the page is gone or frozen, so the music counts as silent (R7 follows below).
            self._page_sounding = False
            out.append(Log('stale', {'since_ms': now - self._page_at}))
        self._pending_tick(now, out)
        if self.hold is not None:
            if now - self.hold['last_repeat'] > HOLD_LEASE_MS:
                self.hold = None                 # R6: the keys stopped repeating; a backlog never lowers on its own
                out.append(Log('hold', {'ended': 'lease'}))
            elif not self._has_set(out):
                self._hold_step(now, out)
        self._settle(now, out)
        if self.lead and not self.audible:
            self._clamp('silence', out)
        self._first_look(out)
        self._drain(now, out)
        if not self._has_set(out):
            self._return_step(now, out)
        return self._finish(before, out)

    # ---- the rules ----

    def _windows_read(self, db, pct, muted, now, source, out) -> None:
        """R3: while leading, a Windows change the flow did not make is the listener's gesture."""
        if not _finite(db):
            if self.gesture is not None or self.pending is not None:
                out.append(Log('cancel', {'why': 'windows unknown'}))
            self.windows_db = self.windows_pct = None
            self.muted = bool(muted)
            self.gesture = self.pending = None
            return
        db = float(db)
        if self.lead and self.windows_db is not None and abs(db - self.windows_db) > EPS_DB:
            heard_now = self.sounding and not muted
            if self.gesture is None:
                self.gesture = {'start_db': self.windows_db, 'last_at': now, 'sounded': heard_now,
                                'moment': self._moment_now(now), 'source': source}
            else:
                self.gesture['last_at'] = now
                self.gesture['sounded'] = self.gesture['sounded'] or heard_now
            if self.pending is not None and self.pending['phase'] == 'await_page':
                # The listener comes first: an up step still waiting for the page is dropped, its gain stays lower.
                self.pending = None
                out.append(Log('cancel', {'why': 'listener'}))
        self.windows_db = db
        self.windows_pct = float(pct) if _finite(pct) else None
        self.muted = bool(muted)

    def _settle(self, now, out) -> None:
        """R3: a gesture with no change for SETTLE_MS is done; its net change decides."""
        gesture = self.gesture
        if gesture is None or now - gesture['last_at'] < SETTLE_MS:
            return
        self.gesture = None
        net = self.windows_db - gesture['start_db']
        if not gesture['sounded'] or not self.lead:
            # The owner 2026-12-29 (#104): a change made while no music sounded is not a level; R7 covers silence.
            out.append(Log('settle', {'net_db': net, 'sounded': False}))
            return
        heard, level = self.heard_db, self.level_db
        out.append(Log('settle', {'net_db': net, 'sounded': True}))
        if net >= RAISE_DB:
            # The owner 2026-12-30 (#104): a net raise is one like and never lowers the level.
            out.append(Like('hand', gesture['moment'], net, self.windows_db, self.gain_db, heard))
            self.raise_times.append(now)
            self.levels[self._key] = heard if level is None else max(level, heard)
            out.append(Log('like', {'source': 'hand', 'net_db': net}))
        elif net <= -LOWER_DB:
            self.levels[self._key] = heard
        if self.level_db != level:
            out.append(Log('level', {'from_db': level, 'to_db': self.level_db}))

    def _clamp(self, why, out) -> None:
        """R7: what is heard is at most the level, by the gain alone. Windows itself is left where it is."""
        level = self.level_db
        if not self.lead or level is None or self.windows_db is None or self.gain_db is None:
            return
        gain = max(GAIN_FLOOR_DB, min(self.gain_db, level - self.windows_db))
        if gain != self.gain_db:
            out.append(Log('clamp', {'why': why, 'from_db': self.gain_db, 'to_db': gain}))
            self.gain_db = gain

    def _first_look(self, out) -> None:
        """R8: the first time music sounds on a device with no level, what is heard is the level."""
        if self.lead and self.audible and self.level_db is None and self.gesture is None:
            self.levels[self._key] = self.heard_db
            out.append(Log('first_look', {'level_db': self.heard_db}))

    def _drain(self, now, out) -> None:
        """R2: one inaudible step down per interval, only while the listener can hear it and answer it."""
        if not (self.lead and self.audible):
            return
        self.raise_times = [t for t in self.raise_times if now - t < RAISE_WINDOW_MS]
        interval = min(DRAIN_MAX_MS, DRAIN_MIN_MS * (1 + len(self.raise_times)))
        if now - self.last_drain_at < interval:
            return
        self.gain_db = max(GAIN_FLOOR_DB, self.gain_db + DRAIN_DB)
        self.last_drain_at = now
        if self.pending is not None and self.pending['phase'] == 'await_apply':
            # The page now plays the drained gain, which is still "applied": the wait must not end in a rest.
            self.pending['target_gain'] = min(self.pending['target_gain'], self.gain_db)
        out.append(Log('drain', {'gain_db': self.gain_db, 'interval_ms': interval}))

    def _return_step(self, now, out) -> None:
        """R4: one step of Windows toward WINDOWS_HOME, made up by the gain."""
        if not (self.lead and self.audible and self.routed) or self.inc_db > MAX_INC_FOR_RETURN_DB:
            return
        if self.gesture is not None or self.pending is not None or self.hold is not None or now < self.rest_until:
            return
        if self.last_move_at is not None and now - self.last_move_at < MOVE_EVERY_MS:
            return
        off = self.windows_pct - WINDOWS_HOME
        if abs(off) <= HOME_BAND_PCT:
            return
        size = MOVE_STEP_DB * (1 + self.stuck)
        if self.inc_db > 0:
            size = max(size, self.inc_db)
        db = self.windows_db
        if off > 0:
            # Down: Windows first; set_result raises the gain by what Windows gave, so the gain's room to 0 dB caps it.
            want = self._snap(min(size, -self.gain_db))
            if want > EPS_DB:
                out.append(SetWindows(db - want, db, 'step_down'))
                out.append(Log('step', {'kind': 'step_down', 'want_db': want}))
        else:
            # Up: the gain down first; Windows follows on a later tick, once the page plays the lower gain. The step
            # starts only when the page's last report says it plays the published gain. Otherwise a report from
            # before a gain rise (a tap the page has not played yet) already sits at or under the lowered target, it
            # would acknowledge the step at once, and Windows would rise while the page still plays the higher gain.
            if self.applied_db is None or abs(self.applied_db - self.gain_db) > EPS_DB:
                return
            want = self._snap(min(size, self.gain_db - GAIN_FLOOR_DB))
            if want > EPS_DB:
                self.gain_db -= want
                self.pending = {'kind': 'up', 'phase': 'await_page', 'target_gain': self.gain_db, 'want': want,
                                'deadline': now + ACK_TIMEOUT_MS, 'ready_at': None}
                out.append(Log('step', {'kind': 'step_up', 'want_db': want, 'gain_db': self.gain_db}))

    def _pending_tick(self, now, out) -> None:
        """R4: a pending step waits for the page, then moves on; no answer in time means a rest."""
        self._see_ack(now)
        pending = self.pending
        if pending is None:
            return
        if pending['phase'] == 'await_page':
            if pending['ready_at'] is None:
                if now >= pending['deadline']:
                    self._restore_up_gain()
                    self.pending = None
                    self._rest(now, 'page did not play the lower gain', out)
            elif now >= pending['ready_at']:
                if self.audible and self.routed:
                    pending['phase'] = 'setting'
                    out.append(SetWindows(self.windows_db + pending['want'], self.windows_db, 'step_up'))
                elif now >= pending['deadline']:
                    # R4 moves Windows only while audible: a raise while the music is silent, or while its audio
                    # plays on another output, is heard uncompensated in every other app. So the step waits for the
                    # music until its deadline, then gives its gain back like a step the page never answered.
                    self._restore_up_gain()
                    self.pending = None
                    self._rest(now, 'not audible', out)
        elif pending['phase'] == 'await_apply' and now >= pending['deadline']:
            self.pending = None
            self._rest(now, 'page did not play the gain', out)

    def _see_ack(self, now) -> None:
        """The page's applied gain answers a pending step: lower for an up step (plus a margin for the audio buffer),
        at least the target after a gain rise."""
        pending = self.pending
        if pending is None or self.applied_db is None:
            return
        if pending['phase'] == 'await_page':
            if pending['ready_at'] is None and self.applied_db <= pending['target_gain'] + EPS_DB:
                pending['ready_at'] = now + ACK_MARGIN_MS
        elif pending['phase'] == 'await_apply' and self.applied_db >= pending['target_gain'] - EPS_DB:
            self.pending = None

    def _hold_step(self, now, out) -> None:
        """R6: one hold step, at most every HOLD_EVERY_MS."""
        if self.windows_db is None or self.windows_pct is None or self.windows_pct <= 0:
            return
        if self._last_hold_step is not None and now - self._last_hold_step < HOLD_EVERY_MS:
            return
        self._last_hold_step = now
        out.append(SetWindowsPct(max(0.0, self.windows_pct - HOLD_STEP_PCT), self.windows_db, 'hold'))
        out.append(Log('hold', {'from_pct': self.windows_pct}))

    # ---- helpers ----

    def _move_unknown_device_level(self) -> None:
        # R9: a level kept while the device was not known yet ('') belongs to the first device that becomes known.
        if self.device_id and '' in self.levels and self.device_id not in self.levels:
            self.levels[self.device_id] = self.levels.pop('')

    def _up_gain_before(self) -> float:
        pending = self.pending
        if pending is None or pending['kind'] != 'up':
            return GAIN_CEIL_DB
        return pending['target_gain'] + pending['want']

    def _restore_up_gain(self) -> None:
        if self.pending is not None and self.pending['kind'] == 'up':
            self.gain_db = min(self.gain_db + self.pending['want'], self._up_gain_before(), GAIN_CEIL_DB)

    def _cancel_pending(self, why, out) -> None:
        if self.pending is not None:
            out.append(Log('cancel', {'why': why, 'pending': self.pending['kind']}))
            self.pending = None

    def _rest(self, now, why, out) -> None:
        self.rest_until = now + REST_MS
        out.append(Log('rest', {'why': why, 'until': self.rest_until}))

    def _snap(self, db: float) -> float:
        """Down to whole endpoint increments, when the increment is known (the tiny slack absorbs float error)."""
        if self.inc_db <= 0:
            return db
        return math.floor(db / self.inc_db + 1e-9) * self.inc_db

    def _moment_now(self, now) -> dict | None:
        """The page's last moment, moved on by the time since it arrived while the track plays."""
        if self._moment is None:
            return None
        moment = dict(self._moment)
        if moment.get('playing') and _finite(moment.get('pos')):
            moment['pos'] = round(moment['pos'] + (now - self._moment_at) / 1000, 3)
        return moment

    @staticmethod
    def _has_set(out) -> bool:
        return any(isinstance(action, (SetWindows, SetWindowsPct)) for action in out)

    def _finish(self, before, out, always=False) -> list:
        """One Publish per list if the state changed: it carries every change of this call, so it goes before the
        Set (whose result is another call) and before a like (a tap publishes its gain first)."""
        sets = [i for i, action in enumerate(out) if isinstance(action, (SetWindows, SetWindowsPct))]
        assert len(sets) <= 1, 'a list holds at most one Windows set'
        if always or self.state() != before:
            first = [i for i, action in enumerate(out) if isinstance(action, (SetWindows, SetWindowsPct, Like))]
            out.insert(first[0] if first else len(out), Publish())
        return out
