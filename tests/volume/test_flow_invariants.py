"""Independent invariant tests for volume/flow.py, written from the flow contract alone (part of #280).

This file does not look at the implementation. It drives `volume.flow.Flow` the way the owner thread will: it performs
each input's actions in list order, calls `set_result` right after every Set, and feeds page reports. A fake Windows
endpoint does compare-and-set with several tapers and grids, and a fake page plays each published gain after a lag
(0, 50 or 400 ms, or never for a hung page). After every event the suite checks what the listener could hear:

- I1: the true heard level (true Windows dB + the gain the page really plays) never rises above the previous true
  heard, the listener's level, or true Windows + the published gain target within the last 3 s, except at an event
  the listener makes. The last term lets a lagging page catch up with a compensation (a down step lowers Windows
  first) and an up step give its gain back at its deadline. The owner's rule is that every automatic change is
  inaudible and the player is never louder than the listener's level (2026-12-04, dev/SPEC.md H3). I1b holds the
  flow's own heard target (windows_db + gain_db) to the same bound at every input that does not bring news of the
  listener.
- I2: the gain stays within [-40, 0] dB, and it is known exactly while the flow leads.
- I3: the listener's level changes only when a gesture the listener made settles with music sounded and a net change
  over its threshold (owner 2026-12-29 and 2026-12-30, #104), at the first look, at adopt, at a device change, and at
  a tap at the level (R5, the owner 2026-12-31, #354): its gain's part at key_up and its Windows part as far as it
  landed at its set's result raise the level to what it made heard; inside an open gesture the gesture sets at least
  that, until the listener changes Windows again in it. Every tap raises by a third of what is left up to the level,
  never past it, or all of it when that third is under TAP_MIN_DB, or at the level the same toward the system's top,
  as far as the gain's room to 0 dB and what Windows can take allow (tap_plans, checked at every key_up). A
  gesture opens or goes on only at a change the listener made (a hand on the Windows volume the flow has not read yet,
  by the rig's own record of the listener's moves; a compare-and-set the listener overtook; a held key), never at the
  read-back of the flow's own step or tap, even when the listener moved Windows before that read-back. The rig
  keeps its own record of each gesture's last change while the music sounded (the net change and what was heard right
  after it): that record decides the level, so a raise that goes on in silence counts only up to its last sounded
  change. A change of lead (follow, adopt while leading) or of device settles an open gesture at once by the same
  record, for the device it was made on. During an in-place page swap, between the lead entry and the new page's first
  report, nobody knows whether the music sounds: the rig keeps a change made then while not muted apart, the gesture
  must not settle at a tick meanwhile, and the report that ends the swap makes that change sounded if it says the
  music sounds, else (or with no report before the swap ends, or a change of lead or device first) it was made in
  silence (the eighth review of #282).
- I4: the flow moves Windows only while the music is audible and while it leads; a return step also needs no
  gesture, no hold and no other step pending. A held key (owner 2026-12-30) is the exception, and a tap may move
  Windows during a gesture, because the contract shifts the gesture's start by the tap's part.
- I5: an up step raises Windows only after the page reported that it plays the lowered gain, at least 150 ms before.
- I6: an action list holds at most one Set and one Publish, a tap publishes its gain before its Windows part, and a
  call that changes state() publishes.
- I7: while the music is not audible, every tick leaves heard at or under the level (the silence clamp), unless the
  -40 dB gain floor stops it; the same holds when the music starts sounding, at lead entry and after a device change.
  While a gesture is open, the level here is the one that gesture's record will set. While a failed read left Windows
  unknown, the same holds by the last Windows known at a failed read and a tick while the music is silent (not
  sounding, or muted), when it starts sounding and at lead entry; music that may sound is not clamped then. After an
  in-place page swap (follow(), then lead entry), until the new page's first report after it, the music may still
  sound: these clamps hold heard to the higher of the level and what was heard just before follow() (by the last
  Windows known), while no report since said the music stopped, a page reported within 15 s, and Windows is neither
  muted nor under 2% (the seventh review of #282); and to heard right after the last change of a gesture made during
  the swap, whose record also counts for the level the gesture will set at every clamp until the first report. With
  no lead entry 15 s after follow(), the swap ends whatever reports come while following. So the swap is never an
  audible drop. A re-adopt (adopt while leading) takes the lower of the flow's gain and the page's, and while the music
  may sound it lowers nothing more (heard just before it stays; during a swap it stays kept until the swap ends);
  while the music is known silent it clamps to the level (the eighth review of #282).
- A set may come back 'unknown' (it went through, its read-back failed). The rig then reads Windows again, at once or a
  little later; that reading is the set's read-back, and the flow makes no other Windows set until it arrives (a
  device change or follow() ends the wait too). A SetWindows's read-back re-baselines the flow: no gesture, no like,
  no level, and nothing learned about the endpoint. A raise's overshoot comes off the gain and what it did not give is
  not given back; the gain makes up a down step's lowering up to what it asked plus one rounding, never above what was
  heard before it. A hold step's read-back is the held key's lowering. Some endpoints here round coarser than they
  report (whole percent while reporting 0.03125 dB, 2% steps with no increment), so a read-back can lie well beyond
  any rounding the flow allows: it must still never be louder than planned.
- A read may fail (reading(None)): a COM error on the same device. The rig fails some ordinary reads by a counter, more
  often inside a gesture, and sends each failed read as unmuted, as #284's adapter does. A failed read knows nothing
  about mute, so the flow keeps the last mute state known (the seventh review of #282). A failed read is no change: an
  open gesture stays as it was (the fifth review of #282). The first finite reading after it clamps (R7) with the level
  an open gesture will set, or with heard as the flow planned it (with the gain from before that reading) when that is
  higher: the last Windows known, or the target of the flow's own set that went through unseen. It takes off only what
  rose while Windows was unknown (the sixth and seventh reviews of #282). With no last Windows known (follow() ended a
  set's wait), heard just before an in-place page swap stays there instead, while the swap holds and the music may sound
  (the ninth review of #282). With no gesture open it opens none. With one open, it is that gesture's next change when
  the flow made no set since (a plain failed read, or a hold step's failed re-read), and otherwise (the flow's own
  SetWindows went through unseen) the gesture's start moves by all that moved and nothing else of it changes. No gesture
  settles at a tick while Windows is unknown.
- The walks also swap the page in place: follow(), then a lead entry, sometimes while a failed read left Windows
  unknown, sometimes with a new page that plays louder, its first report before or after the lead entry; sometimes
  with a mute inside the swap, a hand on Windows or a re-adopt before the first report, or the lead entry 16 or 40 s
  after follow() while the page goes on reporting.
- A tap plans against the level an open gesture will set (by the rig's own record), and while a raise waits for its
  read-back, from where that raise put Windows (R5). While an up step waits for a page that has not said it plays the
  lower gain, it plans from the gain before that step. Its like is what it raised: the gain's part and the Windows part
  as far as it landed, recorded at once with no Windows part, else with the set's result ('moved': at most the part
  asked; 'failed', 'changed': nothing; 'unknown': at the read-back by what it shows, nothing when that read fails or
  follow() or device() ends the wait). Nothing raised in total: no like, no raise time, and `tap_said` says no_room (the
  eleventh review of #282). A tap that raises nothing changes nothing, a pending step included.
- Once a return step moved more than it asked, every step measures one endpoint step where it landed (one percent
  point). While Windows stays there, down steps are whole such steps, and no step is taken while it is over 1 dB, as
  for an endpoint that reports such an increment (R4).
- A level that follow() settled stays at the next lead entry when the store still holds that device's level from
  before the settle (R3).

The seeded random walks check only these invariants. The scenario tests pin the numbers the contract makes exact.

The cross-check of #282 ran this file against the implementation and settled each disagreement. Where the contract
let the music get louder, R1 won and the flow changed: an up step's or a tap's overshoot comes off the gain in full,
an up step raises Windows only while the music is audible, and an up step starts only once the page plays the
published gain. The step spacing counts every compare-and-set, and lead entry drops times from a clock that restarted
and moves a '' level to a known device. Where this file was stricter than the contract or modelled the world wrongly,
it changed instead, each time with a comment that says why.
"""

import collections
import copy
import math
import random
import unittest

from volume import flow
import volume.flow as flow_module

EPS = 0.01
TOL = 1e-6
WINDOW_MS = 3_000      # How far back the flow's own heard target may legitimately be restored (an up step's deadline).
NEG = float("-inf")


