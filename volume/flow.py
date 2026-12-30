"""The volume rules, pure: what the listener hears is the Windows volume plus the player's gain, both in dB.

`Flow` takes inputs (a Windows reading, a device change, a page report, a key, a tick every 250 ms) and returns a list
of actions: set Windows, publish the state, record a like, log a decision. It does no I/O, reads no clock, starts no
thread and draws no random number: `now` is the caller's monotonic time in integer milliseconds. The owner performs the
actions in list order, and after a SetWindows or SetWindowsPct it calls `set_result` for it before any other input;
the actions after the Set in the same list come after that `set_result`. A set whose outcome is 'unknown' (it went
through, but its read-back failed) waits for its read-back: the owner reads Windows again at once, after a reacquire if
needed, not at its next sanity read, and that `reading` (db None if the read fails too) or a `device` input ends the
wait; until then the flow asks for no other Windows set. The read-back credits the flow only where its set could have
landed, within the endpoint's rounding; the rest is the listener's change, so the shorter the wait, the less of a
listener's change can hide in that rounding. docs/adr/0009 says why this module alone owns the Windows volume. Units:
dB as float, Windows percent as float 0..100.

The rules (issue #280; each lives in one place below, and its comment names it):

R1  heard = Windows dB + gain dB. Every automatic change is inaudible; the player is never louder than the listener's
    level (the owner 2026-12-04, dev/SPEC.md H3). Every rule uses the published gain, never the gain a page reports,
    except the up step's wait for the page.
R2  Drain: the gain falls by DRAIN_DB (half a percent of loudness) once per interval, 10 s plus 10 s per raise in the
    last 10 minutes, at most 120 s (M44); floor -40 dB. Only while audible.
R3  Level: the listener sets it with the Windows volume. A gesture settles SETTLE_MS after its last change, and counts
    only if music sounded at some moment during it (the owner 2026-12-29, #104). Its last change made while the music
    sounded decides: the net change from the gesture's start to that change, and what was heard right after it. A net
    raise of at least RAISE_DB is one like and level = max(old, heard) (the owner 2026-12-30, #104); a net lowering of
    at least LOWER_DB sets the level to what was heard. A change made after it in silence just moves Windows (R7). A
    change of lead (follow, or adopt while leading) settles an open gesture at once, and the next lead entry keeps a
    level follow() settled while the page's store still holds that device's level from before it, so an in-place page
    swap never loses it.
R4  Return: while audible and nothing else is going on, Windows moves toward WINDOWS_HOME (the owner 2026-12-08), one
    step at most every MOVE_EVERY_MS, each step made up by the gain. Down: Windows first, then the gain up by all
    Windows gave, rounding included, as far as the gain's room to 0 dB allows; a move beyond that room only makes the
    music quieter. Up: only from a page that plays the published gain; the gain down first, Windows up only once the
    page plays the lower gain and while the music is audible, then the gain back by what Windows did not give, or
    down by all it gave beyond what was asked. The gain never goes above 0 dB. The read-back of the flow's own set is
    never the listener's: it opens no gesture and never sets the level. A step that moved more than it asked teaches
    the endpoint's real step: later steps are whole such steps, none is taken while the gain has less room than one,
    and an endpoint seen to step more than MAX_INC_FOR_RETURN_DB gets no return, as one that reports such an
    increment.
R5  Key tap: a third of what is left up to the level, the gain first and Windows for the rest (the Alt+C rule, the
    owner 2026-12-08). One like; never sets the level; nothing while silent or at the level. While a gesture is open
    the level is the one it will set (R3), and while a raise waits for its read-back Windows is where that raise put
    it.
R6  Hold (the key held longer than 500 ms, the owner 2026-12-30; keys.py decides when): Windows down HOLD_STEP_PCT
    points at most every HOLD_EVERY_MS while the keys keep repeating; it is the listener's lowering and settles like
    one (R3).
R7  Silence clamp: while the music does not sound, at the moment it starts sounding, at lead entry and on a device
    change, gain = max(floor, min(gain, level - Windows)). While a gesture is open, the level here is the one that
    gesture will set when it settles (R3), so a raise made while the music sounded survives a pause before it settles.
    A Windows raise made in silence never comes back as louder music, while Windows itself just moves (the owner
    2026-12-29). Lead entry clamps whether or not the page already sounds, and whichever of page() and adopt() comes
    first: after an in-place page swap heard is at or under the level and nothing changes.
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
        self.eff_inc_db = 0.0             # R4: the step the endpoint was seen to take beyond what a step asked
        self.routed = True                # the page's audio goes to this endpoint
        self.gesture = None               # R3: {'start_db', 'last_at', 'sounded', 'heard', 'moment', 'source'}
        self.pending = None               # R4: {'kind', 'phase', 'target_gain', 'want', 'deadline', 'ready_at'}
        self.hold = None                  # R6: {'id', 'last_repeat'}
        self.readback = None              # a SetWindows or SetWindowsPct whose outcome was 'unknown'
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
        self._follow_level = None         # R3: the level follow() just settled, for the next lead entry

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
        """Lead entry from the active page's report {'appliedGainDb', 'store'}; again while leading: re-adopt.

        A level the flow's own follow() just settled on this device stays when the store still holds that device's
        level from before the settle (R3). It ends with the silence clamp (R7) whether or not the page sounds, so the
        result is the same whichever of page() and adopt() the owner calls first. After an in-place page swap heard is
        at or under the level and the clamp changes nothing; it lowers a sounding page only when heard is above the
        level: Windows rose while nobody led (audit V14), or the level came from the store for a device the flow had
        none for."""
        before, out = self.state(), []
        if self.lead:
            # R3: a re-adopt ends an open gesture; it settles now, so the clamp below cannot undo the listener's raise.
            self._settle(now, out, why='adopt')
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
        kept, self._follow_level = self._follow_level, None
        if (kept is not None and not self.lead and kept['key'] == self._key
                and self.levels.get(kept['key']) == kept['was']):
            # R3: follow() settled a gesture and published the new level, but the store still holds that device's
            # level from before the settle (or none): the page had not stored that Publish when it swapped. The flow's
            # level is the newer one; taking the store's would drop a raise while the music plays (the review of #282).
            # Any other stored value is newer still (another page's own flow set it while this one followed) and wins.
            self.levels[kept['key']] = kept['level']
        self.lead = True
        self.gain_db = max(GAIN_FLOOR_DB, min(GAIN_CEIL_DB, gain))
        self.applied_db = float(applied) if _finite(applied) else None
        self.gesture = self.pending = self.hold = None
        self.stuck = 0
        self.rest_until = now
        out.append(Log('adopt', {'gain_db': self.gain_db, 'level_db': self.level_db}))
        self._clamp('lead entry', out)
        return self._finish(before, out, always=True)

    def follow(self, now: int) -> list:
        """Lead off: an old page runs its own flow. Levels, raises and Windows are kept; an open gesture settles now."""
        before, out = self.state(), []
        self._follow_level = None
        if self.lead:
            # R3: the lead ends, so the gesture does: what the listener set while the music sounded is kept.
            key, was = self._key, self.level_db
            self._settle(now, out, why='follow')
            if self.level_db != was:
                self._follow_level = {'key': key, 'was': was, 'level': self.level_db}
        self.lead = False
        self.gain_db = self.applied_db = None
        self.gesture = self.pending = self.hold = None
        # The page that reported has given up; its last sounding report must not count at the next lead entry.
        self._page_sounding = False
        out.append(Log('follow', {}))
        return self._finish(before, out, always=True)

    def reading(self, db: float | None, pct: float | None, muted: bool, now: int) -> list:
        """The Windows volume as read now; db None: unknown (the adapter is failing). After a set whose outcome was
        'unknown', this reading is that set's read-back. A SetWindows is credited as 'moved' at the place it could
        have landed nearest the reading (_own_landing), and whatever lies beyond is the listener's change, made between
        the set and this reading: it opens or extends a gesture. A hold step's read-back is the listener's anyway."""
        before, out = self.state(), []
        action, self.readback = self.readback, None
        if action is not None and self.lead and _finite(db) and isinstance(action, SetWindows):
            # The set went through. Only where it could have landed is the flow's own move; the rest of what the
            # reading shows is the listener's change, made between the set and this read-back (R1, R3).
            db = float(db)
            own = self._own_landing(action, db, pct)
            out.append(Log('readback', {'kind': action.kind, 'windows_db': db, 'own_db': own}))
            # Where the reading lies beyond where the set could land, the landing is a bound, not a place the endpoint
            # was seen to stop: it teaches nothing about the endpoint's step.
            self._moved(action, own, pct if own == db else None, now, out, learn=own == db)
            self._windows_read(db, pct, muted, now, 'hand', out)
        elif action is not None and self.lead and _finite(db):
            # A hold step's read-back: its move is the listener's anyway (R6).
            self.muted = bool(muted)
            out.append(Log('readback', {'kind': action.kind, 'windows_db': float(db)}))
            self._moved(action, float(db), pct, now, out)
        else:
            self._windows_read(db, pct, muted, now, 'hand', out)
        return self._finish(before, out)

    def device(self, device_id: str | None, db, pct, muted: bool, inc_db: float, now: int) -> list:
        """A new output endpoint (None: no device): a new baseline."""
        before, out = self.state(), []
        self.gesture = self.pending = self.hold = self.readback = None
        self.stuck = 0
        self.eff_inc_db = 0.0                # a new endpoint rounds its own way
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
        """What the owner's SetWindows or SetWindowsPct did:

        'moved'    Windows is now after_db / after_pct.
        'changed'  someone else moved Windows first (compare-and-set); after_* is that reading, and the set did not
                   happen.
        'failed'   nothing moved.
        'unknown'  the set went through but its read-back failed (after_* None). The step is neither undone nor booked
                   as the listener's: it waits for its read-back, the owner's next reading(), taken at once. That
                   reading is credited as 'moved' where the set could have landed, and the rest is the listener's
                   change (see reading). Until then the flow asks for no other Windows set."""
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
        if outcome == 'unknown':
            # A step_up keeps its lowered gain, a step_down has not raised it yet, a tap's gain is published already:
            # none of them is louder than before while Windows sits where the set put it.
            self.readback = action
            out.append(Log('readback', {'kind': kind, 'awaiting': True}))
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
        self._moved(action, after_db, after_pct, now, out)
        return self._finish(before, out)

    def key_up(self, now: int) -> tuple[list, str]:
        """R5, a tap of the volume key. Returns (actions, said): raised, at_level, silent, no_level or forward."""
        if not self.lead:
            return [], 'forward'
        if not self.audible:
            return [], 'silent'
        # R5 against the level an open gesture will set (R3), the ceiling the silence clamp uses too (R7): right after
        # a hand lowering the tap is at that lower level, and a tap above it would be taken back at the next silence.
        level = self._gesture_level(self.gesture)
        if level is None:
            return [], 'no_level'
        windows = self._windows_for_tap()
        heard = windows + self.gain_db
        if heard >= level - AT_LEVEL_DB:
            return [], 'at_level'
        before, out = self.state(), []
        # Taps are never dropped: a pending step gives way. An up step waiting for the page keeps its lowered gain.
        self._cancel_pending('tap', out)
        r = 10 ** ((heard - level) / 20)
        up = min(level - heard, level + 20 * math.log10(r + (1 - r) / 3) - heard)
        to_gain = min(up, -self.gain_db)
        to_windows = up - to_gain
        if not self.routed or self.windows_pct >= 100 or self.readback is not None:
            to_windows = 0.0
        else:
            to_windows = self._snap(to_windows)
        # The gain first (published before the Windows set), Windows for the rest.
        self.gain_db = min(GAIN_CEIL_DB, self.gain_db + to_gain)
        windows_after = windows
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

    def _moved(self, action, after_db, after_pct, now, out, learn=True) -> None:
        """A set landed at after_db ('moved', or the read-back of an 'unknown' one). A step's or a tap's move is the
        flow's own, all of it, rounding included (R1, R4); a hold step's is the listener's (R6)."""
        kind = action.kind
        if kind == 'hold' or not _finite(after_db):
            # R6: a hold step is the listener's own lowering, so it opens or extends a gesture from where Windows was.
            self._windows_read(after_db, after_pct, self.muted, now, 'key', out)
            return
        basis = action.basis_db
        sign = -1.0 if kind == 'step_down' else 1.0
        want = sign * (action.target_db - basis)
        moved = after_db - basis            # up is positive
        gave = sign * moved                 # how far Windows went the way the set asked
        # R1: what an up step or a tap gave beyond what was asked comes off the gain, all of it, however far beyond one
        # increment it went: an endpoint that rounds to whole percent while it reports no increment overshoots by up to
        # half a point (1.4 dB at 5% on a 34.32*log10 taper).
        excess = gave - want
        if kind == 'step_down':
            # R4 down: Windows went first; the gain makes up all it gave, as far as its room to 0 dB allows. Rounding
            # further down is the flow's own move too: booked as the listener's lowering it would sink the level with
            # nobody touching anything. Beyond the room the music only gets quieter, and the level stays.
            room = GAIN_CEIL_DB - self.gain_db
            self.gain_db = max(GAIN_FLOOR_DB, min(GAIN_CEIL_DB, self.gain_db - moved))
            if gave > room + EPS_DB:
                out.append(Log('quieter', {'kind': kind, 'by_db': gave - room}))
            self.pending = {'kind': 'down', 'phase': 'await_apply', 'target_gain': self.gain_db, 'want': want,
                            'deadline': now + ACK_TIMEOUT_MS, 'ready_at': None}
        elif kind == 'step_up':
            gain_was = self.gain_db
            if excess > EPS_DB:
                # Overshoot: Windows gave more than asked, so the gain drops by the excess (R1).
                self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - excess)
            else:
                # R4 up: the gain back by what Windows did not give, never above where it was before the step.
                self.gain_db = min(self.gain_db + max(0.0, want - gave), self._up_gain_before(), GAIN_CEIL_DB)
            self.pending = None
            if self.gain_db > gain_was:
                self.pending = {'kind': 'up', 'phase': 'await_apply', 'target_gain': self.gain_db, 'want': want,
                                'deadline': now + ACK_TIMEOUT_MS, 'ready_at': None}
        else:
            if excess > EPS_DB:
                # A tap's Windows part overshot: the gain drops by the excess, so the tap lands where it was planned.
                self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - excess)
            if self.gesture is not None:
                # The tap's own Windows move is not the listener's hand: the open gesture's start moves with it.
                self.gesture['start_db'] += moved
        if kind in STEPS:
            self.stuck = min(MAX_STUCK, self.stuck + 1) if gave < EPS_DB else 0
            if learn and gave > want + EPS_DB:
                # R4: the endpoint rounds coarser than it reports (a whole percent, say, with no increment). Its real
                # step becomes the return's increment, so a step never asks for less than the endpoint will move.
                self.eff_inc_db = gave
            out.append(Log('step', {'kind': kind, 'want_db': want, 'gave_db': gave, 'gain_db': self.gain_db}))
        # Windows is where the flow's own move put it; none of it is the listener's.
        self.windows_db = float(after_db)
        self.windows_pct = float(after_pct) if _finite(after_pct) else None

    def _own_landing(self, action, db, pct) -> float:
        """Where the read-back of an 'unknown' SetWindows says the flow's own set landed: the reading itself where the
        set could have put Windows, else the nearest such place. A raise (an up step or a tap) lands where it asked,
        or stays where it was if the endpoint ignored it, each within the endpoint's rounding; anywhere else the
        listener moved Windows, and between the two the listener lowered it from where the set put it. A down step may
        land anywhere from where it was to where it asked, plus the rounding: a partial move booked as the listener's
        raise would make the music louder. Booking the listener's change as the flow's would undo it (the review of
        #282: a lowering made right after a down step came back louder)."""
        tol = self._rounding_db(action.basis_db, db, pct)
        basis, target = action.basis_db, action.target_db
        if action.kind == 'step_down':
            return min(max(db, target - tol), basis + tol)
        if abs(db - basis) <= tol or abs(db - target) <= tol:
            return db
        return target + tol if db > target else target - tol

    def _rounding_db(self, basis_db, db, pct) -> float:
        """How far the endpoint may round a set: its increment, or one percent point when it reports none (measured
        from the reading before the set and this one), and at least the step it was seen to take (R4). With no
        percent to measure by, MAX_INC_FOR_RETURN_DB."""
        if self.inc_db > 0:
            tol = self.inc_db
        elif _finite(pct) and self.windows_pct is not None and abs(pct - self.windows_pct) > 1e-6:
            tol = abs(db - basis_db) / abs(pct - self.windows_pct)
        else:
            tol = MAX_INC_FOR_RETURN_DB
        return max(tol, self.eff_inc_db)

    def _windows_read(self, db, pct, muted, now, source, out) -> None:
        """R3: while leading, a Windows change the flow did not make is the listener's gesture."""
        if not _finite(db):
            if self.gesture is not None or self.pending is not None:
                out.append(Log('cancel', {'why': 'windows unknown'}))
            self.windows_db = self.windows_pct = None
            self.muted = bool(muted)
            self.gesture = self.pending = self.readback = None
            return
        db = float(db)
        if self.lead and self.windows_db is not None and abs(db - self.windows_db) > EPS_DB:
            heard_now = self.sounding and not muted
            opened = self.gesture is None
            if opened:
                self.gesture = {'start_db': self.windows_db, 'last_at': now, 'sounded': False, 'heard': None,
                                'moment': self._moment_now(now), 'source': source}
            self.gesture['last_at'] = now
            if heard_now:
                # R3: what the listener heard right after their last change while the music sounded decides the
                # gesture. A change made after it in silence just moves Windows, so it does not touch this record.
                self.gesture['sounded'] = True
                self.gesture['heard'] = {'net_db': db - self.gesture['start_db'], 'windows_db': db,
                                         'gain_db': self.gain_db, 'heard_db': db + self.gain_db}
            if self.pending is not None and self.pending['phase'] == 'await_page':
                # The listener comes first: an up step still waiting for the page is dropped, its gain stays lower.
                self.pending = None
                out.append(Log('cancel', {'why': 'listener'}))
        self.windows_db = db
        self.windows_pct = float(pct) if _finite(pct) else None
        self.muted = bool(muted)

    def _verdict(self, gesture) -> str | None:
        """R3: what a gesture says by its last change while the music sounded: 'raise', 'lower' or None (too small,
        or no sound at any moment of it; the owner 2026-12-29, #104)."""
        record = gesture['heard'] if gesture is not None else None
        if record is None:
            return None
        if record['net_db'] >= RAISE_DB:
            return 'raise'
        if record['net_db'] <= -LOWER_DB:
            return 'lower'
        return None

    def _gesture_level(self, gesture) -> float | None:
        """R3: the level once this gesture settles. A raise never lowers it (the owner 2026-12-30, #104)."""
        verdict, level = self._verdict(gesture), self.level_db
        if verdict == 'raise':
            heard = gesture['heard']['heard_db']
            return heard if level is None else max(level, heard)
        if verdict == 'lower':
            return gesture['heard']['heard_db']
        return level

    def _settle(self, now, out, why='quiet') -> None:
        """R3: a gesture with no change for SETTLE_MS is done (or ends with the lead); its record decides."""
        gesture = self.gesture
        if gesture is None or (why == 'quiet' and now - gesture['last_at'] < SETTLE_MS):
            return
        self.gesture = None
        level, verdict, record = self.level_db, self._verdict(gesture), gesture['heard']
        out.append(Log('settle', {'why': why, 'sounded': record is not None,
                                  'net_db': record['net_db'] if record else self.windows_db - gesture['start_db']}))
        if verdict == 'raise':
            out.append(Like('hand', gesture['moment'], record['net_db'], record['windows_db'], record['gain_db'],
                            record['heard_db']))
            self.raise_times.append(now)
            out.append(Log('like', {'source': 'hand', 'net_db': record['net_db']}))
        new = self._gesture_level(gesture)
        if new is not None:
            self.levels[self._key] = new
        if self.level_db != level:
            out.append(Log('level', {'from_db': level, 'to_db': self.level_db}))

    def _clamp(self, why, out) -> None:
        """R7: what is heard is at most the level, by the gain alone; while a gesture is open, at most the level it
        will set (R3), so a raise made while the music sounded is not taken back before it settles. Windows itself is
        left where it is."""
        if not self.lead or self.windows_db is None or self.gain_db is None:
            return
        ceiling = self._gesture_level(self.gesture)
        if ceiling is None:
            return
        gain = max(GAIN_FLOOR_DB, min(self.gain_db, ceiling - self.windows_db))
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
        # The endpoint's increment, or the larger step it was seen to take: each step is whole such steps, and none
        # is taken while the gain's room is smaller than one. Asked for less, an endpoint that rounds coarser than it
        # reports moves a whole step anyway, and beyond the gain's room that only makes the music quieter. A step
        # larger than MAX_INC_FOR_RETURN_DB would be heard, whether the endpoint reports it or was seen to take it.
        inc = max(self.inc_db, self.eff_inc_db)
        if not (self.lead and self.audible and self.routed) or inc > MAX_INC_FOR_RETURN_DB:
            return
        if self.gesture is not None or self.pending is not None or self.hold is not None or now < self.rest_until:
            return
        if self.readback is not None:
            return                       # a set still waits for its read-back
        if self.last_move_at is not None and now - self.last_move_at < MOVE_EVERY_MS:
            return
        off = self.windows_pct - WINDOWS_HOME
        if abs(off) <= HOME_BAND_PCT:
            return
        size = MOVE_STEP_DB * (1 + self.stuck)
        if inc > 0:
            size = max(size, inc)
        db = self.windows_db
        if off > 0:
            # Down: Windows first; set_result raises the gain by what Windows gave, so the gain's room to 0 dB caps it.
            want = self._snap(min(size, -self.gain_db), inc)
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
            want = self._snap(min(size, self.gain_db - GAIN_FLOOR_DB), inc)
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
                if self.audible and self.routed and self.readback is None:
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
        """R6: one hold step, at most every HOLD_EVERY_MS (none while a set waits for its read-back)."""
        if self.windows_db is None or self.windows_pct is None or self.windows_pct <= 0 or self.readback is not None:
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

    def _windows_for_tap(self) -> float:
        """Where Windows is for a tap's plan (R5). While a raise (an up step or a tap) waits for its read-back, Windows
        sits where that raise put it, not at the value read before it: planned from that older, lower value the tap
        would end above the level. A lowering that waits leaves the older value higher: that only makes a tap smaller.
        """
        action = self.readback
        if isinstance(action, SetWindows) and action.kind in ('step_up', 'tap'):
            return max(self.windows_db, action.target_db)
        return self.windows_db

    def _up_gain_before(self) -> float:
        """How far an up step may give its gain back: to where it was before the step. A step that a tap, a hold, the
        listener or a re-adopt cancelled while it waited for its read-back gives nothing back: its lower gain stays,
        as when it is cancelled waiting for the page."""
        pending = self.pending
        if pending is None or pending['kind'] != 'up':
            return self.gain_db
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

    def _snap(self, db: float, inc: float | None = None) -> float:
        """Down to whole endpoint increments, when the increment is known (the tiny slack absorbs float error)."""
        inc = self.inc_db if inc is None else inc
        if inc <= 0:
            return db
        return math.floor(db / inc + 1e-9) * inc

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