def finite(value):
    """A store value counts only when it is a real finite number (bools are left out on purpose)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def close(a, b, tol=TOL):
    return a is not None and b is not None and abs(a - b) <= tol


def tap_ups(heard, top):
    """R5 from the contract: how far a tap raises heard toward top: a third of the loudness left up to it, or all of it
    when that third is under TAP_MIN_DB (#354). Both when the third sits on TAP_MIN_DB within float noise."""
    r = 10 ** ((heard - top) / 20)
    third = min(top - heard, top + 20 * math.log10(r + (1 - r) / 3) - heard)
    if abs(third - TAP_MIN) < 1e-9:
        return [third, top - heard]
    return [top - heard if third < TAP_MIN else third]


def tap_plans(heard, level, gain, W, inc, no_windows):
    """R5 from the contract (the owner 2026-12-31, #354): the tap's candidate plans, (gain part, Windows part, over).
    More than TAP_MIN_DB under the level a third toward it, the Windows part snapped down; with less than TAP_MIN_DB
    raised that way (within TAP_MIN_DB of the level, or a plan the increments cut) a third toward the top, Windows at
    100% with the gain at 0 dB, the Windows part rounded up, never past 100% (over: the tap raises the level)."""
    def split(up, over, least=0.0, limit=0.0):
        to_gain = max(0.0, min(up, -gain))
        rest = up - to_gain
        if no_windows or rest <= EPS:
            return [(to_gain, 0.0)]
        room = TOP - W
        if over:
            opts = [min(math.ceil(rest / inc - 1e-9) * inc if inc > 0 else rest, room)]
            if inc > 0 and abs(rest / inc - round(rest / inc)) < 1e-6:
                opts.append(min(round(rest / inc) * inc, room))
        else:
            opts = snap_down(min(rest, room), inc)
            if least and inc > 0 and any(to_gain + o < least - EPS + 1e-6 for o in opts):
                # Cut below `least`: the fewest whole increments that make it, when the tap then raises at most limit
                # (the second review of #356).
                need = (least - to_gain) / inc
                for k in {math.ceil(need - 1e-9), math.ceil(need + 1e-9)}:
                    if k * inc <= min(limit - to_gain, room) + 1e-6 and to_gain + k * inc >= least - EPS - 1e-6:
                        if all(to_gain + o < least - EPS - 1e-6 for o in opts):
                            opts = []
                        opts.append(k * inc)
        return [(to_gain, o if o > EPS else 0.0) for o in opts]

    below = []
    # Within TAP_MIN_DB of the level counts as at it (the owner 2026-12-31, #354).
    if heard < level - TAP_MIN + 1e-6:
        for up in tap_ups(heard, level):
            below += split(up, False, least=TAP_MIN, limit=level - heard)
    if heard >= level - TAP_MIN - 1e-6:
        below.append((0.0, 0.0))
    plans = []
    for to_gain, to_windows in below:
        # A plan under the level that the endpoint's increments cut below TAP_MIN_DB goes over instead.
        if to_gain + to_windows > TAP_MIN - EPS - 1e-9:
            plans.append((to_gain, to_windows, False))
        if to_gain + to_windows < TAP_MIN - EPS + 1e-6:
            if heard < TOP - AT_LEVEL + 1e-6:
                plans += [(g, w, True) for up in tap_ups(heard, TOP) for g, w in split(up, True)]
            if heard >= TOP - AT_LEVEL - 1e-6:
                plans.append((0.0, 0.0, True))
    return plans


def snap_down(x, inc):
    """Returns the possible snapped values: two when x / inc sits on a grid line within float noise."""
    if inc <= 0:
        return [x]
    k = x / inc
    if abs(k - round(k)) < 1e-6:
        return sorted({math.floor(k) * inc, round(k) * inc, (round(k) - 1) * inc})
    return [math.floor(k) * inc]


# Tapers: a Windows scalar percent and its dB. The first is the generic log taper the task names; the second is a
# linear-in-dB endpoint with a -64 dB floor.

def log_db(pct):
    return -96.0 if pct <= 0 else max(-96.0, 34.32 * math.log10(pct / 100.0))


def log_pct(db):
    return 0.0 if db <= -96.0 else min(100.0, 100.0 * 10 ** (db / 34.32))


def lin_db(pct):
    return -64.0 + 0.64 * min(100.0, max(0.0, pct))


def lin_pct(db):
    return max(0.0, min(100.0, (db + 64.0) / 0.64))


TAPERS = {"log": (-96.0, log_db, log_pct), "linear": (-64.0, lin_db, lin_pct)}
# Quantize modes and the increment each endpoint reports: none (exact, increment unknown), whole percent (increment
# unknown), a 0.75 dB grid rounding to nearest, a 1.5 dB grid rounding up (too coarse for the return), and two that
# round coarser than they report (the third review of #282): whole percent rounding up while reporting 0.03125 dB, and
# 2% steps rounding to nearest with no increment.
QUANTS = {"none": 0.0, "pct": 0.0, "g075": 0.75, "g150up": 1.5, "pctlie": 0.03125, "pct2": 0.0}
# How each percent mode lands a set given in dB, and a set given in percent (a hold step).
PCT_DB = {"pct": round, "pctlie": lambda p: math.ceil(p - 1e-9), "pct2": lambda p: 2 * round(p / 2)}
PCT_PCT = {"pct": round, "pctlie": round, "pct2": lambda p: 2 * round(p / 2)}


class FakeEndpoint:
    """One Windows output device: a taper, a quantize mode, mute, and the contract's compare-and-set."""

    def __init__(self, device_id, taper="log", quant="none", pct=50.0):
        self.device_id = device_id
        self.taper = taper
        self.quant = quant
        self.min_db, self._to_db, self._to_pct = TAPERS[taper]
        self.muted = False
        self.fail_next = 0
        self.unknown_next = 0
        self.db = 0.0
        self.pct = 0.0
        self.land_pct(pct)

    @property
    def inc_db(self):
        return QUANTS[self.quant]

    def land_db(self, db):
        db = min(0.0, max(self.min_db, db))
        if self.quant in PCT_DB:
            self.pct = float(min(100, PCT_DB[self.quant](self._to_pct(db))))
            self.db = self._to_db(self.pct)
            return
        if self.quant == "g075":
            db = round(db / 0.75) * 0.75
        elif self.quant == "g150up":
            db = math.ceil(db / 1.5 - 1e-9) * 1.5
        if self.inc_db and db < self.min_db - 1e-9:
            db += self.inc_db
        self.db = min(0.0, db)
        self.pct = self._to_pct(self.db)

    def land_pct(self, pct):
        pct = min(100.0, max(0.0, pct))
        if self.quant in PCT_PCT:
            self.pct = float(PCT_PCT[self.quant](pct))
            self.db = self._to_db(self.pct)
        elif self.quant == "none":
            self.pct = pct
            self.db = self._to_db(pct)
        else:
            self.land_db(self._to_db(pct))

    def compare_and_set(self, basis_db, target_db=None, target_pct=None):
        if self.fail_next:
            self.fail_next -= 1
            return "failed", None, None
        if abs(self.db - basis_db) > EPS:
            return "changed", self.db, self.pct
        if target_pct is None:
            self.land_db(target_db)
        else:
            self.land_pct(target_pct)
        if self.unknown_next:
            # The set went through, the read-back failed (the adapter's honest result, step 3 of #280).
            self.unknown_next -= 1
            return "unknown", None, None
        return "moved", self.db, self.pct


class FakePage:
    """The active page: plays each published gain after lag_ms (None: never, a hung page) and reports what it plays."""

    def __init__(self, applied, lag_ms=0):
        self.applied = applied
        self.lag_ms = lag_ms
        self.queue = []            # (apply_at, gain) in publish order
        self.playing = False
        self.reporting = True      # False: the page has stopped reporting too (frozen)
        self.routed = True
        self.video = "v0"
        self.queue_id = 0
        self.pos0 = 0.0
        self.pos_at = 0
        self.store = None

    def publish(self, now, state):
        gain = state.get("gainDb")
        self.store = {"gainDb": gain, "ceilingDb": state.get("levelDb"), "levels": dict(state.get("levels") or {}),
                      "raiseTimes": list(state.get("raiseTimes") or []), "lastDrainAt": state.get("lastDrainAt"),
                      "windowsDb": state.get("windowsDb"), "deviceId": state.get("deviceId")}
        if gain is None or self.lag_ms is None:
            return
        self.queue.append((now + self.lag_ms, gain))

    def next_apply_at(self):
        return self.queue[0][0] if self.queue else None

    def apply_next(self, now):
        """Applies every gain due at the earliest due time; returns True when what it plays changed."""
        if not self.queue or self.queue[0][0] > now:
            return False
        at = self.queue[0][0]
        gain = None
        while self.queue and self.queue[0][0] == at:
            gain = self.queue.pop(0)[1]
        changed = gain != self.applied
        self.applied = gain
        return changed

    def pos(self, now):
        return self.pos0 + ((now - self.pos_at) / 1000.0 if self.playing else 0.0)

    def set_playing(self, now, playing):
        self.pos0 = self.pos(now)
        self.pos_at = now
        self.playing = playing

    def moment(self, now):
        return {"videoId": self.video, "queue_id": self.queue_id, "pos": round(self.pos(now), 3), "at": now,
                "playing": self.playing}


# The contract's constants, written out here so that a wrong value in the module fails test_constants instead of
# silently moving every expectation with it.
CONTRACT = {
    "WINDOWS_HOME": 50.0, "HOME_BAND_PCT": 1.0, "SILENT_PCT": 2.0, "GAIN_FLOOR_DB": -40.0, "GAIN_CEIL_DB": 0.0,
    "DRAIN_DB": 20 * math.log10(0.995), "DRAIN_MIN_MS": 10_000, "DRAIN_MAX_MS": 120_000, "RAISE_WINDOW_MS": 600_000,
    "SETTLE_MS": 4_000, "RAISE_DB": 0.5, "LOWER_DB": 0.05, "AT_LEVEL_DB": 0.05, "TAP_MIN_DB": 1.0, "TOP_DB": 0.0,
    "MOVE_STEP_DB": 0.5,
    "MOVE_EVERY_MS": 2_000, "MAX_STUCK": 5, "MAX_INC_FOR_RETURN_DB": 1.0, "ACK_MARGIN_MS": 150,
    "ACK_TIMEOUT_MS": 2_000, "REST_MS": 30_000, "HOLD_STEP_PCT": 2.0, "HOLD_EVERY_MS": 75, "HOLD_LEASE_MS": 150,
    "SOUNDING_STALE_MS": 15_000, "EPS_DB": 0.01,
}
HOME = CONTRACT["WINDOWS_HOME"]
BAND = CONTRACT["HOME_BAND_PCT"]
FLOOR = CONTRACT["GAIN_FLOOR_DB"]
DRAIN = CONTRACT["DRAIN_DB"]
SETTLE = CONTRACT["SETTLE_MS"]
RAISE = CONTRACT["RAISE_DB"]
LOWER = CONTRACT["LOWER_DB"]
AT_LEVEL = CONTRACT["AT_LEVEL_DB"]
TAP_MIN = CONTRACT["TAP_MIN_DB"]
TOP = CONTRACT["TOP_DB"]            # every fake endpoint's 100% is 0 dB, and the rig's device() says no top_db
MOVE_EVERY = CONTRACT["MOVE_EVERY_MS"]
ACK_MARGIN = CONTRACT["ACK_MARGIN_MS"]
HOLD_EVERY = CONTRACT["HOLD_EVERY_MS"]
LEASE = CONTRACT["HOLD_LEASE_MS"]
SAID = {"raised", "at_level", "silent", "no_level", "no_room", "windows_unknown", "forward"}


class Snap:
    """What the flow exposes at one moment, copied so that later calls cannot change it."""

    def __init__(self, f):
        self.lead = f.lead
        self.gain = f.gain_db
        self.applied = f.applied_db
        self.level = f.level_db
        self.levels = dict(f.levels)
        self.W = f.windows_db
        self.pct = f.windows_pct
        self.muted = f.muted
        self.sounding = f.sounding
        self.audible = f.audible
        self.heard = f.heard_db
        self.gesture = copy.deepcopy(f.gesture)
        self.pending = copy.deepcopy(f.pending)
        self.rest = f.rest_until
        self.inc = f.inc_db
        self.eff = f.eff_inc_db
        self.eff_at = f.eff_at_db
        self.routed = f.routed
        self.device = f.device_id
        self.raise_times = list(f.raise_times)
        self.last_drain_at = f.last_drain_at
        self.state = copy.deepcopy(f.state())

    @property
    def key(self):
        return self.device if self.device is not None else ""

    @property
    def pending_up(self):
        return bool(self.pending) and self.pending.get("kind") == "up"

    @property
    def eff_here(self):
        """R4: the learned endpoint step, while Windows is still where the step that measured it landed."""
        if self.eff_at is None or self.W is None or abs(self.W - self.eff_at) > EPS:
            return 0.0
        return self.eff


def gesture_levels(level, rec, tapped=None):
    """R3 from the contract: the levels a gesture may set when it settles, from its record (net change, heard) of its
    last change while the music sounded. Two candidates when the net sits on a threshold within float noise. tapped:
    what a tap inside the gesture put over the level; the gesture sets at least that (R5, #354). As a pair (tapped,
    later): later is what was heard after the listener's last change after the tap, None with none; one that left heard
    LOWER dB or more under the tap's level is a lowering and sets later (the second review of #356)."""
    options = _gesture_levels(level, rec)
    if tapped is None:
        return options
    tapped, later = tapped if isinstance(tapped, tuple) else (tapped, None)
    out = []
    if later is not None and later <= tapped - LOWER + 1e-6:
        out.append(later)
    if later is None or later > tapped - LOWER - 1e-6:
        out += [tapped if v is None else max(v, tapped) for v in options]
    return out


def _gesture_levels(level, rec):
    if rec is None:
        return [level]
    net, heard = rec
    raised = heard if level is None else max(level, heard)
    if abs(net - RAISE) < 1e-6:
        return [level, raised]
    if abs(net + LOWER) < 1e-6:
        return [level, heard]
    if net >= RAISE:
        return [raised]
    if net <= -LOWER:
        return [heard]
    return [level]


def rounding(action, db, pct, pre):
    """The read-back rule's one rounding of the endpoint, from the contract: its increment, or one percent point measured
    from the reading before the set and this one, or 1 dB with no percent to measure by."""
    if pre.inc > 0:
        return pre.inc
    if finite(pct) and pre.pct is not None and abs(pct - pre.pct) > 1e-6:
        return abs(db - action.basis_db) / abs(pct - pre.pct)
    return CONTRACT["MAX_INC_FOR_RETURN_DB"]


def ceiling(level, rec, tapped=None):
    """What the silence clamp holds heard to: the highest level the open gesture may set (None: no level yet)."""
    options = [v for v in gesture_levels(level, rec, tapped) if v is not None]
    return max(options) if options else None


def same(a, b):
    """Both unknown, or both known and equal within float noise."""
    return (a is None and b is None) or close(a, b, 1e-9)


def same_levels(a, b):
    return set(a) == set(b) and all(abs(a[k] - b[k]) <= 1e-9 for k in a)


def expected_levels(store, key):
    """adopt's levels written out from the contract: finite store.levels, then store.ceilingDb for a missing key.

    When the device is known already, a stored '' level (one kept before any device was known) moves to it first, as
    device() moves it. The contract's adopt text leaves this out; without it a worker that learned the device before
    the page's first report would leave the '' level behind for whatever new device came next (cross-check of #282).
    """
    out = {}
    if isinstance(store, dict):
        levels = store.get("levels")
        if isinstance(levels, dict):
            out = {k: float(v) for k, v in levels.items() if finite(v)}
        if key != "" and "" in out and key not in out:
            out[key] = out.pop("")
        ceiling = store.get("ceilingDb")
        if finite(ceiling) and key not in out:
            out[key] = float(ceiling)
    return out


class Rig:
    """Plays the owner thread around one Flow, a fake endpoint per device and a fake page, and checks every event."""

    def __init__(self, endpoints, active, page, now=0, name="rig"):
        self.name = name
        self.now = now
        self.eps = endpoints
        self.active = active
        self.page = page
        self.flow = flow.Flow(now)
        self.events = 0
        self.label = "start"
        self.seq = 0
        self.fhist = []
        self.thist = []
        self.timeline = []
        self.likes = []
        self.saids = []
        self.reports = []
        self.up_created = None
        self.last_step_at = None
        self.hold_repeat = {}
        self.current_hold = None
        self.last_hold_set = None
        self.other_db = None
        self.race = None
        self.listener = False
        self.learned = False
        self.g_rec = None          # the open gesture's last sounded change: (net dB, heard dB right after it)
        self.g_maybe = None        # its last change during a page swap, waiting for the first report (same shape)
        self.g_tap = None          # what a tap at the level inside it put over the level (#354)
        self.g_after = None        # 'heard' / 'maybe': the listener changed Windows after that tap (sounded / in a swap)
        self.unread_hand = False   # the listener moved Windows and the flow has not read it yet
        self.awaiting = None       # a set that came back 'unknown' and waits for its read-back
        self.cur_readback = None   # the set the current reading is the read-back of
        # A tap whose Windows part waits for its result: {'action', 'to_gain', 'to_windows', 'W', 'gain', 'at', 'last'}.
        self.tap_wait = None
        self.cur_tap = (False, None)   # whether the current call resolves that tap, and how far its Windows part rose
        self.follow_level = None   # (key, level before, level after) when follow() settled a gesture into a new level
        self.readback_delay = 0
        self.readbacks = 0         # read-backs taken at once; every third of them fails too
        self.reads = 0             # ordinary reads while leading; some of them fail first (see read)
        self.failing_reads = True  # a scenario that places its own failed reads turns the counter off
        # Since a failed read, or since follow() ended a set's wait: (the last Windows dB known, whether the flow's own
        # SetWindows went through unseen, its target, whether follow() ended that wait).
        self.gap = None
        self.swap = None           # heard just before follow() while the music may have sounded (an in-place swap)
        self.swap_at = now         # when follow() kept it: with no lead entry it holds 15 s
        self.last_report_at = now  # the last page report, for the swap's 15 s
        self.cur_gap = None        # the gap the current finite reading ends
        self.gap_tap = None        # a tap at the level whose read-back failed: the gap's first reading shows it (#354)
        self.cur_gap_tap = None
        self.late = False          # the current reading is an open gesture's next change after a failed read
        self.exempt = 0.0
        self.input_level = None
        self.next_tick = now + 250
        self.next_report = None
        self.next_sanity = now + 5_000
        self.scheduled = []
        self.order = 0
        self.stats = collections.Counter()
        self.prev_th = self.true_heard()
        self.prev_out = self.true_out()

    # ----- what the listener hears -----

    @property
    def ep(self):
        return self.eps.get(self.active) if self.active is not None else None

    def true_out(self):
        """The Windows dB of the output the page really plays on."""
        ep = self.ep
        if ep is None:
            return None
        return ep.db if self.page.routed or self.other_db is None else self.other_db

    def true_heard(self):
        out = self.true_out()
        return None if out is None or self.page.applied is None else out + self.page.applied

    def fmax(self, true=False):
        """The highest heard target within WINDOW_MS: the flow's own (I1b), or true Windows + gain target (I1)."""
        cut = self.now - WINDOW_MS
        if true:
            self.thist = [(t, v) for t, v in self.thist if t >= cut]
            return max((v for _, v in self.thist), default=NEG)
        self.fhist = [(t, v) for t, v in self.fhist if t >= cut]
        return max((v for _, v in self.fhist), default=NEG)

    @staticmethod
    def may_sound(muted, W, pct):
        """Windows lets the music be heard: not muted, and not known under 2%."""
        return not muted and (W is None or (pct is not None and pct >= 2.0))

    def planned_last(self):
        """Windows as the flow planned it while Windows is unknown: the target of the flow's own set that went through
        unseen, else the last Windows known (the tenth review of #282); None with no gap."""
        if self.gap is None:
            return None
        return self.gap[0] if self.gap[2] is None else self.gap[2]

    def swap_kept(self, muted, W, pct):
        """R7 during an in-place page swap, while the music may still sound: heard just before follow(), or heard right
        after the last change of a gesture made during the swap when that is higher; else None."""
        if self.swap is None or not self.may_sound(muted, W, pct):
            return None
        return self.swap if self.g_maybe is None else max(self.swap, self.g_maybe[1])

    def tap_floor(self, snap, maybe=True):
        """What a tap inside the open gesture put over the level (#354), while that gesture is open."""
        return self.tap_pair(maybe) if snap.gesture is not None else None

    def tap_pair(self, maybe):
        """(the tap's level, what was heard after the listener's last change after it), or None with no tap (#354);
        maybe: count a change during a page swap that waits for the first report."""
        if self.g_tap is None:
            return None
        later = None
        if self.g_after == "heard" and self.g_rec is not None:
            later = self.g_rec[1]
        elif self.g_after == "maybe" and maybe and self.g_maybe is not None:
            later = self.g_maybe[1]
        return self.g_tap, later

    def with_tap(self, exp):
        """The levels a settling gesture sets, from what its record alone sets, with a tap at the level in it (#354)."""
        return gesture_levels(exp, None, self.tap_pair(False))

    def clamp_rec(self, open_gesture):
        """The record the clamps judge an open gesture by: its last sounded change, or with none its last change during
        a page swap, which waits for the first report (the eighth review of #282)."""
        if not open_gesture:
            return None
        return self.g_rec if self.g_rec is not None else self.g_maybe

    def fail(self, inv, msg):
        tail = "; ".join(f"{t}ms {lab}: true {th if th is None else round(th, 3)} level "
                         f"{lv if lv is None else round(lv, 3)} gain {g if g is None else round(g, 3)}"
                         for t, lab, th, lv, g in self.timeline[-6:])
        raise AssertionError(f"{inv} [{self.name}, event {self.events} '{self.label}', t={self.now} ms]: {msg}"
                             f"\n  recent: {tail}")

    def observe(self, where, listener=False, overshoot=0.0):
        """I1: compares the true heard level with what the listener already heard, the level and the recent target.

        `overshoot` is how far the flow's own Windows raise just landed beyond what it asked: heard for the instant
        until the page plays the gain that takes it back, which no flow can prevent on an endpoint that hides its grid.
        """
        th = self.true_heard()
        f = self.flow
        out_now = self.true_out()
        if (listener or self.listener) and out_now is not None and self.prev_out is not None:
            # A change the listener makes to the output (a hand, a device switch, a tap's Windows part) moves what
            # every gain still queued in the page will sound like by the same amount, so the recent targets move with
            # it. Without this a tap's gain played 400 ms late, after the listener raised Windows or switched the
            # device, reads as an automatic rise (cross-check of #282). The flow's own moves never shift them.
            shift = out_now - self.prev_out
            if shift:
                self.thist = [(t, v + shift) for t, v in self.thist]
        self.prev_out = out_now
        if th is not None and self.prev_th is not None and not (listener or self.listener):
            level = self.input_level if self.input_level is not None else NEG
            recent = self.fmax(true=True)
            bound = max(self.prev_th, level, recent) + EPS + self.exempt + overshoot
            if th > bound + TOL:
                self.fail("I1", f"true heard {th:.3f} dB rose above {bound:.3f} dB ({where}); previous true heard "
                                f"{self.prev_th:.3f}, level {level}, recent target {recent:.3f}")
        self.prev_th = th
        target = f.heard_db if f.heard_db is not None else th
        if target is not None:
            self.fhist.append((self.now, target))
        out = self.true_out()
        target = out + f.gain_db if out is not None and f.gain_db is not None else th
        if target is not None:
            self.thist.append((self.now, target))
        self.timeline.append((self.now, where, th, f.level_db, f.gain_db))
        del self.timeline[:-400]

    # ----- calling the flow and performing its actions -----

    def top(self, label, name, *args, listener=False):
        """One input from outside the flow: counts as an event and gets the I1b check on the flow's own target."""
        f = self.flow
        self.events += 1
        self.label = label
        self.listener = listener
        self.exempt = 0.0
        self.learned = name == "reading" and args[0] is not None and (
            f.windows_db is None or abs(args[0] - f.windows_db) > EPS)
        self.input_level = f.level_db
        th0, f0 = self.true_heard(), f.heard_db
        if f0 is not None:
            self.fhist.append((self.now, f0))
        # What the flow itself could hear: its own Windows reading (maybe stale) with the gain the page plays.
        known = f.windows_db + self.page.applied if f.windows_db is not None and self.page.applied is not None else NEG
        bound0 = max(self.fmax(), th0 if th0 is not None else NEG, known,
                     self.input_level if self.input_level is not None else NEG)
        said = self.call(name, *args)
        f1 = f.heard_db
        if f1 is not None and bound0 > NEG and not (listener or self.learned):
            if f1 > bound0 + EPS + self.exempt + TOL:
                self.fail("I1b", f"{name} raised the flow's heard target to {f1:.3f} dB over {bound0:.3f} dB")
        self.observe(f"after {label}")
        self.listener = False
        self.exempt = 0.0
        return said

    def call(self, name, *args):
        f = self.flow
        self.seq += 1
        if name == "page":
            self.reports.append((self.seq, self.now, args[2]))
            del self.reports[:-60]
        pre = Snap(f)
        self.cur_tap = self.tap_resolution(name, args)
        self.cur_readback = None
        self.cur_gap, self.late = None, False
        self.cur_gap_tap = None
        if name == "reading":
            self.cur_readback, self.awaiting = self.awaiting, None
            if args[0] is None:
                tap = self.tap_wait
                if (pre.W is not None and tap is not None and tap["over"] and self.cur_readback is not None
                        and tap["action"] == self.cur_readback):
                    self.gap_tap = dict(tap)
                if pre.W is not None:
                    # A failed read: the last Windows known, and whether the flow's own SetWindows (not a held key's
                    # step, which is the listener's) went through with nobody reading where it landed, and its target.
                    own = isinstance(self.cur_readback, flow.SetWindows)
                    self.gap = (pre.W, own, self.cur_readback.target_db if own else None, False)
            else:
                self.cur_gap, self.gap = self.gap, None
                self.cur_gap_tap, self.gap_tap = self.gap_tap, None
                # R3: a failed read inside an open gesture with no own set since: all that moved is the listener's,
                # and the reading is that gesture's next change, judged against the last Windows known (the fifth
                # review of #282).
                self.late = (pre.W is None and pre.gesture is not None and self.cur_gap is not None
                             and not self.cur_gap[1])
        elif name in ("device", "follow"):
            # Both end the wait; after follow() Windows is unknown, so a read-back that comes later is a plain reading.
            waiting, self.awaiting = self.awaiting, None
            if name == "device":
                # A new baseline: the last Windows known was another endpoint's, or this one's before a re-acquire.
                self.gap = None
                self.gap_tap = None
                self.swap = None
            elif pre.lead:
                # R7: the page may swap itself in place while the music plays on. What was heard just before, as the
                # flow planned it, while the music may sound (the page sounds, or an earlier swap still holds; not
                # muted; Windows not under 2%), holds for the clamps until the new page's first report after the next
                # lead entry (the seventh review of #282). As planned (the tenth review of #282): while a SetWindows
                # waits for its read-back, by its target; while a failed read left Windows unknown after the flow's own
                # set went through unseen, by that set's target; and an up step still waiting for the page gives its
                # gain back first, since the old page may still play the gain from before it.
                if isinstance(waiting, flow.SetWindows):
                    W = waiting.target_db
                else:
                    W = pre.W if pre.W is not None else self.planned_last()
                gain = pre.gain
                if pre.pending_up and pre.pending.get("phase") == "await_page":
                    gain += pre.pending["want"]
                may = (pre.sounding or self.swap is not None) and self.may_sound(pre.muted, pre.W, pre.pct)
                self.swap = W + gain if may and W is not None else None
                self.swap_at = self.now
            if name == "follow" and waiting is not None and pre.W is not None:
                # follow() ends a set's wait as a failed re-read does: its move went through unseen (a held key's step
                # is the listener's own), so until the next reading the clamps use its target, and that reading keeps
                # heard as the flow planned it while the music may sound (the tenth review of #282).
                own = isinstance(waiting, flow.SetWindows)
                self.gap = (pre.W, own, waiting.target_db if own else None, True)
                # A tap at the level whose set this ends: the first known reading shows what landed (the second
                # review of #356: dropped here, the level stayed under what played).
                tap = self.tap_wait
                self.gap_tap = dict(tap) if tap is not None and tap["over"] and tap["action"] == waiting else None
        elif name == "tick" and self.swap is not None and (
                self.now - self.last_report_at >= 15_000 or (not pre.lead and self.now - self.swap_at >= 15_000)):
            # No page has reported for 15 s: the music counts as silent, so the swap no longer holds, and a change made
            # during it was made in silence. With no lead entry 15 s after follow() the swap ends too, whatever reports
            # came while following: the kept heard belongs to an in-place swap (the eighth review of #282).
            self.swap = None
            self.g_maybe = None
            if self.g_after == "maybe":
                self.g_after = None
        result = getattr(f, name)(*args)
        said = None
        if name == "key_up":
            if not (isinstance(result, tuple) and len(result) == 2):
                self.fail("API", "key_up must return (actions, said)")
            actions, said = result
            self.saids.append(said)
        else:
            actions = result
        if not isinstance(actions, list):
            self.fail("API", f"{name} must return a list of actions, got {type(actions).__name__}")
        post = Snap(f)
        self.check_call(name, args, pre, post, actions, said)
        if name == "page":
            self.last_report_at = self.now
            if pre.lead or not args[0]:
                # The first report after a lead entry ends a swap, and so does any report that the music is silent. A
                # change a gesture made during the swap counts as sounded only when that report says the music sounds.
                if self.g_maybe is not None and args[0] and post.gesture is not None:
                    self.g_rec = self.g_maybe
                if self.g_after == "maybe":
                    self.g_after = "heard" if args[0] and post.gesture is not None else None
                self.g_maybe = None
                self.swap = None
        for action in actions:
            if isinstance(action, flow.Publish):
                self.page.publish(self.now, f.state())
            elif isinstance(action, (flow.SetWindows, flow.SetWindowsPct)):
                self.do_set(name, action, post, said)
            elif isinstance(action, flow.Like):
                self.likes.append((self.now, action))
        return said

    def tap_resolution(self, name, args):
        """R5: whether this call settles the waiting tap's like, and how far its Windows part rose from the basis
        (None: nobody saw it land)."""
        tap = self.tap_wait
        if tap is None:
            return False, None
        action = tap["action"]
        if name == "set_result" and args[0] == action:
            if args[1] == "moved":
                return True, (args[2] - action.basis_db) if finite(args[2]) else None
            if args[1] in ("failed", "changed"):
                return True, 0.0
            return False, None                     # 'unknown': the read-back says
        if name == "reading" and self.awaiting == action:
            return True, (args[0] - action.basis_db) if finite(args[0]) else None
        if name in ("follow", "device") and self.awaiting == action:
            return True, None
        return False, None

    def check_tap_result(self, name, pre, post, actions):
        """R5: a tap's like comes with its set's result and counts only what landed (the eleventh review of #282)."""
        resolves, landed = self.cur_tap
        if not resolves:
            return
        tap, self.tap_wait = self.tap_wait, None
        part = 0.0 if landed is None else max(0.0, min(tap["to_windows"], landed))
        raised = tap["to_gain"] + part
        # A gesture that follow() or device() settles in the same call adds its own hand like and raise time.
        likes = [a for a in actions if isinstance(a, flow.Like) and a.source == "key"]
        hand = [a for a in actions if isinstance(a, flow.Like) and a.source != "key"]
        liked = len(likes) == 1
        if abs(raised - EPS) > 1e-9 and liked != (raised > EPS):
            self.fail("R5", f"a tap whose Windows part rose {part:.4f} of {tap['to_windows']:.4f} dB raised "
                            f"{raised:.4f} dB in total, yet {name} gave the key likes {likes}")
        added = collections.Counter(post.raise_times) - collections.Counter(pre.raise_times)
        removed = collections.Counter(pre.raise_times) - collections.Counter(post.raise_times)
        own = 1 if liked else 0
        if (removed or sum(added.values()) != own + len(hand) or added[tap["at"]] < own
                or (not hand and added[tap["at"]] != own)):
            self.fail("R5", f"a tap's like ({liked}) must add its own raise time {tap['at']} and nothing else but "
                            f"the {len(hand)} hand likes' own: {pre.raise_times} -> {post.raise_times}")
        if liked:
            like = likes[0]
            W = tap["W"] + part
            if not (like.source == "key" and close(like.net_db, raised, 1e-6) and close(like.windows_db, W, 1e-6)
                    and close(like.gain_db, tap["gain"], 1e-6) and close(like.heard_db, W + tap["gain"], 1e-6)):
                self.fail("R5", f"a tap's like must be of what landed, {raised:.4f} dB (its Windows part "
                                f"{part:.4f} of {tap['to_windows']:.4f}), at {W:.4f} dB with the gain "
                                f"{tap['gain']:.4f}: got {like}")
        elif likes:
            self.fail("R5", f"a tap that raised {raised:.4f} dB in total gave the likes {likes}")
        self.check_tap_level(tap, part, pre, post)
        if tap["last"] and self.flow.tap_said != ("raised" if liked else "no_room"):
            self.fail("R5", f"a tap whose like is {liked} must say {'raised' if liked else 'no_room'} at last, "
                            f"tap_said is {self.flow.tap_said!r}")

    def check_tap_level(self, tap, part, pre, post):
        """R5 (#354): a tap at the level raises it by the Windows part that landed, to what it made heard: the
        gesture's level while one is open and made no change after the tap, else the stored level. Nothing else."""
        exp = [dict(pre.levels)]
        heard = tap["W"] + part + tap["gain"]
        if tap["over"] and part > EPS:
            # The flow judges by the gesture as it was before this call (a reading may open or extend one after).
            if pre.gesture is not None:
                if pre.gesture["last_at"] <= tap["at"]:
                    cur = ceiling(pre.level, self.g_rec, self.tap_pair(False))
                    if cur is None or heard > cur + EPS:
                        self.g_tap, self.g_after = heard, None
            elif pre.level is None or heard > pre.level + EPS - 1e-9:
                over = dict(pre.levels)
                over[pre.key] = heard
                if not pre.lead and same_levels(over, post.levels) and not same_levels(pre.levels, post.levels):
                    # While following: the next lead entry keeps it as a level follow() settled (#356).
                    prev = self.follow_level
                    was = prev[1] if prev is not None and prev[0] == pre.key else pre.level
                    self.follow_level = (pre.key, was, heard)
                exp = [over] + (exp if pre.level is not None and abs(heard - pre.level - EPS) < 1e-6 else [])
        if not any(same_levels(e, post.levels) for e in exp):
            self.fail("R5", f"a tap whose Windows part landed {part:.4f} dB (over: {tap['over']}) changed the levels "
                            f"{pre.levels} -> {post.levels}, expected one of {exp}")

    def do_set(self, origin, action, post, said):
        self.check_set(origin, action, post, said)
        ep = self.ep
        if self.race is not None:
            ep.land_pct(ep.pct + self.race)
            self.race = None
            self.unread_hand = True
            self.observe("the listener moves between decide and set", listener=True)
        overshoot = 0.0
        if isinstance(action, flow.SetWindowsPct):
            outcome, adb, apct = ep.compare_and_set(action.basis_db, target_pct=action.target_pct)
            if outcome == "moved":
                self.last_hold_set = (self.current_hold, self.now)
        else:
            outcome, adb, apct = ep.compare_and_set(action.basis_db, target_db=action.target_db)
            if action.kind in ("step_down", "step_up"):
                self.last_step_at = self.now
            if outcome in ("moved", "unknown") and action.kind in ("step_up", "tap"):
                # An own raise beyond what was asked comes off the gain, all of it: the contract's cap of
                # want + max(inc, EPS) booked the rest as the listener's change, which on a whole-percent endpoint
                # with an unknown increment made the music louder with nobody touching it. The cross-check of #282
                # chose R1 over the cap. I1 allows only what the -40 dB floor leaves the gain unable to absorb.
                want = action.target_db - action.basis_db
                excess = (ep.db - action.basis_db) - want
                room = self.flow.gain_db - FLOOR
                if excess > 0:
                    overshoot = excess
                if excess > EPS and excess > room:
                    self.exempt += excess - room
        self.stats[(action.kind, outcome)] += 1
        if outcome == "changed":
            self.learned = True
        self.observe(f"set {action.kind} {outcome}", overshoot=overshoot)
        self.call("set_result", action, outcome, adb, apct, self.now)
        if outcome == "unknown":
            # The owner reads Windows again; that reading is the set's read-back.
            self.awaiting = action
            if self.readback_delay:
                self.schedule(self.now + self.readback_delay, "read")
                return
            self.readbacks += 1
            if self.readbacks % 3 == 0:
                # The owner's read-back fails too: the wait ends with Windows unknown, and the next read is a new
                # baseline that clamps (R7; the fourth review of #282). GetMute fails with it, so #284's adapter sends
                # the failed read as unmuted.
                self.call("reading", None, None, False, self.now)
                self.schedule(self.now + 250, "read")
            else:
                self.call("reading", ep.db, ep.pct, ep.muted, self.now)
                self.observe("the read-back after 'unknown'", overshoot=overshoot)

    # ----- checks on every call -----

    def check_call(self, name, args, pre, post, actions, said):
        self.check_actions(name, pre, post, actions, said)
        self.check_gain(post)
        # A tap at the level raises it by what really rose: at key_up by its gain's part, and at its set's result by
        # the Windows part that landed (R5, #354; check_key_up and check_tap_result judge those).
        leveling = ((self.cur_tap[0] and self.tap_wait is not None and self.tap_wait["over"])
                    or self.cur_gap_tap is not None)
        if (name not in ("tick", "adopt", "device", "follow", "key_up") and not leveling
                and not same_levels(pre.levels, post.levels)):
            self.fail("I3", f"{name} changed the levels {pre.levels} -> {post.levels}")
        if name not in ("tick", "adopt", "follow", "device") and any(
                isinstance(a, flow.Like) and a.source == "hand" for a in actions):
            self.fail("I3", f"a hand like outside a settle (from {name})")
        if post.gesture is not None and not post.lead:
            self.fail("I3", f"a gesture is open in follow mode after {name}")
        self.check_gesture_origin(name, args, pre, post)
        self.check_tap_result(name, pre, post, actions)
        if self.cur_gap_tap is not None:
            # R5 (#354): the first known reading after a tap at the level whose read-back failed raises the level by
            # what it shows of the tap's Windows part.
            tap = self.cur_gap_tap
            part = max(0.0, min(tap["to_windows"], args[0] - tap["action"].basis_db))
            self.check_tap_level(tap, part, pre, post)
        check = getattr(self, "check_" + name, None)
        if check is not None:
            check(args, pre, post, actions, said)
        self.track_pending(name, pre, post)
        self.track_gesture(name, args, pre, post)
        if name == "reading" and args[0] is not None and pre.W is None:
            self.check_known_again_clamp(args[0], pre, post)
        self.check_silent_raise(name, args, pre, post)
        if name == "reading" or (name == "set_result" and args[1] == "changed"):
            self.unread_hand = False

    def listener_change(self, name, args):
        """Whether this call brings a change of Windows the listener made."""
        if name == "reading":
            if args[0] is None:
                return False
            if self.cur_readback is not None:
                # A hold step's read-back is the held key's lowering (R6). An own SetWindows's read-back is never the
                # listener's, even when they moved Windows before it: the read-back rule's accepted cost.
                return self.cur_readback.kind == "hold"
            if self.late:
                return True
            # Judged by the rig's own record of the listener's moves, not by any formula of the flow's.
            return self.unread_hand
        if name == "set_result":
            return args[1] == "changed" or (args[1] == "moved" and args[0].kind == "hold")
        return False

    def check_gesture_origin(self, name, args, pre, post):
        """I3: a gesture opens or goes on only at a change the listener made, never at the flow's own read-back."""
        if post.gesture is None:
            return
        grew = pre.gesture is None or post.gesture["last_at"] != pre.gesture["last_at"]
        if grew and not self.listener_change(name, args):
            self.fail("I3", f"a gesture the listener did not make ({name} {args[:2]})")

    def check_unchanged_gesture(self, action, pre, post):
        """I3: the flow's own move neither opens nor extends a gesture; a tap's moves its start with it. What a tap at
        the level raises the gesture's level to (tap_level, #354) is judged in check_key_up and check_tap_result."""
        if pre.gesture is None and post.gesture is not None:
            self.fail("I3", f"an own {action.kind} opened a gesture")
        if pre.gesture is not None and (post.gesture is None or any(
                pre.gesture.get(k) != post.gesture.get(k) for k in pre.gesture if k not in ("start_db", "tap_level", "tap_after"))):
            self.fail("I3", f"an own {action.kind} changed the open gesture")

    def check_readback(self, action, db, pct, pre, post):
        """The read-back of an own SetWindows re-baselines the flow (the read-back rule of #282): no gesture, no level,
        nothing learned, and heard no higher than the flow planned, whatever the listener did before it."""
        self.check_unchanged_gesture(action, pre, post)
        if not close(post.W, db, 1e-9):
            self.fail("R4", f"an own {action.kind} read back at {db}, yet windows_db is {post.W}")
        if post.eff != pre.eff or post.eff_at != pre.eff_at:
            self.fail("R4", f"a read-back taught the endpoint's step: {pre.eff} -> {post.eff}")
        if action.kind == "step_down":
            want, gave = action.basis_db - action.target_db, action.basis_db - db
            exp = min(0.0, max(FLOOR, pre.gain + min(gave, want + rounding(action, db, pct, pre))))
            if not close(post.gain, exp, 1e-6):
                self.fail("R4", f"a down step read back {gave:.4f} dB lower (asked {want:.4f}) must set the gain to "
                                f"{exp:.4f}, got {post.gain}")
            if post.heard > pre.W + pre.gain + EPS and post.gain > FLOOR + 1e-9:
                self.fail("R1", f"a down step's read-back left heard {post.heard:.4f} dB over what was heard before "
                                f"it, {pre.W + pre.gain:.4f}")
            return
        # A raise: all beyond the target comes off the gain, and what it did not give is not given back.
        excess = (db - action.basis_db) - (action.target_db - action.basis_db)
        options = []
        if excess >= EPS - 1e-9:
            options.append(max(FLOOR, pre.gain - excess))
        if excess <= EPS + 1e-9:
            options.append(pre.gain)
        if not any(close(post.gain, g, 1e-6) for g in options):
            self.fail("R1", f"a {action.kind} read back {excess:+.4f} dB beyond its target must leave the gain at one "
                            f"of {options}, got {post.gain}")
        planned = action.target_db + pre.gain
        if post.heard > planned + EPS + TOL and post.gain > FLOOR + 1e-9:
            self.fail("R1", f"a {action.kind}'s read-back left heard {post.heard:.4f} dB over the planned {planned:.4f}")
        if action.kind == "step_up" and post.pending is not None:
            self.fail("R4", f"an up step's read-back left a pending step {post.pending}")

    def check_own_landing(self, action, after_db, pre, post, after_pct=None):
        """R1, R4: where the flow's own set landed by a 'moved' result."""
        self.check_unchanged_gesture(action, pre, post)
        if not close(post.W, after_db, 1e-9):
            self.fail("R4", f"an own {action.kind} landed at {after_db}, yet windows_db is {post.W}")
        if action.kind == "step_down":
            # R4 down: the gain makes up all Windows gave, rounding included, up to 0 dB; a rise comes off it (R1).
            exp = min(0.0, max(FLOOR, pre.gain + (action.basis_db - after_db)))
            if not close(post.gain, exp, 1e-6):
                self.fail("R4", f"a down step that gave {action.basis_db - after_db:.4f} dB must set the gain to "
                                f"{exp:.4f}, got {post.gain}")
        if action.kind in ("step_up", "tap"):
            # R1: an own raise lands where it was planned. Whatever Windows gave beyond what was asked comes off the
            # gain, down to the -40 dB floor, so the flow's own heard target ends no higher than planned.
            planned = action.target_db + pre.gain
            unabsorbed = max(0.0, (after_db - action.target_db) - (pre.gain - FLOOR))
            own_heard = after_db + post.gain
            if post.gain is not None and own_heard > planned + EPS + unabsorbed + TOL:
                self.fail("R1", f"a {action.kind} that landed at {after_db:.4f} dB (asked {action.target_db:.4f}) left "
                                f"heard at {own_heard:.4f} dB, over the planned {planned:.4f} dB")
        if action.kind in ("step_down", "step_up"):
            # R4: once a step moved more than it asked, every step measures one endpoint step (one percent point)
            # where it landed; a step that the endpoint did not move, or one with no percent, measures nothing.
            sign = -1.0 if action.kind == "step_down" else 1.0
            want, gave = sign * (action.target_db - action.basis_db), sign * (after_db - action.basis_db)
            point = None
            if finite(after_pct) and pre.pct is not None and abs(after_pct - pre.pct) > 1e-6:
                point = abs(after_db - action.basis_db) / abs(after_pct - pre.pct)
            kept = (pre.eff, pre.eff_at)
            learned = (point, after_db)
            if pre.eff_here > 0 or gave > want + EPS + 1e-9:
                options = [learned if point is not None else kept]
            elif gave > want + EPS - 1e-9:
                options = [learned if point is not None else kept, kept]
            else:
                options = [kept]
            if not any(close(post.eff, e, 1e-9) and same(post.eff_at, at) for e, at in options):
                self.fail("R4", f"a {action.kind} that gave {gave:.4f} dB of {want:.4f} must leave the learned step at "
                                f"one of {options}, got {(post.eff, post.eff_at)}")

    def track_gesture(self, name, args, pre, post):
        """Keeps the rig's own record of the open gesture's last change while the music sounded."""
        if post.gesture is not None and post.gesture["heard"] is not None and post.gesture["maybe"] is not None:
            self.fail("R3", "a gesture holds a sounded change and one waiting for a page swap's first report at once")
        if post.gesture is None or not post.lead:
            self.g_rec = self.g_maybe = self.g_tap = self.g_after = None
            return
        if pre.gesture is None:
            self.g_rec = self.g_maybe = self.g_tap = self.g_after = None
        base = pre.W if pre.W is not None else (self.cur_gap[0] if self.late else None)
        if not self.listener_change(name, args) or base is None or post.W is None or abs(post.W - base) <= EPS:
            return
        muted = args[2] if name == "reading" else pre.muted
        # After a failed read the clamp comes after the gesture took the change, so heard is from before it.
        rec = (post.W - post.gesture["start_db"], post.W + pre.gain if self.late else post.heard)
        if pre.sounding and not muted:
            self.g_rec = rec
            if self.g_tap is not None:
                self.g_after = "heard"          # judged from the tap's level (#354, the second review of #356)
        elif not muted and self.swap is not None:
            # During an in-place page swap, before the new page's first report, nobody knows whether the music sounds:
            # the change waits for that report (the eighth review of #282).
            self.g_maybe = rec
            if self.g_tap is not None and self.g_after != "heard":
                self.g_after = "maybe"

    def check_early_settle(self, name, pre, post, actions):
        """R3: a change of lead settles an open gesture at once by its record."""
        if not self.check_settle_likes(name, pre, actions):
            return
        options = gesture_levels(pre.level, self.g_rec, self.tap_pair(False))
        got = post.levels.get(pre.key)
        if not any((o is None and got is None) or (o is not None and close(got, o, 1e-9)) for o in options):
            self.fail("I3", f"{name} settled the open gesture to the level {got}, expected one of {options}")

    def check_settle_likes(self, name, pre, actions):
        """R3: an input that ends an open gesture at once (follow, adopt, device) gives a hand like exactly when the
        record is a raise. Returns whether a gesture was open to settle."""
        hand = [a for a in actions if isinstance(a, flow.Like) and a.source == "hand"]
        if pre.gesture is None or not pre.lead:
            if hand:
                self.fail("I3", f"a hand like from {name} with no gesture open")
            return False
        rec = self.g_rec
        raised = rec is not None and rec[0] >= RAISE - 1e-6
        if (len(hand) == 1) != raised and not (rec is not None and abs(rec[0] - RAISE) < 1e-6):
            self.fail("I3", f"{name} settled a gesture with record {rec}: hand likes {hand}")
        return True

    def check_actions(self, name, pre, post, actions, said):
        """I6: one Set and one Publish per list, a tap's Publish first, and every change of state() published."""
        kinds = (flow.SetWindows, flow.SetWindowsPct, flow.Publish, flow.Like, flow.Log)
        for a in actions:
            if not isinstance(a, kinds):
                self.fail("I6", f"{name} returned an unknown action {a!r}")
        sets = [i for i, a in enumerate(actions) if isinstance(a, (flow.SetWindows, flow.SetWindowsPct))]
        pubs = [i for i, a in enumerate(actions) if isinstance(a, flow.Publish)]
        if len(sets) > 1:
            self.fail("I6", f"{name} returned {len(sets)} Sets in one list")
        if len(pubs) > 1:
            self.fail("I6", f"{name} returned {len(pubs)} Publishes in one list")
        if name == "key_up" and sets and (not pubs or pubs[0] > sets[0]):
            self.fail("I6", "a tap must publish its gain before its SetWindows")
        if pre.state != post.state and not pubs:
            changed = sorted(k for k in post.state if pre.state.get(k) != post.state.get(k))
            self.fail("I6", f"{name} changed state() {changed} without a Publish")
        likes = [a for a in actions if isinstance(a, flow.Like)]
        # A key like comes from a tap with no Windows part, or with the result of a tap's set (the eleventh review).
        if any(a.source == "key" for a in likes) and (name != "key_up" or said != "raised" or sets) and not (
                self.cur_tap[0]):
            self.fail("I6", f"a key like from {name} (said {said})")

    def check_gain(self, post):
        """I2: the gain is known exactly while leading and stays within [-40, 0]."""
        if post.lead != (post.gain is not None):
            self.fail("I2", f"lead {post.lead} but gain {post.gain}")
        if post.gain is not None and not (FLOOR - 1e-9 <= post.gain <= 1e-9):
            self.fail("I2", f"gain {post.gain:.4f} dB is outside [-40, 0]")
        if post.gain is not None and post.W is not None and not close(post.heard, post.W + post.gain, 1e-9):
            self.fail("I2", f"heard_db {post.heard} is not windows_db + gain_db")
        if post.audible and not (post.sounding and not post.muted and post.pct is not None and post.pct >= 2.0):
            self.fail("I4", "audible while not sounding, muted or under 2%")
        if post.sounding and not post.lead:
            self.fail("I4", "sounding in follow mode")

    def check_tick(self, args, pre, post, actions, said):
        """I3 at a settle or a first look, and I7 the silence clamp."""
        key = pre.key
        if not same_levels({k: v for k, v in pre.levels.items() if k != key},
                           {k: v for k, v in post.levels.items() if k != key}):
            self.fail("I3", "a tick changed another device's level")
        hand = [a for a in actions if isinstance(a, flow.Like) and a.source == "hand"]
        g = pre.gesture
        # No settle while a failed read left Windows unknown: the listener may be moving Windows unseen, and the
        # first known reading is the gesture's next change (the sixth review of #282).
        # Nor while a change made during an in-place page swap waits for the new page's first report (the eighth review
        # of #282): that report says whether it sounded.
        due = g is not None and self.now - g["last_at"] >= SETTLE and pre.W is not None and self.g_maybe is None
        if g is not None and pre.W is None and post.gesture is None:
            self.fail("I3", "a gesture settled at a tick while Windows is unknown")
        if g is not None and self.g_maybe is not None and post.gesture is None:
            self.fail("I3", "a gesture settled at a tick while its change during a page swap waits for its first "
                            "report")
        restore = pre.pending.get("want", 0.0) if pre.pending_up and post.pending is None else 0.0
        if pre.W is not None and pre.gain is not None and post.gain is not None:
            lo, hi = pre.W + post.gain - TOL, pre.W + pre.gain + max(restore or 0.0, 0.0) + TOL
        else:
            lo, hi = NEG, float("inf")
        old, new = pre.level, post.level
        changed = (old is None) != (new is None) or (old is not None and abs(old - new) > 1e-9)
        settled_over = False
        if not due:
            if hand:
                self.fail("I3", "a hand like without a settled gesture")
            if g is not None and post.gesture is None:
                self.fail("I3", "a gesture vanished at a tick before it settled")
        else:
            if post.gesture is not None:
                self.fail("I3", f"a gesture {SETTLE} ms after its last change did not settle")
            rec = self.g_rec
            if bool(g["sounded"]) != (rec is not None):
                self.fail("I3", f"the gesture says sounded {g['sounded']}, but the rig recorded {rec}")
            # The record of its last change while the music sounded decides, not Windows at the settle: a raise that
            # went on in silence counts only up to that change, and what was heard then is the level.
            net, heard = rec if rec is not None else (0.0, None)
            # R5 (#354): a tap at the level inside the gesture: the gesture sets at least that, unless a change of the
            # listener's after it left heard LOWER dB under it (with_tap).
            tapped = self.g_tap
            # On a threshold within float noise either reading is the contract's: a like is checked like any other.
            near_raise = rec is not None and abs(net - RAISE) < 1e-6
            if rec is not None and (net >= RAISE + 1e-6 or (near_raise and hand)):
                if len(hand) != 1 or not close(hand[0].net_db, net, 1e-6) or not close(hand[0].heard_db, heard, 1e-6):
                    self.fail("I3", f"a sounded net raise of {net:.3f} dB heard at {heard:.3f} dB must give one hand "
                                    f"like, got {hand}")
                exp = self.with_tap(heard if old is None else max(old, heard))
                if new is None or not any(close(new, e, 1e-9) for e in exp):
                    self.fail("I3", f"after a raise the level is max(old {old}, heard {heard:.3f}, tap {tapped}), "
                                    f"got {new}")
                if self.now not in post.raise_times:
                    self.fail("I3", "a settled hand raise is not in raise_times")
                settled_over = True
            elif hand:
                self.fail("I3", f"a hand like for a gesture with record {rec}")
            elif rec is not None and net <= -LOWER - 1e-6:
                exp = self.with_tap(heard)
                if new is None or not any(close(new, e, 1e-9) for e in exp):
                    self.fail("I3", f"after a lowering the level is what was heard, {heard:.3f} (or a tap after it, "
                                    f"{tapped}), got {new}")
                settled_over = True
            elif near_raise or (rec is not None and abs(net + LOWER) < 1e-6):
                settled_over = True
            elif tapped is not None:
                # No change over a threshold, but a tap at the level raised it inside the gesture (#354).
                exp = self.with_tap(old)
                if new is None or not any(close(new, e, 1e-9) for e in exp):
                    self.fail("I3", f"a gesture with a tap at the level in it sets max(old {old}, tap {tapped}), "
                                    f"got {new}")
                settled_over = True
        if not settled_over:
            if changed and old is not None:
                self.fail("I3", f"the level moved {old} -> {new} at a tick without a settle over its threshold")
            if old is None and new is not None:
                if not (post.lead and post.audible) or not (lo - TOL <= new <= hi + TOL):
                    self.fail("I3", f"a first look set the level to {new} (audible {post.audible}, heard in "
                                    f"[{lo:.3f}, {hi:.3f}])")
            if (old is None and new is None and post.lead and post.audible and post.gesture is None
                    and post.W is not None):
                self.fail("I3", "first look missed: leading, audible, no level and no gesture")
        # The silence clamp holds heard to the level, and while a gesture is open to the level it will set. While a
        # failed read left Windows unknown it clamps with the last Windows known, but only while the flow knows the
        # music is silent (not sounding, or muted): music that may sound is not clamped (the sixth review of #282).
        # During an in-place page swap, while the music may sound, heard just before follow() stays.
        ceil = ceiling(post.level, self.clamp_rec(post.gesture is not None), self.tap_floor(post))
        swap = self.swap_kept(post.muted, post.W, post.pct)
        W = post.W
        if W is None and self.gap is not None and (not post.sounding or post.muted):
            W = self.planned_last()
        if post.lead and not post.audible and ceil is not None and W is not None:
            cap = max(ceil, W + FLOOR, swap if swap is not None else NEG) + EPS
            if W + post.gain > cap + TOL:
                known = post.W is not None
                self.fail("I7", f"not audible, yet heard {W + post.gain:.3f} dB (Windows {W:.3f}, known {known}) is "
                                f"over the level {ceil:.3f}")
        if pre.lead and post.lead and not pre.audible and not post.audible and pre.gain is not None:
            # In silence only the clamp moves the gain (and an up step's deadline gives its gain back): no drain and
            # no return step (R2, R4).
            options = [pre.gain] + ([min(0.0, pre.gain + restore)] if restore else [])
            if ceil is not None and W is not None:
                ceils = [v for v in gesture_levels(post.level, self.clamp_rec(post.gesture is not None), self.tap_floor(post))
                         if v is not None] or [ceil]
                if swap is not None:
                    ceils = [max(c, swap) for c in ceils]
                options = [max(FLOOR, min(g, c - W)) for g in options for c in ceils]
            if not any(close(post.gain, g, 1e-6) for g in options):
                self.fail("R2", f"the gain moved {pre.gain:.4f} -> {post.gain:.4f} at a silent tick (expected one of "
                                f"{[round(g, 4) for g in options]})")

    def check_page(self, args, pre, post, actions, said):
        ceil = ceiling(pre.level, self.clamp_rec(pre.gesture is not None), self.tap_floor(pre))
        # The first report after an in-place page swap's lead entry: the music may have played on, so heard just
        # before follow() stays while it may sound (the seventh review of #282).
        swap = self.swap_kept(pre.muted, pre.W, pre.pct)
        swap = swap if swap is not None else NEG
        if pre.lead and not pre.sounding and post.sounding and ceil is not None and post.W is not None:
            cap = max(ceil, post.W + FLOOR, swap) + EPS
            if post.heard > cap + TOL:
                self.fail("I7", f"the music started sounding at {post.heard:.3f} dB over the level {ceil:.3f}")
        if pre.lead and not pre.sounding and post.sounding and ceil is not None and post.W is None and self.gap:
            # While a failed read left Windows unknown, the music must not start over the level by the last Windows
            # known: a raise the flow saw in silence, then a failed read before the next tick, once let it start up
            # to 34.6 dB over the level (the sixth review of #282).
            last = self.planned_last()
            cap = max(ceil, last + FLOOR, swap) + EPS
            if last + post.gain > cap + TOL:
                self.fail("I7", f"the music started sounding while Windows is unknown at {last + post.gain:.3f} dB "
                                f"by the last Windows known {last:.3f}, over the level {ceil:.3f}")

    def check_reading(self, args, pre, post, actions, said):
        db = args[0]
        if db is None:
            if post.W is not None or post.pending is not None:
                self.fail("I3", "an unknown reading must clear Windows and the pending step")
            if post.gesture != pre.gesture:
                # A failed read is no change: dropping the gesture let the next reading's clamp take back what the
                # listener set while the music sounded (the fifth review of #282).
                self.fail("I3", f"a failed read changed the open gesture {pre.gesture} -> {post.gesture}")
            # A failed read knows nothing about mute: it keeps the last mute state known, and its own can only add
            # a mute (#284's adapter sends False). Taken as an unmute, a raise seen while muted sounded 6 dB over the
            # level after the unmute (the seventh review of #282).
            muted = pre.muted or bool(args[2])
            if post.muted != muted:
                self.fail("I3", f"a failed read (muted {args[2]}) after muted {pre.muted} left muted {post.muted}")
            # R7: while the music is silent, the silence clamp comes at once with the last Windows known, before it is
            # forgotten; music that may sound is never clamped here (the sixth review of #282). Once Windows is
            # unknown already, "silent" is what the flow knows: not sounding, or muted.
            # At the failed read itself, Windows is still the reading before it; once unknown, as the flow planned it.
            last = pre.W if pre.W is not None else self.planned_last()
            if pre.W is not None:
                silent = not (pre.sounding and not muted and pre.pct is not None and pre.pct >= 2.0)
            else:
                silent = not pre.sounding or muted
            options = [pre.gain]
            ceils = [v for v in gesture_levels(pre.level, self.clamp_rec(pre.gesture is not None), self.tap_floor(pre))
                     if v is not None]
            swap = self.swap_kept(muted, pre.W, pre.pct)
            if swap is not None:
                ceils = [max(c, swap) for c in ceils]
            if pre.lead and silent and last is not None and ceils:
                options = [max(FLOOR, min(pre.gain, c - last)) for c in ceils]
            if not any(same(post.gain, g) if g is None else close(post.gain, g, 1e-6) for g in options):
                self.fail("I7", f"a failed read (silent {silent}, last Windows {last}) left the gain {post.gain}, "
                                f"expected one of {options}")
            return
        if not close(post.W, db, 1e-9):
            self.fail("I3", f"reading {db} left windows_db at {post.W}")
        pct = args[1] if finite(args[1]) else None
        if post.muted != bool(args[2]) or not same(post.pct, pct):
            # A stale mute state or no percent would count the music as heard while muted, or as silent.
            self.fail("I3", f"reading ({db}, {args[1]}, muted {args[2]}) left windows_pct {post.pct}, muted "
                            f"{post.muted}")
        action = self.cur_readback
        if isinstance(action, flow.SetWindows):
            # The read-back of an own set that came back 'unknown' re-baselines the flow.
            self.check_readback(action, db, args[1], pre, post)
            if post.muted != bool(args[2]):
                self.fail("I3", f"a read-back said muted {args[2]}, yet the flow has {post.muted}")
            return
        if pre.W is None:
            self.check_known_again_gesture(db, pre, post)
        moved = pre.W is not None and abs(db - pre.W) > EPS + 1e-9
        if pre.lead and moved:
            if post.gesture is None:
                self.fail("I3", f"a listener change of {db - pre.W:.3f} dB opened no gesture")
            if post.gesture["last_at"] != self.now:
                self.fail("I3", "a listener change must extend the gesture to now")
            if pre.gesture is None and not close(post.gesture["start_db"], pre.W, 1e-9):
                self.fail("I3", f"a new gesture starts at the previous Windows {pre.W}, not {post.gesture['start_db']}")
            if pre.pending_up and pre.pending.get("phase") != "await_apply":
                # The gain stays lower; a raise made in silence is clamped at its reading (the eleventh review).
                if post.pending_up or not any(close(post.gain, g, 1e-9)
                                              for g in self.silent_raise_gains(pre.gain, db, pre, post)):
                    self.fail("I4", "a listener change must cancel an up step waiting for the page, gain kept")

    def silent_raise_gains(self, gain, db, pre, post):
        """R7: the gains a reading may leave from `gain`: a Windows raise made in silence is clamped at its reading, as
        the next tick would clamp it (the eleventh review of #282); anything else leaves the gain."""
        if not (pre.W is not None and db > pre.W + EPS + 1e-9 and post.lead and not post.audible):
            return [gain]
        ceils = [v for v in gesture_levels(post.level, self.clamp_rec(post.gesture is not None), self.tap_floor(post)) if v is not None]
        swap = self.swap_kept(post.muted, post.W, post.pct)
        if swap is not None:
            ceils = [max(c, swap) for c in ceils]
        options = [max(FLOOR, min(gain, c - db)) for c in ceils] or [gain]
        if pre.W is not None and abs(db - pre.W - EPS) < 1e-9:
            options.append(gain)                     # on the threshold within float noise
        return options

    def check_silent_raise(self, name, args, pre, post):
        """R7: a Windows raise made in silence (a reading, a 'changed' set's reading, a held key's step) is clamped at
        once, so no Publish carries it unclamped and a worker restart right after it cannot keep it as heard (the
        eleventh review of #282). The flow's own SetWindows landings and read-backs are not raises of the listener."""
        if name == "reading":
            db = args[0]
            if isinstance(self.cur_readback, flow.SetWindows):
                return
        elif name == "set_result" and (args[1] == "changed" or (
                args[1] == "moved" and isinstance(args[0], flow.SetWindowsPct))):
            db = args[2]
        else:
            return
        if not finite(db) or pre.W is None or not (db > pre.W + EPS + 1e-9 and post.lead and not post.audible):
            return
        ceils = [v for v in gesture_levels(post.level, self.clamp_rec(post.gesture is not None), self.tap_floor(post)) if v is not None]
        if not ceils:
            return
        swap = self.swap_kept(post.muted, post.W, post.pct)
        cap = max(max(ceils), db + FLOOR, swap if swap is not None else NEG)
        if db + post.gain > cap + TOL:
            self.fail("I7", f"a Windows raise made in silence left heard {db + post.gain:.3f} dB at its reading, over "
                            f"{cap:.3f} (the level it clamps to)")

    def check_known_again_gesture(self, db, pre, post):
        """R3 at the first finite reading after Windows was unknown. With no gesture open it is a new baseline and
        opens none. A gesture a failed read kept open takes the change as its own when the flow made no set since;
        after its own SetWindows went through unseen, the gesture's start moves by all that moved meanwhile, so none of
        it counts (the fourth and fifth reviews of #282)."""
        gap, g0, g1 = self.cur_gap, pre.gesture, post.gesture
        if g0 is None or gap is None:
            if g1 is not None:
                self.fail("I3", "the first reading after Windows was unknown opened a gesture")
            return
        if g1 is None:
            self.fail("I3", "the first reading after Windows was unknown dropped the open gesture")
        if self.late:
            if not close(g1["start_db"], g0["start_db"], 1e-9):
                self.fail("I3", f"after a failed read the gesture's start moved {g0['start_db']} -> {g1['start_db']}")
            if abs(db - gap[0]) > EPS + 1e-9 and g1["last_at"] != self.now:
                self.fail("I3", f"a change of {db - gap[0]:.3f} dB after a failed read inside a gesture is the "
                                "gesture's next change, yet it did not go on")
            return
        exp = g0["start_db"] + (db - gap[0])
        # tap_level: a tap at the level whose set went unseen raises it here (#354), judged in check_call.
        if not close(g1["start_db"], exp, 1e-9) or any(g0[k] != g1[k] for k in g0 if k not in ("start_db", "tap_level", "tap_after")):
            self.fail("I3", f"after an own set went through unseen the gesture's start moves by all that moved, to "
                            f"{exp:.4f}, and nothing else changes: {g0} -> {g1}")

    def check_known_again_clamp(self, db, pre, post):
        """R7 at that reading, as at a device change: the ceiling is the level an open gesture will set (by the rig's
        own record, after the reading's change went into it), else the level. After a failed read it takes off only
        what rose while Windows was unknown: heard as the flow planned it, with the gain from before this reading,
        stays, so older excess is left to the silence clamp, which is never heard (the sixth review of #282). That is
        heard at the last Windows known after a plain failed read, and at the target of the flow's own SetWindows that
        went through unseen, up or down (the seventh review of #282). follow() ends a set's wait as a failed re-read
        does, and then that heard stays only while the music may sound by this reading, whichever reports came since
        (the ninth and tenth reviews of #282: a page swap is never an audible drop, in either order of the new page's
        hello). With no last Windows known, heard just before an in-place page swap stays instead, while the swap holds
        and the music may sound by this reading."""
        if not post.lead:
            return
        rec = self.clamp_rec(post.gesture is not None)
        ceils = [v for v in gesture_levels(post.level, rec, self.tap_floor(post)) if v is not None]
        may = (post.sounding or self.swap is not None) and self.may_sound(post.muted, post.W, post.pct)
        if ceils and self.cur_gap is not None and pre.gain is not None and (not self.cur_gap[3] or may):
            planned = self.cur_gap[2] if self.cur_gap[1] else self.cur_gap[0]
            ceils = [max(c, planned + pre.gain) for c in ceils]
        elif ceils and self.cur_gap is None:
            swap = self.swap_kept(post.muted, post.W, post.pct)
            if swap is not None:
                ceils = [max(c, swap) for c in ceils]
        options = [max(FLOOR, min(pre.gain, c - db)) for c in ceils] or [pre.gain]
        if not any(close(post.gain, g, 1e-6) for g in options):
            self.fail("I7", f"Windows known again at {db:.3f}: gain {post.gain}, the clamp gives one of {options}")

    def check_device(self, args, pre, post, actions, said):
        dev, db = args[0], args[1]
        # R3: an open gesture settles first, by its record, for the device it was made on; dropped, a raise made while
        # the music sounded was lost (the sixth review of #282). Then a '' level moves to the new device.
        settles = [None]
        if self.check_settle_likes("device", pre, actions):
            settles = gesture_levels(pre.level, self.g_rec, self.tap_pair(False))
        options = []
        for level in settles:
            exp = dict(pre.levels)
            if level is not None:
                exp[pre.key] = level
            if dev is not None and "" in exp and dev not in exp:
                exp[dev] = exp.pop("")
            options.append(exp)
        exp = next((o for o in options if same_levels(o, post.levels)), None)
        if exp is None:
            self.fail("I3", f"device {dev}: levels {post.levels}, expected one of {options}")
        want = exp.get(dev if dev is not None else "")
        if (want is None) != (post.level is None) or (want is not None and not close(want, post.level, 1e-9)):
            self.fail("I3", f"device {dev}: level {post.level}, expected {want}")
        if post.gesture is not None or post.pending is not None:
            self.fail("I4", "a device change must clear the gesture and the pending step")
        if post.eff != 0.0 or post.eff_at is not None:
            self.fail("R4", f"a device change must forget the learned step, got {(post.eff, post.eff_at)}")
        if post.lead and want is not None and db is not None:
            exp_gain = max(FLOOR, min(pre.gain, want - db))
            if not close(post.gain, exp_gain, 1e-6):
                self.fail("I7", f"device {dev}: gain {post.gain}, the clamp gives {exp_gain}")
        elif post.lead and not close(post.gain, pre.gain, 1e-9):
            self.fail("I2", "a device change without a level must keep the gain")
        self.hold_repeat.clear()

    def check_follow(self, args, pre, post, actions, said):
        if post.lead or post.gain is not None or post.applied is not None or post.pending is not None:
            self.fail("I2", "follow must drop the lead, the gain, the applied gain and the pending step")
        if not same_levels({k: v for k, v in pre.levels.items() if k != pre.key},
                           {k: v for k, v in post.levels.items() if k != pre.key}):
            self.fail("I3", f"follow changed another device's level {pre.levels} -> {post.levels}")
        self.check_early_settle("follow", pre, post, actions)
        self.hold_repeat.clear()
        after = post.levels.get(pre.key)
        changed = (pre.level is None) != (after is None) or (after is not None and after != pre.level)
        self.follow_level = (pre.key, pre.level, after) if pre.lead and changed else None

    def check_adopt(self, args, pre, post, actions, said):
        report = args[0]
        self.hold_repeat.clear()
        if not post.lead or post.gesture is not None or post.pending is not None:
            self.fail("I2", "adopt must lead with no gesture and no pending step")
        if pre.lead:
            if post.gain > pre.gain + 1e-9:
                self.fail("I1b", f"a re-adopt raised the gain {pre.gain} -> {post.gain}")
            # The flow's own levels win; the store only fills a device it lacks. An open gesture settles first.
            for k, v in pre.levels.items():
                if k != pre.key and not close(post.levels.get(k), v, 1e-9):
                    self.fail("I3", f"a re-adopt replaced the level of {k}: {v} -> {post.levels.get(k)}")
            if pre.gesture is not None:
                self.check_early_settle("adopt", pre, post, actions)
            # The gain is the lower of the flow's and the page's (never louder than either), then the clamp at lead
            # entry, with the last Windows known while a failed read left Windows unknown. While the music may sound
            # (the page sounds or a swap holds; not muted; Windows not known under 2%), heard just before the re-adopt
            # stays: a swap whose follow() was lost, or whose new page reported first, is never an audible drop, and
            # older excess comes off at the next silence (the eighth review of #282). While the music is known silent,
            # heard comes down to the level at once.
            src = report.get("appliedGainDb")
            store = report.get("store") if isinstance(report.get("store"), dict) else {}
            if not finite(src):
                src = store.get("gainDb") if finite(store.get("gainDb")) else 0.0
            g = min(0.0, max(FLOOR, min(pre.gain, float(src))))
            W = post.W if post.W is not None else self.planned_last()
            may = (pre.sounding or self.swap is not None) and self.may_sound(pre.muted, pre.W, pre.pct)
            kept = self.swap if may else None
            if may and W is not None:
                kept = W + pre.gain if kept is None else max(kept, W + pre.gain)
                if self.swap is not None:
                    # During a swap, what the re-adopt keeps stays kept until the swap ends: the next silence clamp
                    # must not take off a change it settled as made in silence while the music may still sound.
                    self.swap = max(self.swap, W + pre.gain)
            if post.level is not None and W is not None:
                g = max(FLOOR, min(g, max(post.level, kept if kept is not None else NEG) - W))
            if not close(post.gain, g, 1e-6):
                self.fail("I7", f"a re-adopt (the music may sound: {may}) left the gain {post.gain}, expected {g}")
            if post.level is not None and W is not None and W + post.gain > max(post.level, W + FLOOR) + EPS and (
                    not may or W + post.gain > W + pre.gain + EPS):
                self.fail("I7", f"a re-adopt left heard {W + post.gain:.3f} dB over the level {post.level:.3f}")
            return
        store = report.get("store")
        applied = report.get("appliedGainDb")
        if finite(applied):
            src = float(applied)
        elif isinstance(store, dict) and finite(store.get("gainDb")):
            src = float(store["gainDb"])
        else:
            src = 0.0
        g = min(0.0, max(FLOOR, src))
        exp = expected_levels(store, post.key)
        kept, self.follow_level = self.follow_level, None
        # R3: follow() settled a gesture into a new level, and the store's view of that device (its own levels after
        # its '' level moved and its ceilingDb filled) still holds the level from before that settle, or nothing at
        # all: the page had not stored follow's Publish, and the flow's level stays. Any other stored value is newer.
        # A level settled before the device was known ('') belongs to the current device (the fourth review of #282).
        key = (kept[0] or post.key) if kept is not None else None
        if kept is not None and exp.get(key) == kept[1]:
            exp[key] = kept[2]
        if not same_levels(exp, post.levels):
            self.fail("I3", f"adopt: levels {post.levels}, expected {exp} from store {store!r}")
        # R7 at lead entry, whether or not the page reported sounding before adopt (the order must not matter). While a
        # failed read left Windows unknown, with the last Windows known: the page's gain could be louder than the level
        # there until the next finite reading (the sixth review of #282). After follow(), while the music may sound,
        # heard just before follow() stays: an in-place page swap is never an audible drop, and older excess comes off
        # at the next silence (the seventh review of #282). A page louder than that still comes down to it.
        W = post.W if post.W is not None else self.planned_last()
        swap = self.swap_kept(post.muted, post.W, post.pct)
        if post.level is not None and W is not None:
            g = max(FLOOR, min(g, max(post.level, swap if swap is not None else NEG) - W))
        if not close(post.gain, g, 1e-6):
            self.fail("I2", f"adopt: gain {post.gain}, expected {g}")
        if isinstance(store, dict):
            times = store.get("raiseTimes")
            if isinstance(times, list) and times and all(
                    type(t) is int and self.now - 600_000 < t <= self.now for t in times):
                if post.raise_times != times:
                    self.fail("I3", f"adopt: raise_times {post.raise_times}, store {times}")
            if "lastDrainAt" not in store and post.last_drain_at != self.now:
                self.fail("I3", "adopt without lastDrainAt starts the drain clock now")
            drained = store.get("lastDrainAt")
            # A drain time in the future is not valid flow time (it comes from a clock that restarted, as after a
            # reboot) and would stop the drain; adopt starts the drain clock now instead (cross-check of #282).
            if type(drained) is int and drained <= self.now and post.last_drain_at != drained:
                self.fail("I3", "adopt must take lastDrainAt from the store")
            if type(drained) is int and drained > self.now and post.last_drain_at != self.now:
                self.fail("I3", f"adopt took the future lastDrainAt {drained}; the drain clock starts now")
            if any(t > self.now for t in post.raise_times):
                self.fail("I3", f"adopt kept raise times in the future {post.raise_times}: they would slow the "
                                "drain until the clock reaches them")

    def check_key_up(self, args, pre, post, actions, said):
        """R5: what a tap says and does, from the state just before it. The tap plans against the level an open
        gesture will set (two candidates on a threshold within float noise: either reading is the contract's)."""
        if said not in SAID:
            self.fail("API", f"key_up said {said!r}")
        if self.flow.tap_said != said:
            self.fail("R5", f"key_up said {said!r}, yet tap_said is {self.flow.tap_said!r}")
        if self.tap_wait is not None:
            self.tap_wait["last"] = False       # this tap answers for itself
        levels = gesture_levels(pre.level, self.g_rec if pre.gesture is not None else None, self.tap_floor(pre, False))
        results = [self.tap_error(level, pre, post, actions, said) for level in levels]
        errors = [r[0] for r in results]
        if all(errors):
            self.fail("R5", errors[0])
        plan = results[errors.index(None)][1]
        over = plan is not None and plan[2]
        if said == "raised" and over and post.gesture is not None:
            # R5 (#354): the gain's part of a tap at the level raised the level the open gesture sets, until the
            # listener changes Windows again in it while the music sounds.
            level = levels[errors.index(None)]
            heard = pre.W + post.gain if pre.W is not None else None
            if heard is not None and (level is None or heard > level + EPS):
                self.g_tap, self.g_after = heard, None
        sets = [a for a in actions if isinstance(a, flow.SetWindows)]
        if said == "raised" and sets:
            # The like waits for the set's result (check_tap_result).
            self.tap_wait = {"action": sets[0], "to_gain": post.gain - self.tap_gain(pre),
                             "to_windows": sets[0].target_db - sets[0].basis_db, "W": pre.W, "gain": post.gain,
                             "at": self.now, "last": True, "over": over}

    @staticmethod
    def tap_gain(pre):
        """The gain a tap plans from: while an up step waits for a page that has not said it plays the step's lower
        gain, the gain before that step (the page may still play it; the eleventh review of #282)."""
        p = pre.pending
        if pre.pending_up and p.get("phase") == "await_page" and p.get("ready_at") is None:
            return pre.gain + p["want"]
        return pre.gain

    def tap_error(self, level, pre, post, actions, said):
        """What is wrong with this tap if it planned against `level`; None when nothing is."""
        sets = [a for a in actions if isinstance(a, flow.SetWindows)]
        likes = [a for a in actions if isinstance(a, flow.Like)]
        # While a raise waits for its read-back, Windows is where that raise put it, not the older value the flow read.
        W = pre.W
        if (isinstance(self.awaiting, flow.SetWindows) and self.awaiting.kind in ("step_up", "tap")
                and W is not None):
            W = max(W, self.awaiting.target_db)
        gain = self.tap_gain(pre) if pre.gain is not None else None
        heard = W + gain if W is not None and gain is not None else None
        plans = raised = None
        if pre.lead and pre.audible and level is not None:
            # No Windows part for audio elsewhere, at 100%, or while a set still waits for its read-back.
            no_windows = not post.routed or pre.pct >= 100 or self.awaiting is not None
            plans = tap_plans(heard, level, gain, W, pre.inc, no_windows)
            # What the tap plans to raise: the gain's part and the Windows part it sets (the second review of #285).
            raised = [g + w for g, w, _ in plans]
        if not pre.lead:
            expect = {"forward"}
        elif not pre.audible:
            # Windows unknown while the music may sound (the page sounds, last known unmuted): the flow cannot see how
            # far below the level it is, and 'silent' would say the music does not play (the keys' join review).
            unknown = pre.W is None or pre.pct is None
            expect = {"windows_unknown" if unknown and pre.sounding and not pre.muted else "silent"}
        elif level is None:
            expect = {"no_level"}
        else:
            # A tap with nothing to raise (the gain at 0 dB, Windows at 100% or out of reach) says so (the second
            # review of #285); at the level it raises the level itself, up to the system's top (#354).
            expect = {"raised" if r > EPS + 1e-9 else "no_room" for r in raised}
            if any(abs(r - EPS) < 1e-6 for r in raised):
                expect |= {"raised", "no_room"}
        if said not in expect:
            return f"key_up said {said}, the contract says {sorted(expect)} (heard {heard}, level {level})", None
        if said != "raised":
            if sets or likes or not close(post.gain, pre.gain, 1e-9) and post.gain is not None:
                return f"a tap that said {said} changed something", None
            if not same_levels(pre.levels, post.levels):
                return f"a tap that said {said} changed the levels {pre.levels} -> {post.levels}", None
            if post.raise_times != pre.raise_times:
                return f"a tap that said {said} counted as a raise", None
            if post.pending != pre.pending:
                return f"a tap that said {said} changed the pending step {pre.pending} -> {post.pending}", None
            return None, None
        if post.pending is not None:
            return f"a tap must cancel the pending step, left {post.pending}", None
        got = sets[0].target_db - sets[0].basis_db if sets else 0.0
        matching = [p for p in plans if p[0] + p[1] > EPS - 1e-6 and close(post.gain, gain + p[0], 1e-6)
                    and abs(got - p[1]) <= 1e-6]
        if not matching:
            return (f"tap gain {post.gain:.4f} (planned from {gain:.4f}) and Windows part {got:.4f} dB, expected one "
                    f"of {[(round(gain + g, 4), round(w, 4)) for g, w, _ in plans]}"), None
        to_gain, _, over = plan = matching[0]
        # R5 (#354): a tap at the level raises the stored level by its gain's part at once, to what it made heard
        # (outside an open gesture; inside one the gesture's level, see check_key_up); a tap under the level leaves it.
        exp = [dict(pre.levels)]
        now_heard = W + post.gain
        if over and pre.gesture is None and post.gesture is None and now_heard > level + EPS - 1e-9:
            up = dict(pre.levels)
            up[pre.key] = now_heard
            exp = [up] + (exp if abs(now_heard - level - EPS) < 1e-6 else [])
        if not any(same_levels(e, post.levels) for e in exp):
            return (f"a tap (over: {over}) made heard {now_heard:.4f} dB at the level {level}: levels {pre.levels} -> "
                    f"{post.levels}, expected one of {exp}"), plan
        if not over and W + got + post.gain > level + TOL:
            return f"a tap planned to {W + got + post.gain:.4f} dB, over the level {level:.4f} it raises toward", plan
        if W + got + post.gain > TOP + TOL:
            return f"a tap planned to {W + got + post.gain:.4f} dB, over the system's top {TOP}", plan
        if sets:
            # Its like comes with the set's result, by what landed (the eleventh review of #282).
            if likes or post.raise_times != pre.raise_times:
                return f"a tap with a Windows part liked before its set's result: {likes}, {post.raise_times}", plan
            return None, plan
        if len(likes) != 1 or likes[0].source != "key" or not close(likes[0].net_db, to_gain, 1e-6):
            return f"a tap gives one key like of what it raised, {to_gain:.4f} dB, got {likes}", plan
        like = likes[0]
        if not (close(like.windows_db, W, 1e-6) and close(like.gain_db, post.gain, 1e-6)
                and close(like.heard_db, W + post.gain, 1e-6)):
            return f"the key like must carry the values after the tap, got {like}", plan
        if self.now not in post.raise_times:
            return "an effective tap is a raise", plan
        return None, plan

    def check_set_result(self, args, pre, post, actions, said):
        action, outcome, after_db = args[0], args[1], args[2]
        if outcome == "moved" and isinstance(action, flow.SetWindows):
            self.check_own_landing(action, after_db, pre, post, after_pct=args[3])
        if outcome == "unknown":
            # Nothing is known yet: Windows stays where the flow had it, a step_up keeps its lowered gain, no gesture.
            if not same(post.W, pre.W) or not same(post.gain, pre.gain) or post.gesture != pre.gesture:
                self.fail("R4", f"an 'unknown' {action.kind} changed Windows {pre.W} -> {post.W}, the gain "
                                f"{pre.gain} -> {post.gain} or the gesture")
        if outcome == "failed" and not close(post.W, pre.W, 1e-9):
            self.fail("R4", "a failed set moved nothing, yet windows_db changed")

    def track_pending(self, name, pre, post):
        """Remembers when an up step lowered the gain, and checks it was allowed to start (I4)."""
        if not post.pending_up:
            self.up_created = None
            return
        # A new up step has a new deadline (or a higher target after a 'moved' step gave gain back). A drain lowers
        # the target of a step that waits for the page to play the gain, and that is no new step (the fourth review
        # of #282). The phase alone moves from await_page to setting within one step.
        fresh = (not pre.pending_up or pre.pending.get("deadline") != post.pending.get("deadline")
                 or post.pending.get("target_gain") > pre.pending.get("target_gain") + 1e-12)
        if not fresh:
            return
        self.up_created = (self.seq, self.now, post.gain)
        live_hold = any(self.now - t <= LEASE for t in self.hold_repeat.values())
        # Up steps are whole reported increments: whole steps measured lower down would round over further up.
        inc = post.inc
        want = post.pending.get("want", 0.0)
        if (name == "tick" and not pre.pending_up and post.pending.get("phase") == "await_page" and inc > 0
                and abs(want / inc - round(want / inc)) > 1e-6):
            self.fail("I4", f"an up step of {want} dB is not whole steps of {inc} dB")
        if name == "tick" and not (post.lead and post.audible and post.gesture is None and post.routed
                                   and max(post.inc, pre.eff_here) <= 1.0
                                   and post.rest <= self.now and post.pct < HOME - BAND and not live_hold
                                   and (self.last_step_at is None or self.now - self.last_step_at >= MOVE_EVERY)):
            self.fail("I4", "an up step started while the return was not allowed")

    def check_set(self, origin, a, post, said):
        """I4 and I5: whether this Set may happen now."""
        kind = a.kind
        if self.awaiting is not None:
            self.fail("I4", f"a {kind} while a {self.awaiting.kind} still waits for its read-back")
        if isinstance(a, flow.SetWindowsPct):
            if kind != "hold":
                self.fail("I4", f"SetWindowsPct of kind {kind}")
            if not any(self.now - t <= LEASE for t in self.hold_repeat.values()):
                self.fail("I4", "a hold step without a live lease (no key repeat within 150 ms)")
            if (self.last_hold_set and self.last_hold_set[0] == self.current_hold
                    and self.now - self.last_hold_set[1] < HOLD_EVERY):
                self.fail("I4", f"hold steps {self.now - self.last_hold_set[1]} ms apart")
            if post.pct is None or post.pct <= 0 or not close(a.target_pct, max(0.0, post.pct - 2.0), 1e-6):
                self.fail("I4", f"a hold step goes 2 points down from {post.pct}, got {a.target_pct}")
            if not close(a.basis_db, post.W, 1e-9):
                self.fail("I4", "a hold step's basis is the flow's Windows dB")
            return
        if kind not in ("step_down", "step_up", "tap"):
            self.fail("I4", f"SetWindows of kind {kind}")
        if self.ep is None or post.W is None:
            self.fail("I4", "SetWindows with no known Windows")
        if not post.lead:
            self.fail("I4", f"{kind} in follow mode")
        if not post.audible:
            self.fail("I4", f"{kind} while not audible")
        if not close(a.basis_db, post.W, 1e-9):
            self.fail("I4", f"{kind} basis {a.basis_db} is not the flow's Windows {post.W}")
        if kind == "tap":
            if origin != "key_up" or said != "raised" or not post.routed:
                self.fail("I4", f"a tap's Windows part from {origin} (said {said}, routed {post.routed})")
            return
        if origin == "key_up":
            self.fail("I4", f"key_up returned a {kind}")
        if post.gesture is not None:
            self.fail("I4", f"{kind} while a gesture is open")
        if any(self.now - t <= LEASE for t in self.hold_repeat.values()):
            self.fail("I4", f"{kind} during a hold")
        if kind == "step_down":
            want = a.basis_db - a.target_db
            if post.pending is not None:
                self.fail("I4", f"a down step while a step is pending {post.pending}")
            inc = max(post.inc, post.eff_here)
            if post.rest > self.now or not post.routed or inc > 1.0 or post.pct <= HOME + BAND:
                self.fail("I4", f"a down step while the return is off (rest {post.rest}, routed {post.routed}, "
                                f"inc {post.inc}, learned step {post.eff}, pct {post.pct})")
            if self.last_step_at is not None and self.now - self.last_step_at < MOVE_EVERY:
                self.fail("I4", f"steps {self.now - self.last_step_at} ms apart")
            if want <= EPS or want > -post.gain + 1e-6:
                self.fail("I4", f"a down step of {want:.4f} dB with gain {post.gain:.4f}")
            if inc > 0 and abs(want / inc - round(want / inc)) > 1e-6:
                self.fail("I4", f"a down step of {want} dB is not whole steps of {inc} dB")
            return
        if not post.pending_up or self.up_created is None:
            self.fail("I4", "a step_up with no pending up step")
        if not post.routed:
            # R4: no return while the page's audio plays on another output, where a Windows raise is heard by every
            # other app and compensated for none (added in the cross-check of #282).
            self.fail("I4", "a step_up while the page's audio plays elsewhere")
        seq0, t0, target = self.up_created
        # The report the flow held when the step lowered the gain counts from that moment; later ones from their own.
        before = [(s, t0, g) for s, t, g in self.reports if s < seq0][-1:]
        after = [(s, t, g) for s, t, g in self.reports if s > seq0]
        acks = [(s, t, g) for s, t, g in before + after
                if t <= self.now - ACK_MARGIN and g is not None and g <= target + EPS]
        if not acks:
            self.fail("I5", f"Windows up before the page reported the lowered gain {target:.3f} at least "
                            f"{ACK_MARGIN} ms ago (reports {self.reports[-4:]})")

    # ----- time and the world around the flow -----

    def schedule(self, t, kind, *args):
        self.order += 1
        self.scheduled.append((t, self.order, kind, args))
        self.scheduled.sort(key=lambda item: (item[0], item[1]))

    def report(self, why):
        p = self.page
        if not p.reporting:
            self.next_report = self.now + 5_000 if p.playing else None
            return
        self.top(f"report {why}", "page", p.playing, p.moment(self.now), p.applied, p.routed, self.now)
        self.next_report = self.now + 5_000 if p.playing else None
        self.page_settle()

    def page_settle(self):
        """Lets the page play every gain that is due now; a page that starts playing a new gain reports it."""
        while self.page.next_apply_at() is not None and self.page.next_apply_at() <= self.now:
            if self.page.apply_next(self.now):
                self.input_level = self.flow.level_db
                self.observe("page applies a gain")
                self.report("applied")

    def read(self):
        """The owner reads Windows (after a notification or the 5 s sanity read) and gives it to the flow.

        Some reads fail first, by a counter, not the random generator: a COM error on the same device (the fifth review
        of #282). While a gesture is open every third read fails, elsewhere every tenth; every other failure is read
        again at once, the rest 250 ms later. A failed read says unmuted, as #284's adapter sends it (GetMute fails with
        the volume read)."""
        ep = self.ep
        if ep is None:
            self.top("reading (no device)", "reading", None, None, False, self.now)
        else:
            if self.awaiting is None and self.flow.lead and self.failing_reads:
                self.reads += 1
                if self.reads % (3 if self.flow.gesture is not None else 10) == 0:
                    self.top("reading (failed)", "reading", None, None, False, self.now)
                    self.page_settle()
                    if self.reads % 2 == 0:
                        self.schedule(self.now + 250, "read")
                        return
            self.top("reading", "reading", ep.db, ep.pct, ep.muted, self.now)
        self.page_settle()

    def tick(self):
        self.top("tick", "tick", self.now)
        self.page_settle()

    def run_item(self, kind, args):
        if kind == "do":
            args[0]()
        elif kind == "read":
            self.read()
        elif kind == "hand":
            self.hand(args[0], args[1])
        elif kind == "key_down":
            # The contract keeps one hold: a repeat with another id replaces it, and key_cancel ends only that one.
            # The walks may overlap two holds, which one volume key never does, so an older hold's repeats count only
            # once they take the slot back (cross-check of #282).
            self.hold_repeat = {args[0]: self.now}
            self.current_hold = args[0]
            self.top("key repeat", "key_down", args[0], self.now)
            self.page_settle()
        elif kind == "key_cancel":
            self.hold_repeat.pop(args[0], None)
            self.top("key cancel", "key_cancel", args[0], self.now)
            self.page_settle()

    def advance(self, dt):
        end = self.now + int(dt)
        while True:
            times = [self.next_tick, self.next_sanity]
            if self.page.next_apply_at() is not None:
                times.append(self.page.next_apply_at())
            if self.next_report is not None:
                times.append(self.next_report)
            if self.scheduled:
                times.append(self.scheduled[0][0])
            t = min(times)
            if t > end:
                break
            self.now = t
            self.page_settle()
            while self.scheduled and self.scheduled[0][0] <= t:
                _, _, kind, args = self.scheduled.pop(0)
                self.run_item(kind, args)
            if self.next_report is not None and self.next_report <= t:
                self.report("periodic")
            if self.next_sanity <= t:
                self.next_sanity = t + 5_000
                self.read()
            if self.next_tick <= t:
                self.next_tick = t + 250
                self.tick()
        self.now = end

    # ----- what the listener and the system do -----

    def hand(self, pct, delay=0):
        """The listener moves the Windows volume; the owner hears of it after delay ms (None: only the sanity read)."""
        ep = self.ep
        if ep is None:
            return
        ep.land_pct(pct)
        self.unread_hand = True
        self.observe("the listener moves Windows", listener=True)
        if delay == 0:
            self.read()
        elif delay is not None:
            self.schedule(self.now + delay, "read")

    def tap(self):
        said = self.top("tap", "key_up", self.now, listener=True)
        self.page_settle()
        return said

    def hold(self, duration, lose=0.0, cancel=True, rng=None):
        """Holds the volume key: a repeat every 75 ms (some lost), then key_cancel or just silence."""
        self.order += 1
        hid = f"h{self.order}"
        t = 0
        while t <= duration:
            if t == 0 or rng is None or rng.random() >= lose:
                self.schedule(self.now + t, "key_down", hid)
            t += HOLD_EVERY
        if cancel:
            self.schedule(self.now + duration + 10, "key_cancel", hid)

    def play(self, playing):
        self.page.set_playing(self.now, playing)
        self.report("play" if playing else "pause")

    def mute(self, muted):
        if self.ep is not None:
            self.ep.muted = muted
            self.read()

    def switch(self, dev_id, endpoint=None):
        if endpoint is not None:
            self.eps[dev_id] = endpoint
        self.active = dev_id
        self.observe("the default device changes", listener=True)
        ep = self.ep
        if ep is None:
            self.top("device none", "device", None, None, None, False, 0.0, self.now, listener=True)
        else:
            self.top("device", "device", dev_id, ep.db, ep.pct, ep.muted, ep.inc_db, self.now, listener=True)
        self.page_settle()

    def route(self, routed):
        """The page's audio moves to another output (or back): an outside change, like the listener's."""
        p = self.page
        if self.ep is not None and not routed:
            self.other_db = self.ep.db
        p.routed = routed
        self.observe("the page's output changes", listener=True)
        if p.reporting:
            self.top("report route", "page", p.playing, p.moment(self.now), p.applied, routed, self.now,
                     listener=True)
            self.page_settle()

    def set_lag(self, lag):
        was_hung = self.page.lag_ms is None
        self.page.lag_ms = lag
        if was_hung and lag is not None and self.flow.gain_db is not None:
            self.page.queue.append((self.now + lag, self.flow.gain_db))
        self.page_settle()

    def adopt(self, store=None, applied_none=False):
        p = self.page
        store = copy.deepcopy(p.store) if store is None else store
        report = {"appliedGainDb": None if applied_none else p.applied, "store": store}
        self.top("adopt", "adopt", report, self.now)
        self.page_settle()

    def follow(self):
        self.top("follow", "follow", self.now)
        self.page_settle()

    def page_swap(self, rng):
        """An in-place page swap: the page gives up the lead and a new one takes it, sometimes while a failed read left
        Windows unknown, sometimes playing louder than the old page (outside the flow), its first report before the
        lead entry or after it, at once or a little later (the seventh review of #282). The eighth review of #282
        added, each drawn from the swap's own generator so the walks' other events stay: the listener mutes Windows
        inside the swap (while following, or between the lead entry and the first report) and unmutes it later or
        not; moves Windows between the lead entry and the first report; another lead entry comes then (a re-adopt);
        or the lead entry comes only 16 or 40 s after follow(), while the page goes on reporting."""
        if rng.random() < 0.5:
            self.top("reading (failed, swap)", "reading", None, None, False, self.now)
            self.schedule(self.now + rng.choice([100, 250, 1_000, 4_500]), "read")
        self.follow()
        own = random.Random(f"{self.name} swap {self.events}")
        mute = own.choice([None, None, None, "following", "lead entry"]) if self.ep and not self.ep.muted else None
        extra = own.choice([None, None, None, "hand", "hand, re-adopt", "re-adopt"])
        late = own.choice([16_000, 40_000]) if own.random() < 0.1 else None
        if mute == "following":
            self.mute_in_swap(own)
        up = rng.choice([0.0, 0.0, 2.0, 6.0])
        if up and self.page.applied is not None:
            self.page.applied = min(0.0, self.page.applied + up)
            self.page.queue = []
            self.observe("a new page plays louder (outside the flow)", listener=True)
        later = rng.choice([0, 0, 60, 300])
        if rng.random() < 0.5:
            self.report("swap, before the lead entry")
            self.schedule(self.now + (late or later), "do", lambda: self.flow.lead or self.adopt())
        elif late:
            self.schedule(self.now + late, "do", lambda: self.flow.lead or self.adopt())
        else:
            self.adopt()
            if mute == "lead entry":
                self.mute_in_swap(own)
            if extra and extra.startswith("hand") and self.ep is not None:
                self.hand(self.ep.pct + own.choice([-8.0, -2.0, 0.6, 3.0, 10.0]), 0)
            if extra and extra.endswith("re-adopt") and self.flow.lead:
                self.adopt()
            self.schedule(self.now + later, "do", lambda: self.report("swap, after the lead entry"))

    def mute_in_swap(self, own):
        """Mutes Windows (the owner reads it at once) and maybe unmutes it a little later."""
        self.mute(True)
        if own.random() < 0.7:
            self.schedule(self.now + own.choice([30, 200, 1_000, 6_000]), "do",
                          lambda: self.ep is not None and self.mute(False))


def make_rig(name="rig", taper="log", quant="none", pct=50.0, applied=-6.0, lag=0, store=None, playing=True,
             lead=True):
    """A leading flow on device 'A' whose page sounds, before any tick."""
    rig = Rig({"A": FakeEndpoint("A", taper, quant, pct)}, "A", FakePage(applied, lag), name=name)
    ep = rig.ep
    rig.top("device", "device", "A", ep.db, ep.pct, ep.muted, ep.inc_db, rig.now, listener=True)
    rig.page.store = store
    if lead:
        rig.adopt(store=store if store is not None else {})
    if playing:
        rig.play(True)
    return rig


# Stores an old, a broken or a hand-edited localStorage could hold. adopt must take what is valid and ignore the rest.
ODD_STORES = [
    lambda now: None,
    lambda now: {},
    lambda now: {"gainDb": "x", "ceilingDb": float("nan"), "levels": [1, 2], "raiseTimes": "no", "lastDrainAt": None},
    lambda now: {"levels": {"A": float("inf"), "B": -12.0, "C": "loud", "": -20.0}, "ceilingDb": -9.0,
                 "raiseTimes": [now - 1000, "x", None], "lastDrainAt": float("nan")},
    lambda now: {"ceilingDb": -15.0},
    lambda now: {"gainDb": -3.0, "ceilingDb": -80.0, "raiseTimes": [now + 10 ** 6], "lastDrainAt": now + 5},
    lambda now: {"gainDb": float("-inf"), "levels": {"A": -30.0, "B": float("nan")}, "raiseTimes": [],
                 "lastDrainAt": 0},
]

KINDS = ["wait", "hand_small", "hand_large", "drag", "tap", "hold", "pause", "mute", "lag", "freeze", "device",
         "race", "fail", "lead", "route", "track", "unknown", "swap"]
WEIGHTS = [30, 6, 2, 2, 8, 3, 2, 1, 2, 0.5, 1.5, 2, 1.5, 1, 0.7, 1, 1.5, 1]


def random_walk(seed, events=1500):
    """One seeded walk: the listener, the page and the system act at random; the rig checks every event."""
    rng = random.Random(seed)

    def endpoint(dev):
        return FakeEndpoint(dev, rng.choice(list(TAPERS)), rng.choice(list(QUANTS)), rng.uniform(5, 95))

    rig = Rig({"A": endpoint("A")}, "A", FakePage(rng.uniform(-20, 0), rng.choice([0, 50, 400])), name=f"seed {seed}")
    ep = rig.ep
    rig.top("device", "device", "A", ep.db, ep.pct, ep.muted, ep.inc_db, rig.now, listener=True)
    rig.play(True)
    rig.adopt(store=rng.choice(ODD_STORES)(rig.now) if rng.random() < 0.3 else {"levels": {}})
    fresh = 0
    while rig.events < events:
        kind = rng.choices(KINDS, WEIGHTS)[0]
        ep, page = rig.ep, rig.page
        if kind == "wait":
            rig.advance(rng.choice([100, 250, 500, 1000, 2500, 4500]) + rng.randint(0, 99))
        elif kind == "hand_small" and ep is not None:
            rig.hand(ep.pct + rng.choice([-3, -2, -1, 1, 2, 3]) * rng.uniform(0.3, 1.5),
                     rng.choice([0, 0, 0, 60, 300, None]))
        elif kind == "hand_large" and ep is not None:
            rig.hand(rng.choice([ep.pct + rng.uniform(-40, 40), 100.0, 0.0, 1.0, rng.uniform(20, 90),
                                 rng.uniform(20, 90)]), rng.choice([0, 0, 60, None]))
        elif kind == "drag" and ep is not None:
            pct, step = ep.pct, rng.choice([-2.0, -0.7, 0.7, 2.0])
            for i in range(rng.randint(2, 12)):
                pct += step
                rig.schedule(rig.now + 50 * i, "hand", pct, rng.choice([0, 0, 120]))
        elif kind == "tap":
            rig.tap()
        elif kind == "hold":
            rig.hold(rng.choice([150, 150, 300, 600, 1500]), lose=rng.choice([0.0, 0.1, 0.4]),
                     cancel=rng.random() < 0.7, rng=rng)
        elif kind == "pause" and page.playing:
            rig.play(False)
            rig.schedule(rig.now + rng.choice([800, 5_000, 20_000]), "do", lambda: rig.play(True))
        elif kind == "mute" and ep is not None:
            rig.mute(not ep.muted and rng.random() < 0.5)
        elif kind == "lag":
            lag = rng.choice([0, 50, 400, None])
            rig.set_lag(lag)
            if lag is None:
                rig.schedule(rig.now + rng.choice([1_000, 4_000, 40_000]), "do",
                             lambda: rig.set_lag(rng.choice([0, 50, 400])))
        elif kind == "freeze" and page.reporting:
            page.reporting = False

            def unfreeze():
                page.reporting = True
                rig.report("unfrozen")
            rig.schedule(rig.now + rng.choice([3_000, 16_000, 40_000]), "do", unfreeze)
        elif kind == "device":
            roll = rng.random()
            if roll < 0.08:
                rig.switch(None)
            elif roll < 0.4:
                fresh += 1
                dev = f"D{fresh}"
                rig.switch(dev, endpoint(dev))
            else:
                dev = rng.choice(["A", "B"])
                rig.switch(dev, None if dev in rig.eps else endpoint(dev))
        elif kind == "race" and ep is not None:
            rig.race = rng.choice([-6.0, -3.0, -1.5, 1.5, 3.0, 6.0])
        elif kind == "fail" and ep is not None:
            ep.fail_next = 1
        elif kind == "unknown" and ep is not None:
            ep.unknown_next = 1
            rig.readback_delay = rng.choice([0, 0, 120, 600, 2_500])
        elif kind == "lead":
            if rig.flow.lead and rng.random() < 0.6:
                rig.follow()
                rig.schedule(rig.now + rng.choice([500, 3_000, 15_000]), "do",
                             lambda: rig.flow.lead or rig.adopt())
            elif rig.flow.lead:
                rig.adopt()
            elif rng.random() < 0.3:
                rig.adopt(store=rng.choice(ODD_STORES)(rig.now))
            elif rng.random() < 0.15:
                store = dict(copy.deepcopy(page.store) or {}, gainDb=page.applied)
                rig.adopt(store=store, applied_none=True)
            else:
                rig.adopt()
        elif kind == "route" and page.routed:
            rig.route(False)
            rig.schedule(rig.now + rng.choice([2_000, 10_000, 30_000]), "do", lambda: rig.route(True))
        elif kind == "swap" and rig.flow.lead and ep is not None:
            rig.page_swap(rng)
        elif kind == "track":
            page.video = f"v{rig.events}"
            page.queue_id += 1
            page.pos0, page.pos_at = 0.0, rig.now
            rig.report("track")
    return rig


class FlowContract(unittest.TestCase):
    """The names, values and shapes the contract fixes."""

    def test_both_import_forms_name_one_module(self):
        self.assertIs(flow_module, flow)

    def test_constants_have_the_contract_values(self):
        for name, value in CONTRACT.items():
            self.assertTrue(hasattr(flow, name), f"volume.flow has no {name}")
            self.assertAlmostEqual(getattr(flow, name), value, places=12, msg=name)

    def test_actions_are_frozen_dataclasses_with_the_contract_fields(self):
        import dataclasses
        fields = {"SetWindows": ["target_db", "basis_db", "kind"], "SetWindowsPct": ["target_pct", "basis_db", "kind"],
                  "Publish": [], "Like": ["source", "moment", "net_db", "windows_db", "gain_db", "heard_db"],
                  "Log": ["event", "fields"]}
        for name, names in fields.items():
            cls = getattr(flow, name)
            self.assertTrue(dataclasses.is_dataclass(cls), name)
            self.assertEqual([f.name for f in dataclasses.fields(cls)], names, name)
            self.assertTrue(cls.__dataclass_params__.frozen, f"{name} must be frozen")

    def test_a_new_flow_follows_and_knows_nothing(self):
        f = flow.Flow(0)
        self.assertFalse(f.lead)
        self.assertIsNone(f.gain_db)
        self.assertIsNone(f.device_id)
        self.assertIsNone(f.windows_db)
        self.assertIsNone(f.level_db)
        self.assertEqual(f.levels, {})
        self.assertTrue(f.routed)
        self.assertFalse(f.sounding)
        self.assertFalse(f.audible)
        self.assertEqual(set(f.state()), {"lead", "gainDb", "levelDb", "levels", "raiseTimes", "lastDrainAt",
                                          "windowsDb", "windowsPct", "muted", "deviceId", "sounding", "audible",
                                          "routed", "gesture", "pending"})


class RandomWalks(unittest.TestCase):
    """40 seeded walks of 1500 events each; only the invariants are checked."""

    SEEDS = range(40)
    EVENTS = 1500

    def test_invariants_hold_on_random_walks(self):
        stats = collections.Counter()
        for seed in self.SEEDS:
            with self.subTest(seed=seed):
                rig = random_walk(seed, self.EVENTS)
                stats.update(rig.stats)
        # The walks must reach every kind of move, or a quiet walk would pass by doing nothing.
        for key in [("step_down", "moved"), ("step_up", "moved"), ("tap", "moved"), ("hold", "moved"),
                    ("step_down", "changed"), ("hold", "failed"), ("step_down", "unknown"), ("hold", "unknown")]:
            self.assertGreater(stats[key], 0, f"no {key} in any walk: {dict(stats)}")


class Scenarios(unittest.TestCase):
    """Cases whose numbers the contract makes exact; the rig still checks every invariant on the way."""

    def test_tap_formula(self):
        # Level -10 dB, Windows -20 dB, gain -6 dB: heard -26 dB. r = 10^(-16/20) = 0.158489; the target is
        # -10 + 20*log10(r + (1 - r)/3) = -17.150850; up = min(16, 8.849150) = 8.849150; the gain takes 6.0 of it and
        # Windows the remaining 2.849150 (an endpoint with no grid).
        rig = make_rig(pct=log_pct(-20.0), applied=-6.0, store={"levels": {"A": -10.0}})
        self.assertAlmostEqual(rig.flow.heard_db, -26.0, places=9)
        self.assertEqual(rig.tap(), "raised")
        like = rig.likes[-1][1]
        self.assertEqual(like.source, "key")
        self.assertAlmostEqual(like.net_db, 8.849150, places=5)
        self.assertAlmostEqual(rig.flow.gain_db, 0.0, places=9)
        self.assertAlmostEqual(rig.ep.db, -17.150850, places=5)
        self.assertAlmostEqual(rig.flow.heard_db, -17.150850, places=5)
        self.assertAlmostEqual(like.heard_db, -17.150850, places=5)
        self.assertEqual(rig.flow.level_db, -10.0, "a tap that stays under the level leaves it")

    def test_tap_snaps_the_windows_part_down_to_the_grid(self):
        # Windows -20.25 dB on a 0.75 dB grid, gain -6, level -10: up = 9.039632, the gain takes 6.0 and the
        # Windows part 3.039632 snaps down to 3.0 (four grid steps), so heard ends at -17.25 dB. The like is the 9.0 dB
        # the tap raised, never the 9.04 it planned (the second review of #285).
        rig = make_rig(quant="g075", pct=log_pct(-20.25), applied=-6.0, store={"levels": {"A": -10.0}})
        self.assertEqual(rig.ep.db, -20.25)
        self.assertEqual(rig.tap(), "raised")
        self.assertAlmostEqual(rig.likes[-1][1].net_db, 9.0, places=9)
        self.assertEqual(rig.ep.db, -17.25)
        self.assertAlmostEqual(rig.flow.heard_db, -17.25, places=9)

    def test_what_a_tap_says(self):
        rig = make_rig(pct=50.0, applied=-10.0, store={})
        self.assertEqual(rig.tap(), "no_level")
        rig.advance(250)
        self.assertAlmostEqual(rig.flow.level_db, rig.flow.heard_db, places=9, msg="first look: level = heard")
        # At the level (Windows 50% = -10.331 dB, gain -10, heard -20.331 dB) a tap raises the level by a third of the
        # loudness left up to the top, Windows 100% with the gain at 0 dB (#354): to -8.013 dB. The gain takes its
        # 10 dB first, Windows the remaining 2.318 dB, and what it made heard is the new level.
        self.assertAlmostEqual(rig.flow.heard_db, -20.331, places=3)
        self.assertEqual(rig.tap(), "raised")
        self.assertEqual(rig.flow.gain_db, 0.0)
        self.assertAlmostEqual(rig.flow.heard_db, -8.013155, places=5)
        self.assertAlmostEqual(rig.flow.level_db, rig.flow.heard_db, places=9)
        rig.failing_reads = False
        rig.top("reading (failed)", "reading", None, None, False, rig.now)
        self.assertEqual(rig.tap(), "windows_unknown", "the music sounds, but Windows is unknown")
        rig.top("reading", "reading", rig.ep.db, rig.ep.pct, rig.ep.muted, rig.now)
        self.assertEqual(rig.tap(), "raised")
        rig.play(False)
        self.assertEqual(rig.tap(), "silent")
        rig.top("reading (failed)", "reading", None, None, False, rig.now)
        self.assertEqual(rig.tap(), "silent", "Windows unknown and the music paused")
        rig.follow()
        self.assertEqual(rig.tap(), "forward")

    def test_a_raise_while_drained_keeps_the_higher_level(self):
        # Level -30 dB; Windows 50% (-10.331 dB) with gain -24 dB is heard at -34.331 dB. A sounded hand raise of
        # 2 dB settles at -32.331 dB: one like, and the level stays max(-30, -32.331) = -30.
        rig = make_rig(pct=50.0, applied=-24.0, store={"levels": {"A": -30.0}})
        rig.advance(1000)
        rig.hand(log_pct(log_db(50.0) + 2.0))
        rig.advance(SETTLE + 250)
        hand = [a for _, a in rig.likes if a.source == "hand"]
        self.assertEqual(len(hand), 1)
        self.assertAlmostEqual(hand[0].net_db, 2.0, places=6)
        self.assertEqual(hand[0].moment["videoId"], "v0")
        self.assertAlmostEqual(hand[0].moment["pos"], 1.0, places=3, msg="the moment at the gesture's start")
        self.assertEqual(rig.flow.level_db, -30.0)

    def test_a_raise_over_the_level_becomes_the_level(self):
        # The same start; a 6 dB raise is heard at -28.331 dB, over the level, so the level becomes -28.331.
        rig = make_rig(pct=50.0, applied=-24.0, store={"levels": {"A": -30.0}})
        rig.advance(1000)
        rig.hand(log_pct(log_db(50.0) + 6.0))
        rig.advance(SETTLE + 250)
        self.assertAlmostEqual(rig.flow.level_db, log_db(50.0) + 6.0 - 24.0, places=6)

    def test_a_silent_raise_does_not_come_back_louder(self):
        level = log_db(50.0) - 10.0
        rig = make_rig(pct=50.0, applied=-10.0, store={"levels": {"A": level}})
        rig.advance(500)
        rig.play(False)
        rig.hand(log_pct(log_db(50.0) + 8.0))
        rig.advance(250)
        self.assertLessEqual(rig.flow.heard_db, level + EPS, "the clamp holds heard at the level in silence")
        rig.advance(SETTLE + 500)
        self.assertAlmostEqual(rig.flow.level_db, level, places=9, msg="a silent raise never sets the level")
        self.assertFalse([a for _, a in rig.likes if a.source == "hand"], "a silent raise is no like")
        rig.play(True)
        rig.advance(1000)
        self.assertLessEqual(rig.true_heard(), level + EPS)
        # Windows raised while the player was closed (follow mode, page paused) comes back no louder either.
        rig.play(False)
        rig.follow()
        rig.hand(log_pct(min(100.0, rig.ep.pct + 25.0)))
        rig.adopt()
        rig.play(True)
        rig.advance(1000)
        self.assertLessEqual(rig.true_heard(), level + EPS)

    def check_return(self, pct, applied, lag):
        rig = make_rig(name=f"return from {pct}% lag {lag}", pct=pct, applied=applied, lag=lag,
                       store={"levels": {"A": log_db(pct) + applied}})
        start = rig.true_heard()
        for _ in range(240):
            rig.advance(250)
            caught_up = rig.page.applied == rig.flow.gain_db
            if caught_up and not (rig.flow.pending or {}).get("kind") == "up":
                drains = rig.now // CONTRACT["DRAIN_MIN_MS"] + 1
                th = rig.true_heard()
                self.assertLessEqual(th, start + 0.05, f"t={rig.now}: the return made the music louder")
                self.assertGreaterEqual(th, start + drains * DRAIN - 0.05, f"t={rig.now}: the return was heard")
        self.assertLessEqual(abs(rig.ep.pct - HOME), BAND + 0.01, f"Windows did not come home: {rig.ep.pct}")
        return rig

    def test_the_return_down_keeps_true_heard_flat(self):
        for lag in (0, 50):
            with self.subTest(lag=lag):
                rig = self.check_return(70.0, -10.0, lag)
                self.assertGreater(rig.stats[("step_down", "moved")], 5)

    def test_the_return_up_keeps_true_heard_flat(self):
        for lag in (0, 50):
            with self.subTest(lag=lag):
                rig = self.check_return(30.0, -2.0, lag)
                self.assertGreater(rig.stats[("step_up", "moved")], 5)

    def test_an_up_step_waits_for_a_hung_page(self):
        # The page reports but never plays a new gain: Windows never goes up, the gain comes back after 2000 ms and
        # the return rests for 30 s.
        rig = make_rig(pct=30.0, applied=-2.0, lag=None, store={"levels": {"A": log_db(30.0) - 2.0}})
        db0 = rig.ep.db
        rig.advance(3000)
        self.assertEqual(rig.stats[("step_up", "moved")], 0)
        self.assertEqual(rig.ep.db, db0)
        self.assertAlmostEqual(rig.flow.gain_db, -2.0, places=9, msg="the gain comes back after the deadline")
        self.assertIsNone(rig.flow.pending)
        self.assertGreaterEqual(rig.flow.rest_until, 2000 + CONTRACT["REST_MS"])

    def test_the_listener_moving_between_decide_and_set_wins(self):
        rig = make_rig(pct=70.0, applied=-10.0, store={"levels": {"A": log_db(70.0) - 10.0}})
        rig.race = -10.0
        rig.advance(500)
        self.assertEqual(rig.stats[("step_down", "changed")], 1)
        self.assertAlmostEqual(rig.flow.windows_db, rig.ep.db, places=9)
        self.assertAlmostEqual(rig.flow.gain_db, -10.0, places=9, msg="a step that did not happen is not compensated")
        self.assertIsNotNone(rig.flow.gesture, "the listener's move opens a gesture")

    def test_an_up_step_right_after_a_tap_waits_for_the_lowered_gain(self):
        # A contract gap the cross-check of #282 closed for R1: an up step now starts only once the page's last report
        # says it plays the published gain, so a report from before the tap's gain can no longer acknowledge it.
        # Windows 30%, gain -10 dB, level 3 dB over heard, page lag 400 ms. A tap at t=0 raises the gain by 1.12 dB
        # (played at 400 ms). The tick at 250 ms starts an up step: the gain target drops 0.5 dB (played at 650 ms).
        # The last report still says -10 dB, under the lowered target, so a flow that takes it as the
        # acknowledgement raises Windows at 500 ms, after the page played the tap's gain and before it played the
        # lowered one: 0.5 dB over what the tap chose, for 150 ms, with no listener action. A track start at 300 ms
        # makes the page report in that window.
        rig = make_rig(pct=30.0, applied=-10.0, lag=400, store={"levels": {"A": log_db(30.0) - 10.0 + 3.0}})
        self.assertEqual(rig.tap(), "raised")
        chosen = rig.flow.heard_db
        start = len(rig.timeline)
        rig.advance(300)
        rig.page.queue_id += 1
        rig.report("track")
        rig.advance(2700)
        loudest = max(th for _, _, th, _, _ in rig.timeline[start:] if th is not None)
        self.assertLessEqual(loudest, chosen + EPS)

    def test_a_failed_read_inside_a_hand_raise_takes_nothing_back(self):
        # The fifth review of #282. Gain -6 dB, Windows 50% (inside the home band, so no return step moves it), the
        # level what is heard: the listener drags Windows to 60% while the music sounds, one reading every 200 ms, and
        # the read before the 56% reading fails. A failed read is no change and the flow made no set since, so the 56%
        # reading is the drag's next change: nothing is taken back, and the level is all the listener set.
        rig = make_rig(pct=50.0, applied=-6.0, store={"levels": {"A": log_db(50.0) - 6.0}})
        rig.failing_reads = False
        rig.advance(1000)
        start = len(rig.timeline)
        for pct in (52.0, 54.0, 56.0, 58.0, 60.0):
            rig.advance(200)
            if pct == 56.0:
                rig.top("reading (failed)", "reading", None, None, False, rig.now)
            rig.hand(pct)
        heard = [th for _, _, th, _, _ in rig.timeline[start:] if th is not None]
        self.assertEqual(heard, sorted(heard), "heard never fell during the drag")
        rig.advance(SETTLE + 250)
        hand = [a for _, a in rig.likes if a.source == "hand"]
        self.assertEqual(len(hand), 1)
        self.assertAlmostEqual(hand[0].net_db, log_db(60.0) - log_db(50.0), places=9)
        self.assertAlmostEqual(rig.flow.level_db, log_db(60.0) - 6.0, places=9)

    def test_a_taps_unseen_set_inside_a_hand_raise_is_not_the_listeners(self):
        # Gain -0.5 dB, Windows 50%, the level 4 dB over what is heard. The listener raises Windows to 54% while the
        # music sounds, then taps: the gain takes 0.5 dB and Windows the rest, the set comes back 'unknown' and the
        # owner's re-read fails too. The next read, 250 ms later, is a new baseline: the gesture's start moves by the
        # tap's move, so the hand like is the listener's raise alone, the tap sets no level, and heard stays under it.
        level = log_db(50.0) + 3.5
        rig = make_rig(pct=50.0, applied=-0.5, store={"levels": {"A": level}})
        rig.failing_reads = False
        rig.advance(1000)
        rig.hand(54.0)
        before = rig.ep.db
        rig.ep.unknown_next = 1
        rig.readback_delay = 0
        rig.readbacks = 2            # the third read-back taken at once fails too
        self.assertEqual(rig.tap(), "raised")
        self.assertIsNone(rig.flow.windows_db, "the re-read failed")
        moved = rig.ep.db - before
        self.assertGreater(moved, 0.1, "the tap had a Windows part")
        rig.advance(300)
        self.assertAlmostEqual(rig.flow.gesture["start_db"], log_db(50.0) + moved, places=9)
        rig.advance(SETTLE + 250)
        hand = [a for _, a in rig.likes if a.source == "hand"]
        self.assertEqual(len(hand), 1)
        self.assertAlmostEqual(hand[0].net_db, log_db(54.0) - log_db(50.0), places=9)
        self.assertEqual(rig.flow.level_db, level)
        self.assertLessEqual(rig.flow.heard_db, level + 1e-9)

    def test_music_that_starts_or_a_page_that_leads_while_windows_is_unknown_is_not_over_the_level(self):
        # The sixth review of #282. Gain -6 dB, Windows 50%, the level what is heard. The listener raises Windows to
        # 51% while the music sounds (0.3 dB, too small to set the level), then a read fails. The music pauses and
        # starts again (with or without a tick in the pause), or another page takes over after the music paused, while
        # Windows is still unknown: R7 holds heard to the level by the last Windows known, so nothing starts over it.
        # A page that swaps itself in place while the music plays keeps heard as it was just before the swap, also
        # when it plays 4 dB louder (an in-place swap is never an audible drop; the seventh review of #282), and the
        # 0.3 dB over the level come off at the next pause.
        level = log_db(50.0) - 6.0
        before = log_db(51.0) - 6.0
        for case in ("starts", "tick", "adopt", "swap", "swap louder"):
            with self.subTest(case=case):
                rig = make_rig(pct=50.0, applied=-6.0, store={"levels": {"A": level}})
                rig.failing_reads = False
                rig.advance(1000)
                rig.hand(51.0)
                rig.top("reading (failed)", "reading", None, None, False, rig.now)
                self.assertEqual(rig.flow.gain_db, -6.0, "the music sounded: no clamp at the failed read")
                expected = level
                if case == "adopt":
                    rig.play(False)
                    rig.follow()
                    rig.adopt()
                elif case.startswith("swap"):
                    rig.follow()
                    if case == "swap louder":
                        rig.page.applied += 4.0
                        rig.page.queue = []
                        rig.observe("a new page plays louder (outside the flow)", listener=True)
                    rig.adopt()
                    rig.report("the first report after the lead entry")
                    expected = before
                else:
                    rig.play(False)
                    if case == "tick":
                        rig.tick()
                    rig.play(True)
                self.assertIsNone(rig.flow.windows_db)
                self.assertAlmostEqual(log_db(51.0) + rig.flow.gain_db, expected, places=9)
                if case.startswith("swap"):
                    rig.play(False)
                    rig.tick()
                    self.assertAlmostEqual(log_db(51.0) + rig.flow.gain_db, level, places=9)

    def test_the_drain_interval_grows_with_raises(self):
        # No raises: one drain step every 10 s. One settled hand raise: every 20 s. The endpoint's 1.5 dB grid is too
        # coarse for the return, so only the drain moves the gain: Windows sits at -9.0 dB, the level at -19.0 dB.
        rig = make_rig(quant="g150up", pct=50.0, applied=-10.0, store={"levels": {"A": -19.0}, "lastDrainAt": 0})
        self.assertEqual(rig.ep.db, -9.0)
        rig.advance(30_100)
        self.assertAlmostEqual(rig.flow.gain_db, -10.0 + 3 * DRAIN, places=9)
        rig.hand(log_pct(-7.5))
        rig.advance(SETTLE + 250)
        self.assertEqual(len(rig.flow.raise_times), 1)
        self.assertAlmostEqual(rig.flow.level_db, -7.5 - 10.0 + 3 * DRAIN, places=9)
        g = rig.flow.gain_db
        rig.advance(49_900 - rig.now)
        self.assertEqual(rig.flow.gain_db, g, "no drain step 10 s after the last one once a raise is counted")
        rig.advance(50_300 - rig.now)
        self.assertAlmostEqual(rig.flow.gain_db, g + DRAIN, places=9)

if __name__ == "__main__":
    unittest.main()
